module "network" {
  source          = "./modules/network"
  name            = var.name
  owner_cidr      = var.owner_cidr
  certificate_arn = var.certificate_arn
}
module "service" {
  source                      = "./modules/service"
  name                        = var.name
  image_tag                   = var.image_tag
  primary                     = var.primary
  backup                      = var.backup
  grafana_password_secret_arn = var.grafana_password_secret_arn
  subnet_ids                  = module.network.subnet_ids
  task_security_group_id      = module.network.task_security_group_id
  redis_security_group_id     = module.network.redis_security_group_id
  gateway_target_arn          = module.network.gateway_target_arn
  grafana_target_arn          = module.network.grafana_target_arn
  depends_on                  = [module.network]
}
resource "aws_budgets_budget" "monthly" {
  name         = "${var.name}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }
}
output "gateway_url" { value = "${var.certificate_arn == "" ? "http" : "https"}://${module.network.alb_dns}" }
output "grafana_url" { value = "${var.certificate_arn == "" ? "http" : "https"}://${module.network.alb_dns}:3000" }
output "cluster" { value = module.service.cluster }
output "service" { value = module.service.service }
output "task_definition" { value = module.service.task_definition }
output "repository_url" { value = module.service.repository_url }
