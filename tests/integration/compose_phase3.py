"""End-to-end Phase 3 gates. Run only against the local disposable Compose stack.

This resets both mock controls and provider circuit state. No paid APIs are called.
"""
import asyncio
import hashlib
import subprocess
import time
import uuid

import httpx
import redis


def service_ip(name):
    container = subprocess.check_output(["docker", "compose", "ps", "-q", name], text=True).strip()
    return subprocess.check_output([
        "docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
        container], text=True).strip()


ROOT = "http://localhost:8000"
MOCKS = {name: f"http://{service_ip('mock-' + name)}:8000" for name in ("primary", "backup")}
client = redis.Redis(host=service_ip("redis"))
name = "phase3-" + uuid.uuid4().hex
key = uuid.uuid4().hex
key_name = "key:" + hashlib.sha256(key.encode()).hexdigest()
HEADERS = {"Authorization": f"Bearer {key}"}
BODY = {"messages": [{"role": "user", "content": "Hello"}], "max_tokens": 10}
BREAKER_KEYS = [f"breaker:{provider}:{suffix}" for provider in MOCKS
                for suffix in ("failures", "open", "trial")]


def reset(http):
    client.delete(*BREAKER_KEYS)
    for url in MOCKS.values():
        http.post(url + "/_control", json={"mode": "ok"}).raise_for_status()


def control(http, provider, mode, delay_ms=0):
    http.post(MOCKS[provider] + "/_control",
              json={"mode": mode, "delay_ms": delay_ms}).raise_for_status()


def count(http, provider):
    return http.get(MOCKS[provider] + "/_control").json()["calls"]


def chat(http, **extra):
    return http.post(ROOT + "/v1/chat/completions", headers=HEADERS, json={**BODY, **extra})


with httpx.Client(timeout=30) as http:
    client.hset(key_name, mapping={"app": name, "rpm": 200, "budget_usd": 1})
    try:
        reset(http)
        control(http, "primary", "error500")
        response = chat(http)
        assert response.status_code == 200 and response.headers["X-Provider"] == "backup"
        print("Primary 500 -> backup: passed", flush=True)

        reset(http)
        control(http, "primary", "stall")
        start = time.monotonic()
        response = chat(http)
        elapsed = time.monotonic() - start
        assert response.status_code == 200 and response.headers["X-Provider"] == "backup"
        assert 9 <= elapsed < 25, elapsed
        print("Primary timeout -> backup within total deadline: passed", flush=True)

        reset(http)
        control(http, "primary", "error500")
        for _ in range(6):
            assert chat(http).headers["X-Provider"] == "backup"
        assert count(http, "primary") == 5
        ttl = client.pttl("breaker:primary:open")
        assert 29000 < ttl <= 30000
        control(http, "primary", "ok")
        assert chat(http).headers["X-Provider"] == "backup"
        assert count(http, "primary") == 0
        print("Five failures -> primary skipped during 30-second cooldown: passed", flush=True)
        time.sleep(ttl / 1000 + 0.1)
        assert chat(http).headers["X-Provider"] == "primary"
        assert not client.exists("breaker:primary:open", "breaker:primary:trial")
        print("Primary recovery after real cooldown: passed", flush=True)

        reset(http)
        for provider in MOCKS:
            control(http, provider, "error500")
        response = chat(http)
        assert response.status_code == 503
        assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]
        print("Both providers fail -> 503: passed", flush=True)

        reset(http)
        control(http, "primary", "cut_stream")
        response = chat(http, stream=True)
        assert response.status_code == 200
        assert 'Mock ' in response.text and 'event: error' in response.text
        assert 'data: [DONE]' not in response.text
        assert response.headers["X-Request-ID"] in response.text
        assert count(http, "backup") == 0
        print("Truncated stream -> error without fallback: passed", flush=True)

        reset(http)
        control(http, "primary", "error429")
        response = chat(http, stream=True)
        assert response.status_code == 200 and response.headers["X-Provider"] == "backup"
        assert "data: [DONE]" in response.text and "event: error" not in response.text
        print("Streaming fallback and successful completion: passed", flush=True)

        reset(http)
        control(http, "primary", "ok", delay_ms=1000)
        # Use a fresh app/month counter and exactly ten 35-micro-dollar reservations.
        spend_keys = list(client.scan_iter(match=f"spend:{name}:*"))
        if spend_keys:
            client.delete(*spend_keys)
        client.hset(key_name, "budget_usd", "0.000350")

        async def parallel():
            async with httpx.AsyncClient(timeout=10) as gateway:
                return await asyncio.gather(*[gateway.post(ROOT + "/v1/chat/completions",
                    headers=HEADERS, json=BODY) for _ in range(50)])

        responses = asyncio.run(parallel())
        assert sum(r.status_code == 200 for r in responses) == 10
        assert sum(r.status_code == 402 for r in responses) == 40
        assert count(http, "primary") == 10
        print("50 concurrent requests through real mock; exactly 10 accepted: passed", flush=True)
    finally:
        reset(http)
        keys = list(client.scan_iter(match=f"*{name}*"))
        client.delete(key_name, *keys)
        client.close()
print("Phase 3 Compose gates passed", flush=True)
