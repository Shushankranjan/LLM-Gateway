"""Process-local metrics and allowlisted request logs; no request payloads are logged."""
import asyncio
import json
import logging
import time
import uuid
from contextlib import contextmanager

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
from redis.exceptions import RedisError

REGISTRY = CollectorRegistry()
REQUESTS = Counter("gateway_requests", "Completed chat requests", ["app", "provider", "status"],
                   registry=REGISTRY)
LATENCY = Histogram("gateway_request_duration_seconds", "Full chat response duration", ["app"],
                    registry=REGISTRY)
OVERHEAD = Histogram("gateway_overhead_seconds", "Duration excluding provider I/O waits", ["app"],
                     registry=REGISTRY)
TOKENS = Counter("gateway_tokens", "Reported tokens from successful provider responses",
                 ["app", "type"], registry=REGISTRY)
COST = Counter("gateway_estimated_cost_usd", "Charged cost including retained reservations",
               ["app"], registry=REGISTRY)
FALLBACKS = Counter("gateway_fallbacks", "Backup attempts after primary failure or open circuit",
                    ["app"], registry=REGISTRY)
REJECTIONS = Counter("gateway_rejections", "Rate and budget rejections", ["app", "reason"],
                     registry=REGISTRY)
CIRCUIT = Gauge("gateway_circuit_state", "Redis circuit: 0 closed, 1 open, 2 awaiting/in trial",
                ["provider"], registry=REGISTRY)
BREAKER_AVAILABLE = Gauge("gateway_circuit_observation_up", "Whether Redis circuit polling works",
                          registry=REGISTRY)
logger = logging.getLogger("gateway.requests")
logger.setLevel(logging.INFO)


def configure_logging():
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    logger.propagate = False
    # httpx INFO includes full provider URLs, which may contain credentials.
    logging.getLogger("httpx").setLevel(logging.WARNING)


@contextmanager
def provider_wait(request):
    start = time.monotonic()
    try:
        yield
    finally:
        request.state.provider_seconds += time.monotonic() - start


def usage(request, value):
    if not isinstance(value, dict):
        return
    counts = [value.get("prompt_tokens"), value.get("completion_tokens")]
    if any(type(count) is not int or count < 0 for count in counts):
        return
    for kind, count in zip(("input", "output"), counts):
        TOKENS.labels(request.state.app_name, kind).inc(count)


async def poll_circuits(client, settings):
    while True:
        try:
            for provider in ("primary", "backup"):
                failures, opened, trial = await client.mget([
                    f"breaker:{provider}:{suffix}" for suffix in ("failures", "open", "trial")])
                value = 1 if opened else (2 if trial or int(failures or 0)
                                         >= settings.breaker_failures else 0)
                CIRCUIT.labels(provider).set(value)
            BREAKER_AVAILABLE.set(1)
        except (RedisError, ValueError):
            BREAKER_AVAILABLE.set(0)
            for provider in ("primary", "backup"):
                CIRCUIT.labels(provider).set(float("nan"))
        await asyncio.sleep(1)


class RequestTelemetry:
    """Pure ASGI middleware observes the last stream byte and disconnects."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        state = scope.setdefault("state", {})
        state.update(request_id=str(uuid.uuid4()), app_name="unknown", provider="none",
                     provider_seconds=0.0, charged_micros=0, outcome=None)
        tracked = scope["path"] == "/v1/chat/completions" and scope["method"] == "POST"
        start, status, completed, started = time.monotonic(), 500, False, False

        async def observed_send(message):
            nonlocal status, completed, started
            if message["type"] == "http.response.start":
                status, started = message["status"], True
                message["headers"] = list(message["headers"]) + [
                    (b"x-request-id", state["request_id"].encode())]
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                completed = True

        try:
            await self.app(scope, receive, observed_send)
        except asyncio.CancelledError:
            state["outcome"] = "cancelled"
            raise
        except Exception:
            state["outcome"] = "500"
            # Do not let framework traceback logging expose provider URLs or payloads.
            if not started:
                from starlette.responses import JSONResponse
                await JSONResponse({"error": {"code": "internal_error",
                    "message": "Internal gateway error.", "request_id": state["request_id"]}},
                    status_code=500)(scope, receive, observed_send)
        finally:
            if tracked:
                elapsed = time.monotonic() - start
                outcome = state["outcome"] or (str(status) if completed else "cancelled")
                app_name = state["app_name"]
                REQUESTS.labels(app_name, state["provider"], outcome).inc()
                LATENCY.labels(app_name).observe(elapsed)
                OVERHEAD.labels(app_name).observe(max(0, elapsed - state["provider_seconds"]))
                COST.labels(app_name).inc(max(0, state["charged_micros"]) / 1_000_000)
                if status in (402, 429):
                    REJECTIONS.labels(app_name, "budget" if status == 402 else "rate_limit").inc()
                logger.info(json.dumps({"event": "chat_completed", "request_id": state["request_id"],
                    "app": app_name, "provider": state["provider"], "status": outcome,
                    "duration_seconds": round(elapsed, 6),
                    "overhead_seconds": round(max(0, elapsed - state["provider_seconds"]), 6)}))
