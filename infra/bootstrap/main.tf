terraform {
  required_version = ">= 1.11.0, < 2.0.0"
  required_providers {
    aws = { source = "hashicorp/aws", version = "5.100.0" }
  }
}
provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = [var.aws_account_id]
  default_tags { tags = { Project = "llm-gateway", ManagedBy = "Terraform" } }
}
locals {
  account = var.aws_account_id
  name    = "llm-gateway"
  bucket  = "llm-gateway-state-${var.aws_account_id}-us-east-1"
  roles   = [for suffix in ["execution", "task"] : "arn:aws:iam::${local.account}:role/${local.name}-${suffix}"]
}
resource "aws_s3_bucket" "state" { bucket = local.bucket }
resource "aws_s3_bucket_public_access_block" "state" {
  bucket                  = aws_s3_bucket.state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}
resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id
  versioning_configuration { status = "Enabled" }
}
# Temporary demo: S3-managed AES256 encryption avoids a separately billed KMS key.
# Public access is blocked and the bucket policy requires TLS.
# trivy:ignore:AVD-AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}
resource "aws_s3_bucket_policy" "state" {
  bucket = aws_s3_bucket.state.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect    = "Deny", Principal = "*", Action = "s3:*",
    Resource  = [aws_s3_bucket.state.arn, "${aws_s3_bucket.state.arn}/*"],
    Condition = { Bool = { "aws:SecureTransport" = "false" } }
  }] })
}
resource "aws_ecr_repository" "images" {
  for_each             = toset(["gateway", "prometheus", "grafana"])
  name                 = "${local.name}/${each.value}"
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration { scan_on_push = true }
}
resource "aws_secretsmanager_secret" "keys" {
  for_each                = toset(["primary", "backup", "grafana"])
  name                    = "${local.name}/${each.value}"
  recovery_window_in_days = 7
}
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}
resource "aws_iam_role" "deploy" {
  name                 = "${local.name}-deploy"
  max_session_duration = 3600
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Principal = { Federated = aws_iam_openid_connect_provider.github.arn },
    Action = "sts:AssumeRoleWithWebIdentity", Condition = { StringEquals = {
      "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com",
      "token.actions.githubusercontent.com:sub" = "repo:Shushankranjan@112843303/LLM-Gateway@1512365397:environment:production"
    } }
  }] })
}
resource "aws_iam_role_policy" "deploy" {
  name   = "temporary-gateway-deployment"
  role   = aws_iam_role.deploy.id
  policy = templatefile("${path.module}/deploy-policy.json.tftpl", { account_id = var.aws_account_id })
}
output "state_bucket" { value = aws_s3_bucket.state.id }
output "deploy_role_arn" { value = aws_iam_role.deploy.arn }
output "secret_arns" { value = { for key, secret in aws_secretsmanager_secret.keys : key => secret.arn } }

variable "aws_account_id" {
  type = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "Supply the intended 12-digit AWS account ID."
  }
}
