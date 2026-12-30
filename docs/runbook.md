# Operations runbook

## Deploy and verify

Complete [infrastructure prerequisites](../infra/README.md). Review the monthly
budget alert before creating compute resources. The owner has a USD 10 total
test-session budget, not a recurring monthly allowance. The USD 10 monthly
AWS Budget alert is monitoring only, not a spending cap. Leave the demo
available for the owner's 5–6 manual tests and wait for their explicit teardown
instruction. Charges continue while idle; complete teardown promptly once
requested. Include provider charges and all AWS prerequisites in the accounting.

Keep API keys out of chat, files in Git, Terraform variables and command history.
Enter provider keys directly in AWS Secrets Manager. Configure the model names,
prices in USD per million tokens and full OpenAI-compatible API paths. The
provider adapter preserves paths such as `/v1beta/openai`.

After deployment, run `python scripts/deploy_smoke.py` with `GATEWAY_URL` set.
It checks readiness, authentication and that `/metrics` is not publicly served;
it does not prove paid-provider interoperability. Only after explicit approval,
create a short-lived gateway key through ECS Exec:

```sh
python scripts/create_key.py --app demo --rpm 10 --budget-usd 0.01
```

The script prints the key once. Send one short prompt with a small `max_tokens`
and verify `X-Request-ID`, `X-Provider`, usage and the Grafana counters. Compare
reported token usage with the provider dashboard before relying on budget bounds.
Use test keys and non-sensitive prompts for the IP-restricted HTTP demo.

## Load and fallback demonstration

```sh
docker compose up --build --wait
python tests/load/run.py
```

This requires Docker and the locked Python dependencies. The harness verifies
the running gateway uses both local mocks, creates an isolated app/key, drives
50 requests/second for five minutes and changes primary to `error500` halfway.
It checks at least 99% successful responses, no dropped iterations, backup
responses, and p95 gateway overhead below 50 ms from per-request structured logs.
It restores both mocks and removes its keys. Run only against a disposable stack;
other integration tests must not modify mock controls concurrently.
Reports are written to `artifacts/load-report.json` and `artifacts/k6-summary.json`.
CI uploads these reports. Graph total latency and overhead separately in Grafana.

## Rollback

1. Find the previous successful full commit SHA; confirm all three images still
   exist in ECR. Keep at least the last two successful releases.
2. Dispatch **Deploy** on main with that SHA as `image_tag` and approve the
   protected environment. It reuses the existing images and the current
   infrastructure configuration.
3. Require smoke checks to pass and verify readiness, error rate and fallback
   counters. The ECS circuit breaker also rolls back unhealthy task starts.

Image rollback does not revert Terraform changes. If infrastructure caused the
failure, review and revert that configuration separately before applying it.

## Diagnose

- **503:** check Redis reachability/TLS first, then provider failures and breaker
  state. Redis failures intentionally reject calls to preserve spend limits.
- **402 / 429:** inspect `/v1/usage`, app budget and RPM. Do not delete counters
  to bypass enforcement.
- **High errors:** correlate structured request IDs with CloudWatch logs; never
  add prompt bodies or provider credentials to logs.
- **Unhealthy task:** inspect ECS events, ECR image existence, secret ARNs and
  the execution role. All three containers must remain healthy/running.
- **No dashboard history:** Prometheus storage is ephemeral by design.
- **Cannot reach demo:** recheck the owner's public IP and update its /32 via a
  reviewed Terraform plan. Do not open the ALB to all IPs.

## Destroy and account for leftovers

After approval, initialize the same backend and use the same input file:

```sh
terraform -chdir=infra plan -destroy -out=destroy.tfplan
terraform -chdir=infra apply destroy.tfplan
terraform -chdir=infra state list
```

Confirm no running ECS tasks, ALB/listeners, Redis replication groups, retained
snapshots, ENIs/public IPv4 allocations, or CloudWatch log groups remain for the
project. Check resource tags in us-east-1 and the billing dashboard after its
reporting delay. An empty Terraform state alone does not prove zero charges.

The state bucket, ECR repositories/images, Secrets Manager secrets and OIDC role
are external prerequisites and are NOT destroyed by this root module. Delete
project-owned ECR repositories/images, schedule deletion of project secrets,
empty all versions/delete markers in the state bucket and delete the bucket
last, after saving any required audit evidence. Remove project-only IAM roles
and the dedicated runner. Do not delete shared resources. Record retained shared
resources and their costs explicitly; do not mark the zero-billable-resources
gate passed while any project billable resource remains.

## Phase status

Mock tests and local infrastructure validation can be completed without AWS.
The real AWS plan, protected main deployment, provider interoperability and
complete teardown remain pending. Bootstrap resources and provider secrets are
configured for the owner-authorized temporary test session. Do not mark Phase 5 done before CI and
all cloud gates pass.
