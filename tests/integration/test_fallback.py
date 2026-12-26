import asyncio
import hashlib
import json
import os
import time
import uuid

import httpx
import pytest
import redis.asyncio as redis

from app import breaker, budget
from app.config import Settings
from app.main import app

URL = os.getenv("TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_REDIS_URL for real Redis tests")
BODY = {"messages": [{"role": "user", "content": "Hello"}], "max_tokens": 10}
SUCCESS = {"choices": [{"message": {"content": "answer"}}],
           "usage": {"prompt_tokens": 1, "completion_tokens": 2}}


class BytesStream(httpx.AsyncByteStream):
    def __init__(self, chunks, delay=0):
        self.chunks, self.delay, self.closed = chunks, delay, False

    async def __aiter__(self):
        for chunk in self.chunks:
            await asyncio.sleep(self.delay)
            yield chunk

    async def aclose(self):
        self.closed = True


def chunk(content):
    return ('data: ' + json.dumps({"choices": [{"delta": {"content": content}}]})
            + '\n\n').encode()


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv("PRIMARY_API_KEY", "primary-test")
    monkeypatch.setenv("BACKUP_API_KEY", "backup-test")
    monkeypatch.setenv("PRIMARY_BASE_URL", "http://primary")
    monkeypatch.setenv("BACKUP_BASE_URL", "http://backup")
    monkeypatch.setenv("PROVIDER_TIMEOUT_S", "0.1")
    monkeypatch.setenv("TOTAL_TIMEOUT_S", "1")
    monkeypatch.setenv("BREAKER_OPEN_S", "0.1")


def scenario(handle, check, funds="1"):
    async def run():
        name = "fallback-test-" + uuid.uuid4().hex
        key = uuid.uuid4().hex
        key_name = "key:" + hashlib.sha256(key.encode()).hexdigest()
        client = redis.from_url(URL)
        await client.hset(key_name, mapping={"app": name, "rpm": 100, "budget_usd": funds})
        app.state.redis = client
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as provider:
            app.state.http = provider
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway",
                                         headers={"Authorization": f"Bearer {key}"}) as gateway:
                try:
                    await check(gateway, client)
                finally:
                    keys = [k async for k in client.scan_iter(match=f"*{name}*")]
                    await client.delete(key_name, *keys)
                    await client.aclose()
    asyncio.run(run())


@pytest.mark.parametrize("failure", [500, 429, "timeout"])
def test_fallback(failure):
    calls = []

    async def handle(request):
        calls.append(request.url.host)
        payload = json.loads(request.content)
        assert payload["model"] == f"mock-{request.url.host}"
        assert request.headers["Authorization"] == f"Bearer {request.url.host}-test"
        if request.url.host == "primary":
            if failure == "timeout":
                await asyncio.sleep(2)
            return httpx.Response(failure)
        return httpx.Response(200, json=SUCCESS)

    async def check(gateway, client):
        start = time.monotonic()
        response = await gateway.post("/v1/chat/completions", json=BODY)
        assert response.status_code == 200
        assert response.headers["X-Provider"] == "backup"
        assert time.monotonic() - start < 0.8
        assert calls == ["primary", "backup"]
        usage = (await gateway.get("/v1/usage")).json()
        assert usage["spent_usd"] == (0.000040 if failure == "timeout" else 0.000005)
    scenario(handle, check)


def test_nonretryable_client_error():
    calls = []

    async def handle(request):
        calls.append(request.url.host)
        return httpx.Response(400, json={"error": "private provider detail"})

    async def check(gateway, client):
        response = await gateway.post("/v1/chat/completions", json=BODY)
        assert response.status_code == 400
        assert calls == ["primary"]
        assert "private" not in response.text
        assert (await gateway.get("/v1/usage")).json()["spent_usd"] == 0
        keys = breaker.Permit(client, "primary", Settings.from_env()).keys
        assert not await client.exists(keys[0])
    scenario(handle, check)


def test_both_fail():
    async def handle(request):
        return httpx.Response(500)

    async def check(gateway, client):
        response = await gateway.post("/v1/chat/completions", json=BODY)
        assert response.status_code == 503
        assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]
        assert (await gateway.get("/v1/usage")).json()["spent_usd"] == 0
    scenario(handle, check)


def test_timeout_cannot_spend_unreserved_backup_budget():
    calls = []

    async def handle(request):
        calls.append(request.url.host)
        await asyncio.sleep(2)

    async def check(gateway, client):
        response = await gateway.post("/v1/chat/completions", json=BODY)
        assert response.status_code == 402
        assert calls == ["primary"]
        assert (await gateway.get("/v1/usage")).json()["spent_usd"] == 0.000035
    scenario(handle, check, funds="0.000035")


def test_total_deadline(monkeypatch):
    monkeypatch.setenv("TOTAL_TIMEOUT_S", "0.15")

    async def handle(request):
        await asyncio.sleep(2)

    async def check(gateway, client):
        start = time.monotonic()
        response = await gateway.post("/v1/chat/completions", json=BODY)
        assert response.status_code == 503
        assert time.monotonic() - start < 0.5
        assert (await gateway.get("/v1/usage")).json()["spent_usd"] == 0.000070
    scenario(handle, check)


