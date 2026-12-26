"""Keep breaker state isolated from other tests and any running demo gateway."""
import os
import uuid

import pytest
import redis

from app.breaker import Permit


@pytest.fixture(autouse=True)
def isolated_breakers(monkeypatch):
    prefix = f"breaker:test-{uuid.uuid4().hex}:"
    monkeypatch.setattr(Permit, "keys", property(lambda self: [
        f"{prefix}{self.provider}:{suffix}" for suffix in ("failures", "open", "trial")]))
    yield
    url = os.getenv("TEST_REDIS_URL")
    if url:
        with redis.Redis.from_url(url) as client:
            keys = list(client.scan_iter(match=f"{prefix}*"))
            if keys:
                client.delete(*keys)
