"""Phase 4 gates on the disposable Compose stack; resets mocks and circuit state."""
import hashlib
import json
import subprocess
import time
import uuid

import httpx
import redis
from prometheus_client.parser import text_string_to_metric_families


def service_ip(name):
    container = subprocess.check_output(["docker", "compose", "ps", "-q", name], text=True).strip()
    return subprocess.check_output([
        "docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
        container], text=True).strip()


name = "phase4-" + uuid.uuid4().hex
secret, prompt = uuid.uuid4().hex, "PRIVATE-PROMPT-" + uuid.uuid4().hex
key_name = "key:" + hashlib.sha256(secret.encode()).hexdigest()
client = redis.Redis(host=service_ip("redis"))
root = "http://localhost:8000"
exporter = f"http://{service_ip('gateway')}:8001/metrics"
prometheus = f"http://{service_ip('prometheus')}:9090"
mocks = {p: f"http://{service_ip('mock-' + p)}:8000" for p in ("primary", "backup")}
breaker_keys = [f"breaker:{p}:{s}" for p in mocks for s in ("failures", "open", "trial")]


def reset(http):
    client.delete(*breaker_keys)
    for url in mocks.values():
        http.post(url + '/_control', json={"mode": "ok"}).raise_for_status()


def sample(http, metric, **labels):
    for family in text_string_to_metric_families(http.get(exporter).text):
        for value in family.samples:
            if value.name == metric and value.labels == labels:
                return value.value
    return 0


with httpx.Client(timeout=30) as http:
    client.hset(key_name, mapping={"app": name, "rpm": 100, "budget_usd": 1})
    ids = set()

    def chat(stream=False):
        response = http.post(root + '/v1/chat/completions',
            headers={"Authorization": f"Bearer {secret}"},
            json={"messages": [{"role": "user", "content": prompt}], "stream": stream})
        assert response.status_code == 200
        ids.add(response.headers["X-Request-ID"])
        return response

    try:
        reset(http)
        for i in range(20):
            chat(stream=i % 2 == 0)
        assert sample(http, "gateway_requests_total", app=name, provider="primary", status="200") == 20
        assert sample(http, "gateway_tokens_total", app=name, type="input") == 20
        assert sample(http, "gateway_tokens_total", app=name, type="output") == 40
        print("20 mixed streaming/non-streaming requests: exact counts passed", flush=True)
        http.post(mocks["primary"] + '/_control', json={"mode": "error500"}).raise_for_status()
        assert chat().headers["X-Provider"] == "backup"
        assert sample(http, "gateway_fallbacks_total", app=name) == 1
        reset(http)
        http.post(mocks["primary"] + '/_control', json={"mode": "cut_stream"}).raise_for_status()
        assert 'event: error' in chat(stream=True).text
        assert sample(http, "gateway_requests_total", app=name, provider="primary",
                      status="stream_interrupted") == 1
        logs = subprocess.check_output(["docker", "compose", "logs", "--no-log-prefix", "gateway"],
                                       text=True)
        for private in (secret, prompt, "local-mock-only"):
            assert private not in logs
        records = [json.loads(line) for line in logs.splitlines() if line.startswith('{')]
        assert ids <= {record['request_id'] for record in records}
        assert http.get(root + '/metrics').status_code == 404
        assert http.get('http://localhost:3000/api/health').json()['database'] == 'ok'
        dashboards = http.get('http://localhost:3000/api/search').json()
        assert any(item['uid'] == 'llm-gateway' for item in dashboards)
        deadline = time.monotonic() + 30
        while True:
            result = http.get(prometheus + '/api/v1/query', params={
                'query': f'gateway_requests_total{{app="{name}",status="200",provider="primary"}}'
            }).json()['data']['result']
            if result and float(result[0]['value'][1]) == 20:
                break
            assert time.monotonic() < deadline, 'Prometheus did not scrape gateway'
            time.sleep(1)
        rules = http.get(prometheus + '/api/v1/rules').json()['data']['groups']
        assert any(rule['name'] == 'GatewayHighErrorRate' for group in rules for rule in group['rules'])
        print("Fallback, interrupted stream, log privacy, dashboard, scrape and alert gates passed",
              flush=True)
    finally:
        reset(http)
        keys = list(client.scan_iter(match=f"*{name}*"))
        client.delete(key_name, *keys)
        client.close()
