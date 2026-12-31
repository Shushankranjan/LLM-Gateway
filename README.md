# LLM Gateway

A deliberately small, production-minded two-provider LLM gateway built with **FastAPI**, **Redis**, **Prometheus**, **Grafana**, **Terraform**, and **AWS ECS Fargate**. It focuses on explicit cost reservation, shared per-app rate limits and monthly budgets, deterministic fallback, Redis-backed circuit breakers, SSE streaming safety, and automated CI/CD acceptance gates.

> **Status:** Phase 5 is deployed and healthy on AWS ECS Fargate in `us-east-1` behind an owner-IP-restricted Application Load Balancer. Teardown awaits owner instruction.

---

## Architecture

```mermaid
flowchart LR
  App[App with gateway key] --> ALB[Owner-IP-restricted ALB]
  ALB --> Gateway[FastAPI on ECS Fargate]
  Gateway --> Redis[ElastiCache Redis: limits, budgets, breakers]
  Gateway --> Primary[Primary provider]
  Gateway --> Backup[Backup provider]
  Gateway --> Prometheus[Prometheus sidecar]
  Prometheus --> Grafana[Grafana sidecar]
```

### Repository Layout

| Path | Purpose |
| --- | --- |
| `app/` | FastAPI gateway, Redis rate-limit/budget/breaker logic, streaming & metrics |
| `config/` | Model and pricing tables (`models.yaml` for mock, `models.providers.yaml` for live) |
| `mock/` | Deterministic mock primary/backup providers with `/_control` fault injection |
| `observability/` | Prometheus config, alert rules, and provisioned Grafana dashboard |
| `infra/` | Terraform modules (`network`, `service`) and `bootstrap/` stack (S3 state, ECR, Secrets Manager, GitHub OIDC) |
| `scripts/` | API key creation (`create_key.py`), smoke test (`deploy_smoke.py`), demo client (`try_demo.py`), isolated runner (`runner/`) |
| `tests/` | Unit, real-Redis integration, and Compose end-to-end acceptance tests |
| `docs/` | Operations runbook and deployment input documentation |
| `.github/workflows/` | `ci.yml` (full test/load/infra/security gates) and `deploy.yml` (self-hosted AWS deploy) |

---

## Core Features & Guarantees

- **Shared per-app rate limits:** Fixed UTC minute windows returning `429` with `Retry-After`.
- **Shared per-app monthly budgets:** UTC months using integer micro-dollars returning `402` when a reservation exceeds the remaining budget.
- **Reserve-then-reconcile accounting:** Requests reserve the maximum configured provider cost (UTF-8 message bytes + 10 tokens per message + `max_tokens`), then reconcile against reported provider usage.
  - Explicit provider errors release the reservation.
  - Ambiguous transport failures, missing usage, timeouts, and crashes retain the reservation conservatively.
  - Actual costs round up to micro-dollars; budget limits round down.
  - Redis failures return `503` (fail-closed).
- **Deterministic two-provider fallback:** Tries primary, then backup once on timeout, connection failure, `429`, or `5xx`. Other provider `4xx` responses return a sanitized error without fallback. `X-Provider` identifies the answering provider.
- **Redis-backed circuit breakers:** Five consecutive failures open a provider circuit for 30 seconds. After cooldown, Redis admits one recovery trial; success closes the circuit and failure reopens it.
- **Safe SSE streaming:** Requests provider usage for streams. Before the first content token, fallback discards buffered metadata from the failed attempt. After content starts, a truncated stream or deadline emits `event: error` with code `stream_interrupted` and the request ID (no backup splicing, no `[DONE]`).
- **Observability & log privacy:** One structured JSON log per completed request (no prompts, responses, query strings, authorization headers, keys, or exception details). Prometheus scrapes an internal port (`8001`); `/metrics` is `404` on the public API port.

> When creating multiple keys for one app, use the same RPM and budget values for each key; the authenticated key supplies the limits applied to the app's shared counters.

> `config/models.yaml` contains synthetic mock prices for local/CI runs. `config/models.providers.yaml` holds real provider pricing for production.

---

## Local Quickstart (Docker Compose)

Prerequisites: Docker and Docker Compose.

```sh
docker compose up --build -d --wait
docker compose exec gateway python scripts/create_key.py --app demo --rpm 10 --budget-usd 5
```

Save the printed key (shown only once) and send a request:

```sh
curl http://localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer YOUR_KEY' \
  -H 'Content-Type: application/json' \
  -d '{"model":"default","messages":[{"role":"user","content":"Hello"}]}'
```

- `/healthz` checks the process; `/readyz` checks Redis.
- Redis data is ephemeral in the local Compose stack, so recreate keys after removing containers.
- Stop with `docker compose down`.

### Development

Use Python 3.12 and install dev dependencies:

```sh
pip install -r requirements-dev.lock
ruff check .
pytest
```

---

## Usage & Validation

### Usage API

```sh
curl http://localhost:8000/v1/usage -H 'Authorization: Bearer YOUR_KEY'
```

Returns `app`, UTC `month`, `budget_usd`, `spent_usd`, and `remaining_usd`.

### Integration & End-to-End Tests

Run against an isolated real Redis instance:

```sh
TEST_REDIS_URL=redis://localhost:6379/0 pytest -q
```

