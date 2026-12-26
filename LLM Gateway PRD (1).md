# LLM Gateway PRD

Shushank · Draft v1 · 25 December 2026

## Problem

Apps that call AI model providers directly scatter provider keys across codebases, hide which app is spending money, and go down when the provider does. The gateway puts keys, limits, fallback and metrics in one place.

## Users and use cases

| User | Needs | Gateway gives |
| --- | --- | --- |
| App developer | One stable API | One endpoint and one key, whichever provider answers |
| Platform engineer | Uptime and visibility | Fallback, dashboard, logs with request IDs |
| Team lead | Predictable spend | A monthly budget per app |

## Goals and non-goals

Version 1 must:

- Give apps one API for two model providers
- Enforce a per-key rate limit and monthly budget
- Fall back automatically when the primary provider fails
- Show cost, latency and errors per app
- Deploy from GitHub Actions with Terraform

Out of scope for version 1: web UI, response caching, prompt management, billing, and more than two providers.

## Design

Request path: app → FastAPI (auth) → Redis (rate limit and budget) → primary provider, or backup on failure → response → usage and metrics recorded.

| Part | Choice |
| --- | --- |
| Service | Python, FastAPI |
| Limits and spend | Redis, with Lua scripts for atomic updates |
| Metrics | Prometheus and Grafana |
| Providers | A mock provider first, then two real ones |
| Local run | Docker Compose |
| Deploy | Terraform and GitHub Actions on AWS |

### API

- `POST /v1/chat/completions`: OpenAI-style request and response
- `GET /v1/usage`: spend and remaining budget for the calling key
- `GET /healthz` and `GET /metrics`

Errors: 401 for a bad key, 429 for rate limit, 402 for exhausted budget, 503 when no provider or Redis is available.

### Key decisions

- **Budget races:** reserve the estimated maximum cost before the call, then correct it to the actual cost afterwards.
- **Redis outage:** reject requests, because allowing them means unlimited spend.
- **Streaming:** fall back only before the first token. After that, return a clear error.
- **Privacy:** never log prompts or provider keys. Store gateway keys as hashes.

## Detailed requirements

### Request lifecycle

1. Assign a request ID and check the API key. Reject bad input.
2. Check the rate limit for this key.
3. Estimate the maximum cost from input size and `max_tokens`, then reserve it from the budget.
4. Pick the primary provider unless its circuit is open.
5. Call it. On a timeout, 429 or 5xx, try the backup once. Do not retry other 4xx errors.
6. Replace the reservation with the actual cost, or release it if nothing was billed.
7. Record metrics and logs, then return the answer.

### Request and response

```json
{"model": "default", "max_tokens": 200,
 "messages": [{"role": "user", "content": "Hello"}]}
```

The response follows the OpenAI format with `choices` and `usage`. Headers `X-Request-ID` and `X-Provider` show what happened. `model` is an alias that configuration maps to a real model for each provider.

### Data in Redis

| Key | Holds | Expiry |
| --- | --- | --- |
| `key:{hash}` | App name, rate limit, budget | None |
| `rate:{app}:{minute}` | Request count | 2 minutes |
| `spend:{app}:{month}` | Reserved and actual spend, in micro-dollars | 60 days |
| `breaker:{provider}`:\* | Failure count and open state | 30 seconds once open |

API keys are created with a small command-line script. If the gateway crashes mid-request, the reservation stays charged, so the error is never an overspend from forgotten calls.

### Timeouts and circuit breaker

- Each provider gets 10 seconds; the whole request gets 25 seconds.
- 5 consecutive failures open the circuit for 30 seconds.
- After that, one trial request decides whether to close it or open it again.
- A timed-out call may still be billed by the provider, so keep its reservation charged.

### Failure behaviour

| Failure | Behaviour |
| --- | --- |
| Primary slow or failing | Use backup |
| Both failing | 503 with request ID |
| Redis unreachable | 503, no provider call |
| Prometheus unreachable | Requests continue |

