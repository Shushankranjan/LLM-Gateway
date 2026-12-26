# LLM Gateway

Phase 1 provides a FastAPI chat proxy, a mock provider, Redis-backed API key authentication and a local Docker Compose setup. Limits, budget enforcement and fallback are planned for later phases; the RPM and budget values saved with a key are not enforced yet.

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
