"""Exact accounting and privacy against real Redis, including streaming completion."""
import asyncio
import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timezone

import httpx
import pytest
import redis.asyncio as redis

from app import metrics
from app.main import app

URL = os.getenv("TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_REDIS_URL for real Redis tests")


def sample(name, labels):
    return metrics.REGISTRY.get_sample_value(name, labels) or 0


@pytest.mark.parametrize("mode", ["ok", "fallback", "cut", "budget", "rate", "missing_usage"])
def test_counts_cost_and_private_logs(monkeypatch, caplog, mode):
    name = "observability-" + uuid.uuid4().hex
    secret = "key-private-" + uuid.uuid4().hex
    prompt = "prompt-private-" + uuid.uuid4().hex
    monkeypatch.setenv("PRIMARY_API_KEY", "provider-private-primary")
    monkeypatch.setenv("BACKUP_API_KEY", "provider-private-backup")
    if mode == "cut":
        monkeypatch.setenv("BREAKER_FAILURES", "100")
    caplog.set_level(logging.INFO, logger="gateway.requests")
    body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": 10}
    reported = {"prompt_tokens": 3, "completion_tokens": 7}

    async def handle(request):
        if mode == "fallback" and request.url.host == "mock-primary":
            return httpx.Response(500, text=prompt + secret)
        if json.loads(request.content)["stream"]:
            text = 'data: {"choices":[{"delta":{"content":"answer"}}]}\n\n'
            if mode != "cut":
                if mode != "missing_usage":
                    text += 'data: ' + json.dumps({"choices": [], "usage": reported}) + '\n\n'
                text += 'data: [DONE]\n\n'
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=text)
        result = {"choices": [{"message": {"content": "answer"}}]}
        if mode != "missing_usage":
            result["usage"] = reported
        return httpx.Response(200, json=result)

    async def run():
        client = redis.from_url(URL)
        key_name = "key:" + hashlib.sha256(secret.encode()).hexdigest()
        await client.hset(key_name, mapping={"app": name, "rpm": 1 if mode == "rate" else 100,
                         "budget_usd": "0.000001" if mode == "budget" else "1"})
        app.state.redis = client
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as provider:
                app.state.http = provider
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                    base_url="http://gateway", headers={"Authorization": f"Bearer {secret}"}) as http:
                    responses = []
                    for i in range(20):
                        # Reject even if the clock crosses a minute during the request.
                        if mode == "rate":
                            minute = int(datetime.now(timezone.utc).timestamp()) // 60
                            for window in (minute, minute + 1):
                                await client.set(f"rate:{name}:{window}", 1, ex=120)
                        responses.append(await http.post('/v1/chat/completions',
                            json={**body, "stream": mode == "cut" or i % 2 == 0}))
                    spent = (await http.get('/v1/usage')).json()["spent_usd"]
            status = {"cut": "stream_interrupted", "budget": "402", "rate": "429"}.get(mode, "200")
            provider_name = "none" if mode in ("budget", "rate") else (
                "backup" if mode == "fallback" else "primary")
            assert sample("gateway_requests_total", {
                "app": name, "provider": provider_name, "status": status}) == 20
            for kind, count in (("input", 3), ("output", 7)):
                expected = 20 * count if mode in ("ok", "fallback") else 0
                assert sample("gateway_tokens_total", {"app": name, "type": kind}) == expected
            assert sample("gateway_estimated_cost_usd_total", {"app": name}) == pytest.approx(spent)
            assert sample("gateway_fallbacks_total", {"app": name}) == (20 if mode == "fallback" else 0)
            if mode in ("budget", "rate"):
                assert sample("gateway_rejections_total", {"app": name,
                    "reason": "budget" if mode == "budget" else "rate_limit"}) == 20
            records = [json.loads(r.message) for r in caplog.records
                       if r.name == "gateway.requests" and name in r.message]
            assert len(records) == 20
            assert {r["request_id"] for r in records} == {
                r.headers["X-Request-ID"] for r in responses}
            assert all(r["status"] == status for r in records)
            for private in (secret, prompt, "provider-private-primary", "provider-private-backup"):
                assert private not in caplog.text
        finally:
            keys = [key async for key in client.scan_iter(match=f"*{name}*")]
            await client.delete(key_name, *keys)
            await client.aclose()
    asyncio.run(run())
