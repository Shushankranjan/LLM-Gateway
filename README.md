# LLM Gateway

Phase 4 adds Prometheus metrics, structured request logs, a provisioned Grafana dashboard and a high-error-rate alert. The gateway supports two providers, fallback, Redis circuit breakers and SSE streaming. Rate limits and monthly spend are shared by all keys for an app. Phase 5 is deployed on AWS ECS Fargate in `us-east-1` behind an owner-IP-restricted ALB; teardown remains pending owner instruction.

Limits use fixed UTC minute windows (429 with `Retry-After`). Budgets use UTC months and integer micro-dollars (402 when a reservation exceeds the budget). Requests reserve the maximum configured provider cost using UTF-8 message bytes plus 10 tokens per message and `max_tokens`, then reconcile against reported usage. Explicit provider errors release the reservation; ambiguous transport failures, missing usage and crashes retain it. Redis failures return 503. Usage includes in-flight reservations.

The model table in `config/models.yaml` uses JSON syntax, a valid YAML subset, and synthetic mock prices only. Real provider prices must be supplied before Phase 5. Actual costs are rounded up to micro-dollars; budget limits are rounded down. Provider usage exceeding the estimate is recorded in full, so the estimator and provider token bounds must be validated before real-provider deployment.

When creating multiple keys for one app, use the same RPM and budget values for each key; the authenticated key supplies the limits applied to the app's shared counters.

## Local run

Install Docker and Compose, then run:

```sh
docker compose up --build -d --wait
docker compose exec gateway python scripts/create_key.py --app demo --rpm 10 --budget-usd 5
```

Save the printed key: it is shown only once. Use it in a request:

```sh
curl http://localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer YOUR_KEY' -H 'Content-Type: application/json' \
  -d '{"model":"default","messages":[{"role":"user","content":"Hello"}]}'
```

The gateway is available at `localhost:8000`; `/healthz` checks the process and `/readyz` checks Redis. Redis data is ephemeral in this demo, so keys must be recreated after containers are removed. Stop with `docker compose down`.

For development, use Python 3.12 and `pip install -r requirements-dev.lock`, then run `ruff check .` and `pytest`. CI also starts the Compose stack and checks its health.

## Usage and validation

```sh
curl http://localhost:8000/v1/usage -H 'Authorization: Bearer YOUR_KEY'
```

Returns `app`, UTC `month`, `budget_usd`, `spent_usd` and `remaining_usd`.

Run the integration suite against an isolated real Redis instance:

```sh
TEST_REDIS_URL=redis://localhost:6379/0 pytest -q
```

CI runs the full suite against the Compose Redis container, then runs `python tests/integration/compose_phase3.py`. The end-to-end gates exercise both real mock services, the default 10-second timeout, the full 30-second cooldown, streaming interruption, and 50 concurrent requests with a one-second mock delay and budget for exactly 10 reservations. The Compose gate script resets mock controls and circuit state; use it only on the disposable local stack. Local pytest runs without `TEST_REDIS_URL` skip the Redis integration suites. Their keys, counters and breaker state are isolated and cleaned up afterwards.

## Fallback and streaming

The gateway tries primary, then backup once on timeout, connection failure, 429 or 5xx. Other provider 4xx responses return a sanitized error without fallback. `X-Provider` identifies the provider that answered. Each attempt reserves the maximum configured provider cost. An explicit failed response releases its reservation before fallback; a timed-out or truncated response retains its reservation, and backup needs a separate reservation. If there is insufficient budget for that second attempt, the gateway returns 402.

Five consecutive failures open a provider circuit for 30 seconds. Redis admits one recovery trial after cooldown. Success closes the circuit; failure reopens it. Trial ownership prevents stale trial completions from changing a newer trial. A crashed or cancelled trial expires after the total request timeout.

| Environment variable | Default |
| --- | --- |
| `PRIMARY_BASE_URL` / `BACKUP_BASE_URL` | `http://mock-primary:8000` / `http://mock-backup:8000` |
| `PRIMARY_API_KEY` / `BACKUP_API_KEY` | Required for each enabled provider; Compose supplies mock-only values |
| `PROVIDER_TIMEOUT_S` | 10 seconds, through the first content token for streaming |
| `TOTAL_TIMEOUT_S` | 25 seconds across both attempts and stream generation |
| `BREAKER_FAILURES` | 5 |
| `BREAKER_OPEN_S` | 30 seconds |

```sh
curl -N http://localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer YOUR_KEY' -H 'Content-Type: application/json' \
  -d '{"model":"default","stream":true,"messages":[{"role":"user","content":"Hello"}]}'
```

Streaming requests ask the provider for usage. Before the first content token, fallback discards buffered metadata from the failed attempt. After content starts, a truncated stream or deadline produces an `event: error` with code `stream_interrupted` and the request ID, with no backup content or successful `[DONE]` marker. Successful streams end with `data: [DONE]` after usage is reconciled. Missing usage retains the full reservation.

