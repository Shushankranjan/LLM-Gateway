# Phase 5 infrastructure

Deployment is prepared for `us-east-1`, per the owner's override of the PRD.
See [confirmed inputs](../docs/deployment-inputs.md) and the [runbook](../docs/runbook.md).
No apply is part of local validation.

```sh
terraform init -backend=false
terraform fmt -check -recursive
terraform validate
terraform test
```

Use Terraform 1.11.4 (`.terraform-version`). The tests use a mocked AWS provider
and run plans without credentials. They are not evidence of a successful AWS
plan, deployment, or destroy. CI runs these plans on every pull request, including forks.

`modules/network` creates two public subnets, no NAT gateway, an owner-IP-only
ALB, and separate load balancer/task/Redis security groups. Tasks accept inbound
traffic only from the ALB. Prometheus and metrics bind to task loopback.
`modules/service` creates one Fargate task containing gateway, Prometheus, and
Grafana; Redis uses TLS, encryption at rest, and `noeviction`.

The `bootstrap/` root provisions the prerequisites below with separate local
Terraform state. Keep that state until teardown; it does not contain provider key
values. Its deployment role trusts only this repository's immutable OIDC subject
and `production` environment.

Prerequisites, provisioned separately before deploying:

- An encrypted, versioned S3 state bucket with public access blocked. Use S3
  native locking (`use_lockfile=true`); restrict state access to deployment admins.
- Three ECR repositories: `llm-gateway/gateway`, `llm-gateway/prometheus`, and
  `llm-gateway/grafana`, with immutable tags and image scanning enabled.
- Three Secrets Manager secrets in us-east-1: primary key, backup key, and Grafana
  password. Store raw string values; Terraform receives ARNs only. Use the
  default Secrets Manager encryption key, or separately grant decrypt access
  for a custom KMS key.
- GitHub OIDC provider and a deployment role restricted to this repository's
  protected `production` environment. Match the actual OIDC subject format
  (new repositories may include immutable repository/owner IDs). Require
  audience `sts.amazonaws.com`; never trust all repositories or PR subjects.
- Give the deployment role only state-bucket access, push/read access to these
  ECR repositories, and the resource management actions required by these
  modules. Restrict `iam:PassRole` to the two gateway ECS roles and
  `iam:PassedToService=ecs-tasks.amazonaws.com`. Review the concrete account
  policy before bootstrap; no account-wide administrator policy is supplied.
- A dedicated Linux runner labelled `gateway-deploy`, with Docker, AWS CLI,
  outbound internet access and the owner's allowed egress IP. Do not register it
  for untrusted pull-request jobs. This keeps the demo ALB restricted to one IP.

The runtime execution role reads only the three secret ARNs and the three ECR
repositories. The runtime task role only supports ECS Exec administration.

GitHub environment `production` requires owner review and permits only `main`.
For this single-owner temporary demo, self-review is allowed so the owner can
approve their own deployment; an independent reviewer is not available. Configure the account, role, state bucket and input JSON as environment
**secrets**, so account-specific metadata is masked from public workflow logs.
`GATEWAY_URL` may remain an environment variable:

| Variable | Value |
| --- | --- |
| `AWS_ACCOUNT_ID` | Your 12-digit AWS account ID |
| `AWS_DEPLOY_ROLE_ARN` | Bootstrap role ARN |
| `TF_STATE_BUCKET` | Bootstrap bucket name |
| `TF_INPUTS_JSON` | JSON equivalent of `terraform.tfvars.example`, with confirmed values |
| `GATEWAY_URL` | ALB HTTP URL, or certificate-matching HTTPS domain |

For HTTP, leave `GATEWAY_URL` empty to discover it from Terraform outputs. HTTPS requires DNS pointing to the ALB;
the AWS-generated ALB DNS name does not match your ACM certificate.

CI completion on main queues a protected deployment. The job publishes three
images tagged with the tested commit SHA, creates a saved Terraform plan,
applies that plan, and runs readiness/authentication checks through the ALB.
Approval of this environment permits that deployment; it does not call paid
provider APIs. Approve only after reviewing CI and the inputs. A real AWS plan
is generated in the protected job; PR plans use mocked AWS and do not detect drift.

References: [Terraform mock providers](https://developer.hashicorp.com/terraform/language/tests/mocking),
[GitHub OIDC on AWS](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws).

The scanner has resource-local exceptions for the PRD's deliberate internet-facing
ALB, owner-IP-only HTTP demo, and outbound TCP 443 to provider/AWS endpoints with
changing addresses. Other high/critical findings fail CI. Container images run
as explicit non-root users.