### Security

- Provider keys live in AWS Secrets Manager, never in Git or Terraform variables files.
- Public traffic uses HTTPS only. `/metrics` is reachable only inside the network.
- IAM roles get only the permissions they use.
- CI scans code and Terraform for secrets and misconfiguration.

### Metrics

- Requests, by app, provider and status
- Latency, total and gateway overhead
- Tokens and estimated cost, by app
- Fallbacks, circuit state, rate-limit and budget rejections

### Proposed AWS setup

ECS Fargate behind a load balancer, ElastiCache for Redis, ECR for images, Secrets Manager, and remote Terraform state in S3. These cost money while running, so destroy them between demos.

## Phases and test gates

A phase is done only when every test in it passes in CI. Automated tests use the mock provider, so they cost nothing.

### Phase 1: Basic proxy

Build the FastAPI service, the mock provider, API key auth, the chat endpoint and Docker Compose.

| Test | Passes when |
| --- | --- |
| Valid request | Returns 200 with the mock answer |
| Missing or wrong key | Returns 401 and the provider is not called |
| Malformed body | Returns a 4xx error, not a crash |
| Fresh clone | `docker compose up` gives a healthy service |

Deliverables: repository layout (`app/`, `mock/`, `tests/`, `infra/`), key creation script, CI running lint and tests.

### Phase 2: Limits and budgets

Add the Redis rate limiter, budget reservation and the usage endpoint.

| Test | Passes when |
| --- | --- |
| Limit of 10 per minute, 11 requests | The 11th returns 429 |
| 50 parallel requests, budget for 10 | Exactly 10 succeed |
| Failed provider call | Reserved money is released |
| Redis stopped | Returns 503 and the provider is not called |

Deliverables: Lua scripts for rate limit and reservation, a price table per model, `GET /v1/usage`.

### Phase 3: Fallback

Add the second provider, timeouts, a circuit breaker and streaming.

| Test | Passes when |
| --- | --- |
| Primary returns 500 | Backup answers with 200 |
| Primary times out | Backup answers within the total time limit |
| 5 primary failures in a row | Primary is skipped for 30 seconds |
| Primary recovers | Traffic returns after the cool-off |
| Both providers fail | Returns 503 |
| Stream dies halfway | Client receives an error, with no mixed answer |

Deliverables: a common provider interface, breaker logic, and switches that make the mock fail, stall or cut a stream.

### Phase 4: Observability

Add Prometheus metrics, structured logs and a Grafana dashboard.

| Test | Passes when |
| --- | --- |
| 20 known requests | Request and token counts match exactly |
| Forced fallback | Fallback counter goes up |
| Log inspection | No prompts or keys appear |

Deliverables: dashboard saved as JSON in the repository, and one alert for a high error rate.

### Phase 5: Deploy and prove it

Add Terraform, the CI/CD pipeline, real providers and a load test.

| Test | Passes when |
| --- | --- |
| Pull request | Tests and `terraform plan` run automatically |
| Merge to main | Deploys and the smoke test passes |
| Kill primary during load test | At least 99% of requests succeed |
| Gateway overhead with mock provider | p95 under 50 ms at 50 requests per second |
| `terraform destroy` | No billable resources remain |

Deliverables: Terraform modules, deploy workflow, load test script, rollback steps and a runbook.

## Risks

- Real provider calls cost money. Set a cloud budget alert before Phase 5 and keep test prompts short.
- Scope can grow quickly. Anything outside the goals waits for version 2.

## Build specification for the coding agent

This section is final where it is more specific than the sections above.

### Rules for the agent

- Build one phase at a time. Stop when its tests pass and wait for approval.
- Do not add features, services or providers that are not listed.
- Never commit secrets. Never run `terraform apply` or call a paid API without approval.
- If something is missing or contradictory, ask instead of guessing.

### Stack

