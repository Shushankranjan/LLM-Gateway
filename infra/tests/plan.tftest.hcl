mock_provider "aws" {
  mock_resource "aws_lb" {
    defaults        = { dns_name = "gateway.example.com", arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/gateway/1234567890123456" }
    override_during = plan
  }
}
variables {
  owner_cidr                  = "192.0.2.1/32"
  monthly_budget_usd          = 10
  alert_email                 = "owner@example.com"
  image_tag                   = "0123456789012345678901234567890123456789"
  grafana_password_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:grafana-example"
  primary = {
    base_url    = "https://primary.example.com/v1", model = "test-model"
    input_price = "1", output_price = "2"
    secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:primary-example"
  }
  backup = {
    base_url    = "https://backup.example.com/v1", model = "test-model"
    input_price = "1", output_price = "2"
    secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:backup-example"
  }
}
run "http_owner_only" {
  command = plan
  assert {
    condition     = startswith(output.gateway_url, "http://")
    error_message = "No-certificate deployment must select HTTP."
  }
  assert {
    condition     = aws_budgets_budget.monthly.limit_amount == "10"
    error_message = "Use the owner's explicit budget."
  }
}
run "reject_public_access" {
  command = plan
  variables { owner_cidr = "0.0.0.0/0" }
  expect_failures = [var.owner_cidr]
}
run "reject_mutable_image" {
  command = plan
  variables { image_tag = "latest" }
  expect_failures = [var.image_tag]
}
