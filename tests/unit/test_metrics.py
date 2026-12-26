import asyncio
import json
import logging
import uuid

from app import metrics


def test_full_response_timing_and_disconnect(caplog):
    caplog.set_level(logging.INFO, logger="gateway.requests")

    async def run(cancel):
        name = uuid.uuid4().hex
        messages = []

        async def handler(scope, receive, send):
            scope["state"]["app_name"] = name
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"first", "more_body": True})
            # Request is not complete merely because headers / first token were sent.
            assert metrics.REGISTRY.get_sample_value("gateway_requests_total", {
                "app": name, "provider": "none", "status": "200"}) is None
            await asyncio.sleep(0.01)
            if cancel:
                raise asyncio.CancelledError
            await send({"type": "http.response.body", "body": b"last"})

        async def send(message):
            messages.append(message)

        try:
            await metrics.RequestTelemetry(handler)({"type": "http", "method": "POST",
                "path": "/v1/chat/completions"}, None, send)
        except asyncio.CancelledError:
            assert cancel
        outcome = "cancelled" if cancel else "200"
        assert metrics.REGISTRY.get_sample_value("gateway_requests_total", {
            "app": name, "provider": "none", "status": outcome}) == 1
        assert metrics.REGISTRY.get_sample_value("gateway_request_duration_seconds_sum", {
            "app": name}) >= 0.01
        assert len([r for r in caplog.records if name in r.message]) == 1
    asyncio.run(run(False))
    asyncio.run(run(True))


def test_unexpected_error_is_sanitized(caplog):
    caplog.set_level(logging.INFO, logger="gateway.requests")

    async def run():
        messages = []

        async def handler(scope, receive, send):
            raise RuntimeError("private prompt and provider key")

        async def send(message):
            messages.append(message)

        await metrics.RequestTelemetry(handler)({"type": "http", "method": "POST",
            "path": "/v1/chat/completions"}, None, send)
        assert messages[0]["status"] == 500
        assert json.loads(messages[1]["body"])["error"]["code"] == "internal_error"
        assert "private prompt" not in str(messages) + caplog.text
    asyncio.run(run())


def test_circuit_polling_marks_redis_outage(monkeypatch):
    from redis.exceptions import ConnectionError
    from app.config import Settings

    class Client:
        failed = False

        async def mget(self, keys):
            if self.failed:
                raise ConnectionError("private connection information")
            return [5, None, None] if 'primary' in keys[0] else [5, b'1', None]

    async def run():
        client = Client()
        polls = 0

        async def tick(seconds):
            nonlocal polls
            polls += 1
            if polls == 1:
                assert metrics.CIRCUIT.labels("primary")._value.get() == 2
                assert metrics.CIRCUIT.labels("backup")._value.get() == 1
                assert metrics.BREAKER_AVAILABLE._value.get() == 1
                client.failed = True
            else:
                import math
                assert math.isnan(metrics.CIRCUIT.labels("primary")._value.get())
                assert metrics.BREAKER_AVAILABLE._value.get() == 0
                raise asyncio.CancelledError

        monkeypatch.setattr(metrics.asyncio, "sleep", tick)
        try:
            await metrics.poll_circuits(client, Settings.from_env())
        except asyncio.CancelledError:
            pass
        assert polls == 2
    asyncio.run(run())