Python 3.12, FastAPI, Uvicorn, httpx, Pydantic, redis-py (async), Redis 7, prometheus-client, pytest, Ruff, Docker Compose, Terraform, GitHub Actions, k6 for load tests. Pin exact versions in a lock file and image tags.

### Repository layout

```text
app/        main, config, auth, limits, budget, breaker, metrics, providers/
mock/       fake provider
scripts/    create_key.py
config/     models.yaml
tests/      unit/, integration/, load/
observability/  prometheus and grafana files
infra/      terraform
.github/workflows/
```

### Configuration

Both providers must accept the OpenAI chat completions format.

| Variable | Default |
| --- | --- |
| `PRIMARY_BASE_URL`, `BACKUP_BASE_URL` | Mock service |
| `PRIMARY_API_KEY`, `BACKUP_API_KEY` | None, required |
| `REDIS_URL` | `redis://redis:6379/0` |
| `PROVIDER_TIMEOUT_S` / `TOTAL_TIMEOUT_S` | 10 / 25 |
| `BREAKER_FAILURES` / `BREAKER_OPEN_S` | 5 / 30 |

`config/models.yaml` maps the alias `default` to a model name per provider, with input and output price in USD per million tokens. Real names and prices come from the owner.

### API rules

- Send the key as `Authorization: Bearer <key>`. Keys are random 32-byte values, stored as SHA-256 hashes.
- `messages` is required with text content only. `max_tokens` defaults to 512, maximum 2048. `stream` defaults to false. Unknown fields return 400.
- Error body: `{"error": {"code": "...", "message": "...", "request_id": "..."}}`
- A 429 includes `Retry-After`.
- `/v1/usage` returns `app`, `month`, `budget_usd`, `spent_usd`, `remaining_usd`.
- `/healthz` checks the process. `/readyz` also checks Redis.
- `create_key.py --app NAME --rpm N --budget-usd N` prints the key once.

### Limits and cost

- Rate limit uses fixed one-minute windows. Months use UTC.
- Estimated input tokens = UTF-8 bytes of all messages + 10 per message.
- Cost in micro-dollars = tokens × USD price per million tokens, rounded up.
- Reserve using the more expensive of the two providers, atomically in Lua.
- If a successful response has no usage data, keep the full reservation.

### Breaker and streaming

- Redis keys: `breaker:{provider}:failures`, `:open` (30 s expiry) and `:trial` (set if absent, 25 s expiry).
- Timeouts, 429 and 5xx count as failures. A success resets the count.
- Streaming uses server-sent events and is part of version 1. The 10-second timeout applies to the first token. Request usage data from the provider.

### Mock and tests

- The mock accepts `POST /_control` with mode `ok`, `error500`, `error429`, `stall` or `cut_stream`, plus a delay in milliseconds.
- Run two mock containers, one as primary and one as backup.
- For the parallel budget test, delay the mock by 1 second so all reservations overlap.
- Run integration tests against a real Redis container.
- The load test runs k6 at 50 requests per second for 5 minutes against the mocks, switching the primary to `error500` halfway.

### AWS deployment

- Region `ap-south-1`. One ECS Fargate task runs the gateway, Prometheus and Grafana.
- Public subnets without a NAT gateway. The task accepts traffic only from the load balancer.
- Without a domain, allow HTTP only from the owner’s IP and use test keys. With one, use an ACM certificate and HTTPS.
- Grafana is restricted to the owner’s IP, with its password in Secrets Manager. Metrics history may be lost on redeploy.
- GitHub Actions signs in to AWS through OIDC. Deploys need manual approval.
- Roll back by redeploying the previous image tag.

## Inputs needed from the owner

- [ ] Two provider base URLs, API keys, model names and prices (needed in Phase 5)
- [ ] AWS account and GitHub repository (Phase 5)
- [ ] Monthly spending limit for the AWS budget alert (Phase 5)
- [ ] Domain name, if you want HTTPS (optional)

## Done means

All five test gates pass, and the README has an architecture diagram, a comparison with LiteLLM, and a short demo of fallback during load.
