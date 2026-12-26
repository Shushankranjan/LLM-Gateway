import hashlib
import os
import uuid
from contextlib import asynccontextmanager
from typing import Literal

import httpx
import redis.asyncio as redis
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from redis.exceptions import RedisError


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
    authorization = request.headers.get("Authorization", "")
    scheme, separator, key = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not key or " " in key:
        return error(request, 401, "invalid_api_key", "Invalid API key.")
    digest = hashlib.sha256(key.encode()).hexdigest()
    try:
        exists = await request.app.state.redis.exists(f"key:{digest}")
    except RedisError:
        return error(request, 503, "unavailable", "Redis is unavailable.")
    if not exists:
        return error(request, 401, "invalid_api_key", "Invalid API key.")
    try:
        body = ChatRequest.model_validate_json(await request.body())
    except ValueError:
        return error(request, 400, "invalid_request", "Invalid request body.")
    provider_key = os.getenv("PRIMARY_API_KEY")
    if not provider_key:
        return error(request, 503, "unavailable", "Provider is not configured.")
    base_url = os.getenv("PRIMARY_BASE_URL", "http://mock-primary:8000").rstrip("/")
    try:
        response = await request.app.state.http.post(
            f"{base_url}/v1/chat/completions", json=body.model_dump(),
            headers={"Authorization": f"Bearer {provider_key}"},
        )
        response.raise_for_status()
        result = response.json()
    except (httpx.HTTPError, ValueError):
        return error(request, 503, "provider_unavailable", "Provider is unavailable.")
    return JSONResponse(content=result, headers={"X-Provider": "primary"})
