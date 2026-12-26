"""At most two attempts, each budgeted separately, within one request deadline."""
import asyncio
import json

from fastapi.responses import JSONResponse, StreamingResponse
from redis.exceptions import RedisError

from app import breaker, budget, metrics
from app.providers import Provider, ProviderFailure


class GatewayFailure(Exception):
    def __init__(self, status=503, code="provider_unavailable", message="Provider is unavailable."):
        self.status, self.code, self.message = status, code, message


async def stream_response(request, body, prepared, permit, spend_key, reserved, deadline):
    stream, events, buffered = prepared
    client = request.app.state.redis
    try:
        for event in buffered:
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError
            if event != "data: [DONE]\n\n":
                yield event
        while not stream.done:
            async with asyncio.timeout_at(deadline):
                with metrics.provider_wait(request):
                    event, _ = await anext(events)
            if event != "data: [DONE]\n\n":
                yield event
        async with asyncio.timeout_at(deadline):
            metrics.usage(request, stream.usage)
            actual = budget.actual_cost(body, {"usage": stream.usage}, stream.provider)
            if actual is not None:
                await budget.settle(client, spend_key, reserved, actual)
                request.state.charged_micros += actual - reserved
            await permit.finish("success")
        yield "data: [DONE]\n\n"
    except (ProviderFailure, TimeoutError, StopAsyncIteration, RedisError):
        request.state.outcome = "stream_interrupted"
        # Headers/content have been sent: emit one error and never switch providers.
        try:
            async with asyncio.timeout(1):
                await permit.finish("failure")
        except (RedisError, TimeoutError):
            pass
        yield "event: error\ndata: " + json.dumps({"error": {
            "code": "stream_interrupted", "message": "Provider stream was interrupted.",
            "request_id": request.state.request_id,
        }}) + "\n\n"
    finally:
        await events.aclose()
        await stream.close()


async def route(request, body, identity, spend_key, reserved, settings, deadline):
    client = request.app.state.redis
    fallback = False
    for name in ("primary", "backup"):
        provider = Provider(name, request.app.state.http)
        if not provider.key:
            continue
        permit = await breaker.acquire(client, name, settings)
        if permit is None:
            fallback = True
            continue
        if not await budget.reserve(client, spend_key, reserved, identity.budget):
            await permit.finish("neutral")
            raise GatewayFailure(402, "budget_exhausted", "Monthly budget exhausted.")
        request.state.charged_micros += reserved
        request.state.provider = name
        if name == "backup" and fallback:
            metrics.FALLBACKS.labels(identity.app).inc()
        try:
            with metrics.provider_wait(request):
                if body.stream:
                    prepared = await provider.start_stream(body, settings.provider_timeout, deadline)
                else:
                    result = await provider.complete(body, settings.provider_timeout)
        except ProviderFailure as exc:
            if not exc.billed:
                await budget.settle(client, spend_key, reserved, 0)
                request.state.charged_micros -= reserved
            await permit.finish("failure" if exc.counts else "neutral")
            if not exc.retry:
                raise GatewayFailure(exc.status, "provider_rejected", "Provider rejected request.")
            fallback = True
            continue
        if body.stream:
            return StreamingResponse(
                stream_response(request, body, prepared, permit, spend_key, reserved, deadline),
                media_type="text/event-stream",
                headers={"X-Provider": name, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        metrics.usage(request, result.get("usage"))
        actual = budget.actual_cost(body, result, name)
        if actual is not None:
            await budget.settle(client, spend_key, reserved, actual)
            request.state.charged_micros += actual - reserved
        await permit.finish("success")
        return JSONResponse(content=result, headers={"X-Provider": name})
    raise GatewayFailure()
