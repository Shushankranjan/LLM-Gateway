# Deployment inputs

The temporary demo uses us-east-1. Its total test-session budget is USD 10;
this is not a recurring allowance. The owner will try it manually 5–6 times
and explicitly request teardown afterward. AWS charges continue while idle.
The AWS budget alert is monitoring, not a hard spending cap.

Account identifiers, owner email/IP, secret ARNs and live resource names belong
in gitignored `infra/deploy.auto.tfvars.json`, bootstrap input files and GitHub
production environment variables. Do not commit those values or secret values.
`infra/terraform.tfvars.example` contains placeholders only.

Provider configuration:
- Primary: Google Gemini, `gemini-3.5-flash-lite`, using
  `https://generativelanguage.googleapis.com/v1beta/openai/`.
  Text prices: USD 0.30 input and USD 2.50 output per million tokens.
- Backup: OpenRouter, `google/gemma-4-31b-it:free`, using
  `https://openrouter.ai/api/v1`. The catalog lists zero text-token prices;
  free-provider rate limits still apply. The owner approved this replacement
  after the original Llama free model disappeared from the catalog.

Recheck model availability and pricing before each deployment. Keep provider
keys in Secrets Manager and pass only their ARNs to Terraform. Runtime values
are injected into the container; secret values never enter Terraform state.

The owner approved a main-only production environment requiring owner review,
with self-review enabled for this single-owner demo. The temporary runner uses
isolated named volumes and its own Docker daemon without host credentials.

Phase 5 remains incomplete until CI, deployed smoke/provider checks, load gates,
and the owner-requested teardown are verified. Local validation is not cloud
deployment evidence. Keep dated run evidence under gitignored `artifacts/`.
