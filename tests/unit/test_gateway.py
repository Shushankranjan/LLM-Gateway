import asyncio
import hashlib

import httpx
import pytest

from app.main import app

KEY = "test-gateway-key"


class FakeRedis:
    async def hgetall(self, name):
        if name == "key:" + hashlib.sha256(KEY.encode()).hexdigest():
            return {"app": "test", "rpm": "100", "budget_usd": "5"}
        return {}

    async def eval(self, *args):
        return 1

    async def ping(self):
        return True


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("PRIMARY_API_KEY", "mock-key")
    monkeypatch.setenv("PRIMARY_BASE_URL", "http://mock")
    calls = []

    async def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Mock answer"}}]})

    async def request(method, path, **kwargs):
        app.state.redis = FakeRedis()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as provider:
            app.state.http = provider
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway") as client:
                return await client.request(method, path, **kwargs)

    def send(method, path, **kwargs):
        return asyncio.run(request(method, path, **kwargs))

    return send, calls


def test_valid_request(client):
    send, calls = client
    response = send("POST", "/v1/chat/completions", headers={"Authorization": f"Bearer {KEY}"},
                    json={"model": "default", "messages": [{"role": "user", "content": "Hi"}]})
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "Mock answer"
    assert response.headers["X-Provider"] == "primary"
    assert response.headers["X-Request-ID"]
    assert len(calls) == 1


@pytest.mark.parametrize("authorization", [None, "Bearer wrong", "Basic test-gateway-key"])
def test_authentication_prevents_provider_call(client, authorization):
    send, calls = client
    headers = {"Authorization": authorization} if authorization else {}
    response = send("POST", "/v1/chat/completions", headers=headers, json={})
    assert response.status_code == 401
    assert not calls
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


@pytest.mark.parametrize("body", [b"{", b"{}", b'{"messages":[],"extra":1}',
                                  b'{"messages":[{"role":"user","content":[]}]}' ])
def test_invalid_body(client, body):
    send, calls = client
    response = send("POST", "/v1/chat/completions", headers={"Authorization": f"Bearer {KEY}"},
                    content=body)
    assert response.status_code == 400
    assert not calls


def test_health(client):
    send, _ = client
    assert send("GET", "/healthz").status_code == 200
    assert send("GET", "/readyz").status_code == 200
