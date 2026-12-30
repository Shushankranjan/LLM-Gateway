"""OpenAI-compatible provider adapter shared by primary and backup."""
import asyncio
import json
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from app.budget import MODELS


class ProviderFailure(Exception):
    def __init__(self, *, retry=True, billed=True, counts=True, status=503):
        self.retry = retry
        self.billed = billed
        self.counts = counts
        self.status = status


def transport_failure(exc):
    return ProviderFailure(billed=not isinstance(
        exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)))


def check_status(response):
    if response.is_success:
        return
    retry = response.status_code == 429 or response.status_code >= 500
    raise ProviderFailure(retry=retry, billed=False, counts=retry,
                          status=503 if retry else (response.status_code
                                                   if response.is_client_error else 503))


@dataclass
class Stream:
    response: httpx.Response
    body: object
    provider: str
    deadline: float
    usage: dict | None = None
    done: bool = False

    async def events(self):
        data = []
        size = 0
        try:
            async for line in self.response.aiter_lines():
                # Bound pre-token metadata and each event; never forward provider error text.
                size += len(line)
                if size > 1_048_576:
                    raise ProviderFailure()
                if line.startswith("data:"):
                    data.append(line[5:].lstrip(" "))
                elif line == "" and data:
                    value = "\n".join(data)
                    data, size = [], 0
                    if value == "[DONE]":
                        self.done = True
                        yield "data: [DONE]\n\n", False
                        return
                    try:
                        chunk = json.loads(value)
                        if not isinstance(chunk, dict) or "error" in chunk:
                            raise ValueError
                        choices = chunk.get("choices", [])
                        if not isinstance(choices, list):
                            raise ValueError
                        content = any(bool(choice.get("delta", {}).get("content"))
                                      for choice in choices)
                    except (ValueError, AttributeError, TypeError):
                        raise ProviderFailure() from None
                    if isinstance(chunk.get("usage"), dict):
                        self.usage = chunk["usage"]
                    yield "data: " + json.dumps(chunk) + "\n\n", content
            raise ProviderFailure()  # EOF without [DONE] is a truncated response.
        except httpx.HTTPError as exc:
            raise transport_failure(exc) from None

    async def close(self):
        await self.response.aclose()


@dataclass
class Provider:
    name: str
    client: httpx.AsyncClient

    @property
    def key(self):
        return os.getenv(f"{self.name.upper()}_API_KEY")

    def request(self, body):
        base = os.getenv(f"{self.name.upper()}_BASE_URL", f"http://mock-{self.name}:8000")
        parsed = urlsplit(base)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or (
            parsed.username or parsed.password or parsed.query or parsed.fragment
        ):
            raise ValueError("Invalid provider base URL")
        # Root URLs retain the original /v1 convention; explicit API paths are preserved.
        api_base = base.rstrip("/") if parsed.path.strip("/") else base.rstrip("/") + "/v1"
        payload = body.model_dump()
        payload["model"] = MODELS[body.model][self.name]["model"]
        if body.stream:
            payload["stream_options"] = {"include_usage": True}
        return self.client.build_request(
            "POST", f"{api_base}/chat/completions", json=payload,
            headers={"Authorization": f"Bearer {self.key}"}, timeout=None)

    async def complete(self, body, timeout):
        try:
            async with asyncio.timeout(timeout):
                response = await self.client.send(self.request(body))
                check_status(response)
                try:
                    result = response.json()
                    if not isinstance(result, dict) or not isinstance(result.get("choices"), list):
                        raise ValueError
                    return result
                except ValueError:
                    raise ProviderFailure(retry=False) from None
        except TimeoutError:
            raise ProviderFailure() from None
        except httpx.HTTPError as exc:
            raise transport_failure(exc) from None

    async def start_stream(self, body, timeout, deadline):
        response = None
        try:
            async with asyncio.timeout(timeout):
                response = await self.client.send(self.request(body), stream=True)
                check_status(response)
                if "text/event-stream" not in response.headers.get("content-type", ""):
                    raise ProviderFailure()
                stream = Stream(response, body, self.name, deadline)
                events = stream.events()
                buffered = []
                length = 0
                async for event, content in events:
                    buffered.append(event)
                    length += len(event)
                    if length > 1_048_576:
                        raise ProviderFailure()
                    if content or stream.done:
                        return stream, events, buffered
                raise ProviderFailure()
        except BaseException as exc:
            if response is not None:
                await response.aclose()
            if isinstance(exc, TimeoutError):
                raise ProviderFailure() from None
            if isinstance(exc, httpx.HTTPError):
                raise transport_failure(exc) from None
            raise