def test_breaker_open_and_recovery():
    primary_calls = 0
    recovered = False

    async def handle(request):
        nonlocal primary_calls
        if request.url.host == "primary":
            primary_calls += 1
            if not recovered:
                return httpx.Response(500)
        return httpx.Response(200, json=SUCCESS)

    async def check(gateway, client):
        nonlocal recovered
        for _ in range(6):
            response = await gateway.post("/v1/chat/completions", json=BODY)
            assert response.headers["X-Provider"] == "backup"
        assert primary_calls == 5
        recovered = True
        await asyncio.sleep(0.15)
        response = await gateway.post("/v1/chat/completions", json=BODY)
        assert response.headers["X-Provider"] == "primary"
        keys = breaker.Permit(client, "primary", Settings.from_env()).keys
        assert not await client.exists(*keys)
    scenario(handle, check)


def test_atomic_half_open_and_stale_trial():
    async def check(gateway, client):
        settings = Settings.from_env()
        old = await breaker.acquire(client, "primary", settings)
        for _ in range(5):
            permit = await breaker.acquire(client, "primary", settings)
            await permit.finish("failure")
        await old.finish("success")
        assert await breaker.acquire(client, "primary", settings) is None
        await asyncio.sleep(0.15)
        trials = await asyncio.gather(*[
            breaker.acquire(client, "primary", settings) for _ in range(50)])
        admitted = [permit for permit in trials if permit is not None]
        assert len(admitted) == 1
        first = admitted[0]
        await first.finish("failure")
        assert await breaker.acquire(client, "primary", settings) is None
        await asyncio.sleep(0.15)
        second = await breaker.acquire(client, "primary", settings)
        await first.finish("success")
        assert await breaker.acquire(client, "primary", settings) is None
        await second.finish("success")
        assert await breaker.acquire(client, "primary", settings) is not None
    scenario(None, check)


@pytest.mark.parametrize("cut", [False, True])
def test_stream_success_or_cut(cut):
    calls, streams = [], []

    async def handle(request):
        calls.append(request.url.host)
        assert json.loads(request.content)["stream_options"] == {"include_usage": True}
        data = [chunk("hello")]
        if not cut:
            data.extend([b'data: {"choices": [], "usage": {"prompt_tokens": 1, '
                         b'"completion_tokens": 2}}\n\n', b'data: [DONE]\n\n'])
        stream = BytesStream(data)
        streams.append(stream)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async def check(gateway, client):
        response = await gateway.post("/v1/chat/completions", json={**BODY, "stream": True})
        assert response.status_code == 200
        assert response.headers["X-Provider"] == "primary"
        assert calls == ["primary"]
        assert "hello" in response.text
        assert ("event: error" in response.text) == cut
        assert ("data: [DONE]" in response.text) != cut
        if cut:
            assert response.headers["X-Request-ID"] in response.text
        assert streams[0].closed
        usage = (await gateway.get("/v1/usage")).json()
        assert usage["spent_usd"] == (0.000035 if cut else 0.000005)
    scenario(handle, check)


@pytest.mark.parametrize("failure", ["timeout", "eof", "500", "metadata"])
def test_stream_fallback_before_content(failure):
    calls, streams = [], []

    async def handle(request):
        calls.append(request.url.host)
        if request.url.host == "primary":
            if failure == "500":
                return httpx.Response(500)
            data = [b'data: {"choices": [{"delta": {"role": "assistant"}}]}\n\n']
            stream = BytesStream(data, delay=0.2 if failure == "timeout" else 0)
            if failure == "metadata":
                stream = BytesStream(data * 100, delay=0.02)
        else:
            stream = BytesStream([chunk("backup answer"), b'data: [DONE]\n\n'])
        streams.append(stream)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async def check(gateway, client):
        response = await gateway.post("/v1/chat/completions", json={**BODY, "stream": True})
        assert response.status_code == 200
        assert calls == ["primary", "backup"]
        assert response.headers["X-Provider"] == "backup"
        assert "backup answer" in response.text
        assert '"role"' not in response.text
        assert "data: [DONE]" in response.text
        assert all(stream.closed for stream in streams)
    scenario(handle, check)


def test_stream_total_deadline(monkeypatch):
    monkeypatch.setenv("TOTAL_TIMEOUT_S", "0.15")
    calls = []

    async def handle(request):
        calls.append(request.url.host)
        stream = BytesStream([chunk("hello")] * 20, delay=0.03)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async def check(gateway, client):
        start = time.monotonic()
        response = await gateway.post("/v1/chat/completions", json={**BODY, "stream": True})
        assert response.status_code == 200
        assert "event: error" in response.text
        assert "data: [DONE]" not in response.text
        assert calls == ["primary"]
        assert time.monotonic() - start < 0.5
    scenario(handle, check)


def test_backup_prices_used(monkeypatch):
    monkeypatch.setitem(budget.MODELS["default"], "backup", {
        "model": "mock-backup", "input_usd_per_million": "3", "output_usd_per_million": "4"})

    async def handle(request):
        return httpx.Response(500) if request.url.host == "primary" else httpx.Response(
            200, json=SUCCESS)

    async def check(gateway, client):
        assert (await gateway.post("/v1/chat/completions", json=BODY)).status_code == 200
        assert (await gateway.get("/v1/usage")).json()["spent_usd"] == 0.000011
    scenario(handle, check)
