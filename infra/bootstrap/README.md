# Temporary demo bootstrap

Use Terraform 1.11.4. This root creates the project's encrypted/private S3 state
bucket, three immutable ECR repositories, three Secrets Manager containers,
GitHub OIDC provider, and narrowly scoped deployment role. Secret values are
uploaded separately and must never be passed to Terraform.

Copy `terraform.tfvars.example` to a gitignored `.tfvars` file and set your
account ID. Run `terraform init`, `terraform plan -out=bootstrap.tfplan`, review the plan,
then `terraform apply bootstrap.tfplan`. The backend for this root is local;
keep its gitignored state file until all resources have been removed. The main
infrastructure root uses the created S3 bucket under `gateway/terraform.tfstate`.

Teardown order, only after the owner requests it:
1. Destroy the main infrastructure using its remote state.
2. Save the teardown evidence outside the state bucket.
3. Delete all images in the three project ECR repositories.
4. Empty all versions and delete markers in the project state bucket.
5. Plan and apply destruction of this bootstrap root.
6. Verify no project billable resources remain. Secrets are scheduled for
   deletion with a seven-day recovery window; record this status and verify
   the provider's billing treatment before claiming the final cost gate.

Do not reuse this bootstrap for shared resources: the OIDC provider and each
resource created here are intended to be owned by this disposable project.
