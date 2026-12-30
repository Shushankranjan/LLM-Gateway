`models.yaml` maps aliases to provider model names and input/output USD prices per million tokens. It uses JSON syntax (a YAML subset) so the gateway needs no YAML parser dependency.

The checked-in prices are synthetic mock prices, not real provider pricing. Both primary and backup prices are included so reservations use the more expensive provider. Each attempt sends the selected provider's model mapping upstream and reconciles usage at that provider's price.

## Local provider keys

Store `PRIMARY_API_KEY` (Gemini) and `BACKUP_API_KEY` (OpenRouter) in the
project-root `.env`, with mode `600`. Git and Docker build context exclude this
file. Docker Compose reads it when the explicit provider override is selected:

```sh
docker compose -f compose.yaml -f compose.providers.yaml config --quiet
# Start only when ready to allow real-provider traffic:
docker compose -f compose.yaml -f compose.providers.yaml up --build --wait
```

The override loads `models.providers.yaml` and requires both keys. Ordinary
`docker compose up` still uses mock keys and models. Avoid printing the expanded
Compose configuration or container environment because they contain credentials.
Do not run the mock-control integration scripts against the provider stack.
Recreate the mock gateway with `docker compose up --force-recreate --wait gateway`
before running mock tests again.

Gemini prices in the provider table are standard paid-tier estimates; an eligible
free-tier Gemini project may charge nothing. The OpenRouter model uses the explicit
`:free` endpoint. Model availability and free-tier quotas still need verification
with your accounts. No provider traffic is sent by configuration validation.
