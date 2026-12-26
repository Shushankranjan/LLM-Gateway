import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import InvalidOperation
from typing import Literal

import httpx
import redis.asyncio as redis
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from redis.exceptions import RedisError

from app import budget, limits
from app.auth import authenticate


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user", "assistant", "developer"]
    content: StrictStr


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Literal["default"] = "default"
    messages: list[Message] = Field(min_length=1)
    max_tokens: int = Field(default=512, ge=1, le=2048, strict=True)
    stream: Literal[False] = False  # Streaming is implemented in phase 3.


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = redis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"))
    app.state.http = httpx.AsyncClient(timeout=10.0)
    yield
    await app.state.http.aclose()
    await app.state.redis.aclose()


app = FastAPI(lifespan=lifespan)


def error(request: Request, status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {
        "code": code, "message": message, "request_id": request.state.request_id,
    }})


@app.middleware("http")
async def request_id(request: Request, call_next):
    request.state.request_id = str(uuid.uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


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
        identity = await authenticate(request)
    except (RedisError, ValueError, KeyError, InvalidOperation):
        return error(request, 503, "unavailable", "Redis or key configuration is unavailable.")
    if identity is None:
        return error(request, 401, "invalid_api_key", "Invalid API key.")
    try:
        body = ChatRequest.model_validate_json(await request.body())
    except ValueError:
        return error(request, 400, "invalid_request", "Invalid request body.")
    provider_key = os.getenv("PRIMARY_API_KEY")
    if not provider_key:
        return error(request, 503, "unavailable", "Provider is not configured.")
    now = datetime.now(timezone.utc)
    spend_key = f"spend:{identity.app}:{now:%Y-%m}"
    reserved = budget.estimate(body)
    try:
        if not await limits.allow(request.app.state.redis, identity.app, identity.rpm, now):
            response = error(request, 429, "rate_limit_exceeded", "Rate limit exceeded.")
            response.headers["Retry-After"] = str(60 - int(now.timestamp()) % 60)
            return response
        if not await budget.reserve(request.app.state.redis, spend_key, reserved, identity.budget):
            return error(request, 402, "budget_exhausted", "Monthly budget exhausted.")
    except RedisError:
        return error(request, 503, "unavailable", "Redis is unavailable.")
    payload = body.model_dump()
    payload["model"] = budget.MODELS[body.model]["primary"]["model"]
    base_url = os.getenv("PRIMARY_BASE_URL", "http://mock-primary:8000").rstrip("/")
    try:
        response = await request.app.state.http.post(
            f"{base_url}/v1/chat/completions", json=payload,
            headers={"Authorization": f"Bearer {provider_key}"},
        )
        response.raise_for_status()
        result = response.json()
    except (httpx.HTTPStatusError, httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        # Explicit rejection or failure before sending: nothing was billed.
        try:
            await budget.settle(request.app.state.redis, spend_key, reserved, 0)
        except RedisError:
            return error(request, 503, "unavailable", "Redis is unavailable.")
        return error(request, 503, "provider_unavailable", "Provider is unavailable.")
    except (httpx.HTTPError, ValueError):
        # Ambiguous transport failures or malformed success responses may be billed.
        return error(request, 503, "provider_unavailable", "Provider is unavailable.")
    actual = budget.actual_cost(body, result)
    if actual is not None:
        try:
            await budget.settle(request.app.state.redis, spend_key, reserved, actual)
        except RedisError:
            return error(request, 503, "unavailable", "Redis is unavailable.")
    return JSONResponse(content=result, headers={"X-Provider": "primary"})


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