Local `pytest` runs without `TEST_REDIS_URL` skip the Redis integration suites. Against the disposable local Compose stack, you can also run:

```sh
python tests/integration/compose_phase3.py
python tests/integration/compose_phase4.py
docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
docker compose exec -T -w /etc/prometheus prometheus promtool test rules alerts.test.yml
```

### CI Acceptance Snapshot

From the verified CI run (`55` tests passed, infrastructure & security checks passed):
- **Requests:** `15001` (`100%` success rate)
- **Gateway overhead (p95):** `2.119 ms`
- **Backup fallback responses:** `7501`

---

## Fallback, Circuit Breakers & Streaming

| Environment variable | Default |
| --- | --- |
| `PRIMARY_BASE_URL` / `BACKUP_BASE_URL` | `http://mock-primary:8000` / `http://mock-backup:8000` |
| `PRIMARY_API_KEY` / `BACKUP_API_KEY` | Required for each enabled provider; Compose supplies mock-only values |
| `PROVIDER_TIMEOUT_S` | `10` seconds (through first content token for streaming) |
| `TOTAL_TIMEOUT_S` | `25` seconds across both attempts and stream generation |
| `BREAKER_FAILURES` | `5` |
| `BREAKER_OPEN_S` | `30` seconds |

Each fallback attempt reserves the maximum configured provider cost. If the primary fails explicitly, its reservation is released before backup; if it times out or truncates, its reservation is retained and backup requires a separate reservation (returning `402` if budget is insufficient).

Streaming example:

```sh
curl -N http://localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer YOUR_KEY' \
  -H 'Content-Type: application/json' \
  -d '{"model":"default","stream":true,"messages":[{"role":"user","content":"Hello"}]}'
```

### Mock Fault Injection (Local Only)

Each mock exposes an internal `POST /_control` endpoint supporting `mode` (`ok`, `error500`, `error429`, `stall`, `cut_stream`) and optional `delay_ms`:

```sh
docker compose exec gateway python -c 'import httpx; httpx.post("http://mock-primary:8000/_control", json={"mode":"error500"}).raise_for_status()'
# Next chat request returns X-Provider: backup
docker compose exec gateway python -c 'import httpx; httpx.post("http://mock-primary:8000/_control", json={"mode":"ok"}).raise_for_status()'
```

---

## Observability

- **Grafana:** `http://localhost:3000` locally (dashboard: **Gateway / LLM Gateway**). Anonymous viewing and the fixed admin password are local-only; production uses Secrets Manager and owner-IP-restricted access.
- **Prometheus:** Scrapes `http://gateway:8001/metrics` every 5 seconds on the private network. Neither `8001` nor `9090` is published. Run one gateway worker per container because counters are process-local.
- **Metrics:** Completed requests (by app, final provider, outcome), input/output tokens, charged estimated cost, total latency, gateway overhead, fallback attempts, rate/budget rejections, and Redis circuit state (`0` closed, `1` open, `2` trial).
- **Alert rule:** `observability/alerts.yml` defines `GatewayHighErrorRate` (>5% server errors or interrupted streams over 5 minutes, sustained for 5 minutes).

---

## Phase 5 AWS Deployment

Deployed to **AWS ECS Fargate** in **`us-east-1`** (overriding the original PRD region) via Terraform and the protected `Deploy` GitHub Actions workflow using an ephemeral self-hosted runner (`gateway-deploy`).

- **Latest successful deploy:** GitHub Actions run `52791038349` (job `163424207939`), ECS task definition `llm-gateway:2` (`ACTIVE`, `1/1` running).
- **Access:** Both the gateway API and Grafana are behind an ALB restricted to the owner's `/32` CIDR.
- **Immutable images:** Built for `linux/amd64` and pushed to ECR tagged by full commit SHA.
- **Secrets & IAM:** GitHub OIDC assumes the scoped deploy role; provider API keys and Grafana credentials live in AWS Secrets Manager.
- **Cost guardrail:** AWS Budget configured for `$10/month` with an alert at `$8`.

### Docs & References

- [Infrastructure setup](infra/README.md)
- [Operations and rollback](docs/runbook.md)
- [Confirmed owner inputs](docs/deployment-inputs.md)
- [Temporary deployment runner](scripts/runner/README.md)

### Verify Live Deployment (From Owner IP)

```sh
curl http://<alb-dns>/readyz
python scripts/try_demo.py "Say hello in one short sentence."
```

### Clean Up Temporary Runner

After a deployment finishes, remove the local runner container and its named volumes (this does **not** destroy the AWS deployment):

```sh
docker compose -f scripts/runner/compose.yaml down -v
```

### Key Deployment Fixes Applied

- Separated task security group HTTPS egress (`aws_security_group_rule.task_https`) from the inline egress block and removed the orphaned duplicate rule so Terraform manages egress cleanly.
- Moved `ecs:DeregisterTaskDefinition` into its own IAM statement (`EcsDeregister`) with `Resource: "*"` scoped to `aws:RequestedRegion: us-east-1`, matching AWS IAM requirements.

---

## Scope & Alternatives

This gateway implements the deliberately small two-provider scope defined in the PRD. LiteLLM is a broader alternative; this project emphasizes explicit reservation, fallback, and failure behavior backed by mock-driven acceptance gates. It is not a feature-compatible replacement for LiteLLM.
