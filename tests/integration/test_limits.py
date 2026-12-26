"""Run with TEST_REDIS_URL against a real Redis (CI uses the Compose container)."""
import asyncio
import hashlib
import os
import uuid
from datetime import datetime, timezone

import httpx
import pytest
import redis.asyncio as redis
from redis.exceptions import ConnectionError

from app import budget, limits
from app.main import app

URL = os.getenv("TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_REDIS_URL to run real Redis tests")
BODY = {"messages": [{"role": "user", "content": "Hello"}], "max_tokens": 10}


def run_scenario(test):
    async def run():
        client = redis.from_url(URL)
        name = "test-" + uuid.uuid4().hex
        key = uuid.uuid4().hex
        digest = hashlib.sha256(key.encode()).hexdigest()
        await client.hset(f"key:{digest}", mapping={"app": name, "rpm": 100, "budget_usd": 1})
        calls = []
        mode = {"status": 200, "delay": 0, "usage": True, "timeout": False}

        async def provider(request):
            calls.append(request)
            await asyncio.sleep(mode["delay"])
            if mode["timeout"]:
                raise httpx.ReadTimeout("timed out")
            result = {"choices": []}
            if mode["usage"]:
                result["usage"] = {"prompt_tokens": 1, "completion_tokens": 2}
            return httpx.Response(mode["status"], json=result)

        app.state.redis = client
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as upstream:
            app.state.http = upstream
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway",
                                         headers={"Authorization": f"Bearer {key}"}) as gateway:
                try:
                    await test(client, gateway, name, digest, calls, mode)
                finally:
                    keys = [k async for k in client.scan_iter(match=f"*{name}*")]
                    await client.delete(f"key:{digest}", *keys)
                    await client.aclose()
    asyncio.run(run())


@pytest.fixture(autouse=True)
def provider_key(monkeypatch):
    monkeypatch.setenv("PRIMARY_API_KEY", "local-mock-only")


def test_rate_limit():
    async def scenario(client, gateway, name, digest, calls, mode):
        await client.hset(f"key:{digest}", "rpm", 10)
        responses = [await gateway.post("/v1/chat/completions", json=BODY) for _ in range(11)]
        assert [r.status_code for r in responses] == [200] * 10 + [429]
        assert 1 <= int(responses[-1].headers["Retry-After"]) <= 60
        assert len(calls) == 10
    run_scenario(scenario)


def test_parallel_budget():
    async def scenario(client, gateway, name, digest, calls, mode):
        # Reservation is (5 UTF-8 bytes + 10 overhead) * 1 + 10 * 2 = 35 micros.
        await client.hset(f"key:{digest}", "budget_usd", "0.000350")
        mode["delay"] = 1
        responses = await asyncio.gather(*[
            gateway.post("/v1/chat/completions", json=BODY) for _ in range(50)])
        assert sum(r.status_code == 200 for r in responses) == 10
        assert sum(r.status_code == 402 for r in responses) == 40
        assert len(calls) == 10
        usage = (await gateway.get("/v1/usage")).json()
        assert usage["spent_usd"] == 0.000050
        assert usage["remaining_usd"] == 0.000300
    run_scenario(scenario)


@pytest.mark.parametrize("status", [429, 500])
def test_failure_refund(status):
    async def scenario(client, gateway, name, digest, calls, mode):
        mode["status"] = status
        assert (await gateway.post("/v1/chat/completions", json=BODY)).status_code == 503
        assert (await gateway.get("/v1/usage")).json()["spent_usd"] == 0
    run_scenario(scenario)


@pytest.mark.parametrize("timeout", [False, True])
def test_keep_reservation(timeout):
    async def scenario(client, gateway, name, digest, calls, mode):
        mode.update(usage=False, timeout=timeout)
        response = await gateway.post("/v1/chat/completions", json=BODY)
        assert response.status_code == (503 if timeout else 200)
        assert (await gateway.get("/v1/usage")).json()["spent_usd"] == 0.000035
    run_scenario(scenario)


def test_redis_outage():
    async def scenario(client, gateway, name, digest, calls, mode):
        unavailable = redis.from_url("redis://127.0.0.1:1", socket_connect_timeout=0.1)
        app.state.redis = unavailable
        try:
            assert (await gateway.post("/v1/chat/completions", json=BODY)).status_code == 503
            assert (await gateway.get("/v1/usage")).status_code == 503
            assert not calls
        finally:
            await unavailable.aclose()
    run_scenario(scenario)


def test_redis_failure_after_auth():
    async def scenario(client, gateway, name, digest, calls, mode):
        class BrokenCounter:
            async def hgetall(self, key):
                return await client.hgetall(key)

            async def eval(self, *args):
                raise ConnectionError("unavailable")
        app.state.redis = BrokenCounter()
        assert (await gateway.post("/v1/chat/completions", json=BODY)).status_code == 503
        assert not calls
    run_scenario(scenario)


def test_windows_and_monthly_settlement():
    async def scenario(client, gateway, name, digest, calls, mode):
        old = datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
        new = datetime(2027, 1, 1, tzinfo=timezone.utc)
        assert await limits.allow(client, name, 1, old)
        assert not await limits.allow(client, name, 1, old)
        assert await limits.allow(client, name, 1, new)
        old_key, new_key = f"spend:{name}:2026-12", f"spend:{name}:2027-01"
        assert await budget.reserve(client, old_key, 10, 10)
        assert await budget.reserve(client, new_key, 10, 10)
        await budget.settle(client, old_key, 10, 3)
        assert int(await client.get(old_key)) == 3
        assert int(await client.get(new_key)) == 10
        assert 0 < await client.ttl(old_key) <= 5184000
        assert 0 < await client.ttl(f"rate:{name}:{int(old.timestamp()) // 60}") <= 120
    run_scenario(scenario)


def test_shared_app_counters():
    async def scenario(client, gateway, name, digest, calls, mode):
        second = uuid.uuid4().hex
        second_key = "key:" + hashlib.sha256(second.encode()).hexdigest()
        await client.hset(f"key:{digest}", mapping={"rpm": 1})
        await client.hset(second_key, mapping={"app": name, "rpm": 1, "budget_usd": 1})
        try:
            assert (await gateway.post("/v1/chat/completions", json=BODY)).status_code == 200
            headers = {"Authorization": f"Bearer {second}"}
            assert (await gateway.post("/v1/chat/completions", json=BODY,
                                       headers=headers)).status_code == 429
            assert (await gateway.get("/v1/usage", headers=headers)).json()["spent_usd"] == 0.000005
        finally:
            await client.delete(second_key)
    run_scenario(scenario)
