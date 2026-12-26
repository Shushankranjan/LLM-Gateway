# LLM Gateway

Phase 2 adds atomic Redis rate limits, monthly budget reservations and usage reporting to the FastAPI proxy. Rate limits and monthly spend are shared by all keys for an app. Fallback and streaming remain Phase 3 work.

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
TEST_REDIS_URL=redis://localhost:6379/0 pytest tests/integration/test_limits.py -q
```

CI runs these tests against the Compose Redis container, including 50 concurrent requests with a one-second provider delay and budget for exactly 10 reservations. Local runs without `TEST_REDIS_URL` skip that suite. Test keys and counters use unique names and are cleaned up afterwards.