Each mock has an internal `POST /_control` accepting `mode` (`ok`, `error500`, `error429`, `stall`, `cut_stream`) and optional `delay_ms`; `GET /_control` reports the mode and call count. Changing the mode resets the count. These controls are not exposed on host ports. For example:

```sh
docker compose exec gateway python -c 'import httpx; httpx.post("http://mock-primary:8000/_control", json={"mode":"error500"}).raise_for_status()'
# Send a chat request: X-Provider will be backup.
docker compose exec gateway python -c 'import httpx; httpx.post("http://mock-primary:8000/_control", json={"mode":"ok"}).raise_for_status()'
```

## Observability

Open [Grafana](http://localhost:3000) after starting Compose; the **Gateway / LLM Gateway** dashboard is provisioned automatically. Local Grafana permits anonymous viewing and binds only to loopback. Its fixed demo admin password is for this disposable stack only; Phase 5 must replace it with Secrets Manager configuration and restricted access.

Prometheus scrapes `http://gateway:8001/metrics` every five seconds on the Compose network. Neither port 8001 nor Prometheus's port 9090 is published. The public API port returns 404 for `/metrics`. Outside Compose, `METRICS_HOST` defaults to loopback and `METRICS_PORT` to 8001. Run one gateway worker per container; counters are process-local and reset on restart. Prometheus failure never blocks chat requests.

Metrics cover completed chat requests by authenticated app, final attempted provider and outcome; input/output tokens; charged estimated cost; total latency and gateway overhead; fallback attempts; rate/budget rejections; and Redis circuit state. Unauthenticated requests use app `unknown`, and requests rejected before a provider attempt use provider `none`. App labels come from stored key metadata, never request bodies. Keep the set of provisioned app names bounded.

Each request is counted once, after its final response body. Interrupted SSE responses use outcome `stream_interrupted` even though their HTTP status is 200; disconnects use `cancelled`. Token counts use validated provider usage from completed responses, so missing usage and interrupted streams add no invented tokens. Cost includes actual settled cost and conservatively retained reservations, including timed-out attempts before fallback. It is an estimate of charges, not an invoice or the current Redis balance; a process crash can prevent its final metric increment. `/v1/usage` remains the budget authority.

Overhead is elapsed request time minus provider call/stream-read waits. It includes Redis work, serialization and downstream backpressure; it is not CPU time. Circuit state is polled from Redis once a second (0 closed, 1 open, 2 awaiting/in recovery trial); observation failure sets the state to NaN and `gateway_circuit_observation_up` to zero. Fallback counts actual backup attempts following primary failure or an open primary circuit, including failed backup attempts.

Gateway request logs are one JSON record per completed chat request with request ID, app, provider, outcome and durations. Prompts, responses, query strings, authorization headers, keys and exception details are omitted. Compose disables gateway access logs; use `--no-access-log` when starting Uvicorn manually too. Provider HTTP client INFO logging is disabled.

The versioned dashboard is in `observability/grafana/dashboards/gateway.json`. `observability/alerts.yml` defines `GatewayHighErrorRate`: more than 5% server errors or interrupted streams over a five-minute window, sustained for five minutes. It is evaluated in Prometheus and shown on the dashboard; no external notification destination is configured.

Validation (only against the disposable local Compose stack):

```sh
python tests/integration/compose_phase4.py
docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
docker compose exec -T -w /etc/prometheus prometheus promtool test rules alerts.test.yml
```

CI runs these gates plus real-Redis tests for exact counts across 20 requests, fallback, interrupted streams, missing usage, budget/rate rejection and log privacy.


## Phase 5 deployment

Deployed to AWS ECS Fargate in **us-east-1** (overriding the original PRD region) via Terraform and the protected `Deploy` GitHub Actions workflow using an ephemeral self-hosted runner (`gateway-deploy`).

- Latest successful deploy: workflow run `52791038349` (job `163424207939`, ECS task definition `llm-gateway:2`).
- See [infrastructure setup](infra/README.md), [operations and rollback](docs/runbook.md), and [confirmed owner inputs](docs/deployment-inputs.md).
- Pull requests run mocked Terraform plans; production deploys run through the `production` environment and update ECS images by immutable commit SHA.
- Clean up the temporary local runner container and named volumes when no longer needed (this does not destroy the AWS deployment):

```sh
docker compose -f scripts/runner/compose.yaml down -v
```

```mermaid
flowchart LR
  App[App with gateway key] --> ALB[Owner-IP-restricted ALB]
  ALB --> Gateway[FastAPI on Fargate]
  Gateway --> Redis[Redis: limits, budgets, breakers]
  Gateway --> Primary[Primary provider]
  Gateway --> Backup[Backup provider]
  Gateway --> Prometheus[Prometheus sidecar]
  Prometheus --> Grafana[Grafana sidecar]
```

This gateway implements the deliberately small two-provider scope in the PRD.
LiteLLM is a broader alternative; this project emphasizes explicit reservation,
fallback and failure behavior with mock-driven acceptance gates. It is not a
feature-compatible replacement for LiteLLM.
