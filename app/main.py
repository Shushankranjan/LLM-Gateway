import asyncio
import os
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from decimal import InvalidOperation
from typing import Literal

import httpx
import redis.asyncio as redis
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import start_http_server
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from redis.exceptions import RedisError

from app import budget, limits, metrics
from app.auth import authenticate
from app.config import Settings
from app.routing import GatewayFailure, route


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user", "assistant", "developer"]
    content: StrictStr


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Literal["default"] = "default"
    messages: list[Message] = Field(min_length=1)
    max_tokens: int = Field(default=512, ge=1, le=2048, strict=True)
    stream: bool = Field(default=False, strict=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = redis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"),
                                     socket_connect_timeout=2, socket_timeout=2)
    app.state.http = httpx.AsyncClient(timeout=10.0)
    metrics.configure_logging()
    server, thread = start_http_server(int(os.getenv("METRICS_PORT", "8001")),
                                       addr=os.getenv("METRICS_HOST", "127.0.0.1"),
                                       registry=metrics.REGISTRY)
    polling = asyncio.create_task(metrics.poll_circuits(app.state.redis, Settings.from_env()))
    try:
        yield
    finally:
        polling.cancel()
        with suppress(asyncio.CancelledError):
            await polling
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        await asyncio.to_thread(thread.join)
        await app.state.http.aclose()
        await app.state.redis.aclose()


app = FastAPI(lifespan=lifespan)
app.add_middleware(metrics.RequestTelemetry)


def error(request: Request, status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {
        "code": code, "message": message, "request_id": request.state.request_id,
    }})


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return error(request, 400, "invalid_request", "Invalid request body.")


@app.get("/healthz")
async def health():
    return {"status": "ok"}


@app.get("/readyz")
async def ready(request: Request):
    try:
        await request.app.state.redis.ping()
    except RedisError:
        return error(request, 503, "unavailable", "Redis is unavailable.")
    return {"status": "ready"}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    try:
        settings = Settings.from_env()
        deadline = asyncio.get_running_loop().time() + settings.total_timeout
        async with asyncio.timeout_at(deadline):
            return await chat_inner(request, settings, deadline)
    except GatewayFailure as exc:
        return error(request, exc.status, exc.code, exc.message)
    except (RedisError, TimeoutError):
        return error(request, 503, "unavailable", "Request timed out or Redis is unavailable.")
    except ValueError:
        return error(request, 503, "unavailable", "Gateway configuration is invalid.")


async def chat_inner(request, settings, deadline):
    try:
        identity = await authenticate(request)
    except (RedisError, ValueError, KeyError, InvalidOperation):
        return error(request, 503, "unavailable", "Redis or key configuration is unavailable.")
    if identity is None:
        return error(request, 401, "invalid_api_key", "Invalid API key.")
    request.state.app_name = identity.app
    try:
        body = ChatRequest.model_validate_json(await request.body())
    except ValueError:
        return error(request, 400, "invalid_request", "Invalid request body.")
    if not any(os.getenv(f"{name}_API_KEY") for name in ("PRIMARY", "BACKUP")):
        return error(request, 503, "unavailable", "Provider is not configured.")
    now = datetime.now(timezone.utc)
    spend_key = f"spend:{identity.app}:{now:%Y-%m}"
    reserved = budget.estimate(body)
    try:
        if not await limits.allow(request.app.state.redis, identity.app, identity.rpm, now):
            response = error(request, 429, "rate_limit_exceeded", "Rate limit exceeded.")
            response.headers["Retry-After"] = str(60 - int(now.timestamp()) % 60)
            return response
    except RedisError:
        return error(request, 503, "unavailable", "Redis is unavailable.")
    return await route(request, body, identity, spend_key, reserved, settings, deadline)


@app.get("/v1/usage")
async def usage(request: Request):
    try:
        identity = await authenticate(request)
        if identity is None:
            return error(request, 401, "invalid_api_key", "Invalid API key.")
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        spent = int(await request.app.state.redis.get(f"spend:{identity.app}:{month}") or 0)
    except (RedisError, ValueError, KeyError, InvalidOperation):
        return error(request, 503, "unavailable", "Redis or key configuration is unavailable.")
    return {"app": identity.app, "month": month, "budget_usd": identity.budget / 1_000_000,
            "spent_usd": spent / 1_000_000,
            "remaining_usd": max(0, identity.budget - spent) / 1_000_000}
