"""Five-minute, 50 RPS gate on the disposable mock Compose stack. Never calls paid APIs."""
import hashlib
import json
import math
import os
import secrets
import subprocess
import tempfile
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=60).strip()


def inspect_service(service):
    container = docker("compose", "ps", "-q", service)
    if not container:
        raise RuntimeError(f"Start Compose first: missing {service}")
    return json.loads(docker("inspect", container))[0]


def main():
    gateway = inspect_service("gateway")
    env = dict(item.split("=", 1) for item in gateway["Config"]["Env"] if "=" in item)
    # Refuse to run destructive mock controls or traffic against a real provider config.
    for provider in ("PRIMARY", "BACKUP"):
        assert env.get(f"{provider}_BASE_URL") == f"http://mock-{provider.lower()}:8000"
        assert env.get(f"{provider}_API_KEY") == "local-mock-only"
    assert "MODELS_JSON" not in env
    network = next(iter(gateway["NetworkSettings"]["Networks"]))

    def redis_command(*args):
        return docker("compose", "exec", "-T", "redis", "redis-cli", "--raw", *args)

    name = "load-" + uuid.uuid4().hex
    key = secrets.token_urlsafe(32)
    key_name = "key:" + hashlib.sha256(key.encode()).hexdigest()
    breaker_keys = [f"breaker:{p}:{s}" for p in ("primary", "backup")
                    for s in ("failures", "open", "trial")]
    result_dir = ROOT / "artifacts"
    result_dir.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory() as temporary:
        def reset():
            docker("compose", "exec", "-T", "gateway", "python", "-c",
                   "import httpx; "
                   "[httpx.post('http://mock-' + p + ':8000/_control', "
                   "json={'mode':'ok'}, timeout=10).raise_for_status() "
                   "for p in ('primary','backup')]")
            redis_command("DEL", *breaker_keys)

        reset()
        redis_command("HSET", key_name, "app", name, "rpm", "100000", "budget_usd", "5")
        try:
            result = subprocess.run(["docker", "run", "--rm", "--network", network,
                "--user", f"{os.getuid()}:{os.getgid()}", "--env", "GATEWAY_KEY",
                "-v", f"{ROOT / 'tests/load'}:/scripts:ro,z", "-v", f"{temporary}:/results:z",
                "grafana/k6:0.58.0", "run", "--quiet", "/scripts/gateway.js"],
                env={**os.environ, "GATEWAY_KEY": key}, check=False)
            summary = json.loads((Path(temporary) / "k6-summary.json").read_text())
            (result_dir / "k6-summary.json").write_text(json.dumps(summary, indent=2) + '\n')
            logs = docker("compose", "logs", "--no-log-prefix", "gateway")
            records = [json.loads(line) for line in logs.splitlines() if line.startswith('{')]
            records = [record for record in records if record.get('app') == name]
            overhead = sorted(record['overhead_seconds'] for record in records)
            assert len(overhead) >= 15000, f"Missing completed requests: {len(overhead)}"
            p95 = overhead[math.ceil(len(overhead) * 0.95) - 1]
            successes = sum(record['status'] == '200' for record in records)
            report = {"requests": len(records), "success_rate": successes / len(records),
                      "gateway_overhead_p95_ms": p95 * 1000,
                      "backup_responses": sum(record['provider'] == 'backup' and
                                               record['status'] == '200' for record in records)}
            (result_dir / "load-report.json").write_text(json.dumps(report, indent=2) + '\n')
            print(json.dumps(report, indent=2), flush=True)
            assert result.returncode == 0, "k6 thresholds failed"
            assert p95 < 0.05, f"Gateway overhead p95 {p95 * 1000:.2f} ms >= 50 ms"
        finally:
            reset()
            keys = redis_command("--scan", "--pattern", f"*{name}*").splitlines()
            redis_command("DEL", key_name, *keys)


if __name__ == '__main__':
    main()
