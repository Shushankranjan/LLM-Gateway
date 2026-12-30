variable "name" {
  type    = string
  default = "llm-gateway"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,19}$", var.name))
    error_message = "Use 3-20 lowercase letters, digits or hyphens."
  }
}
variable "owner_cidr" {
  type = string
  validation {
    condition     = can(cidrhost(var.owner_cidr, 0)) && can(regex("/32$", var.owner_cidr))
    error_message = "Supply the owner's IPv4 /32; unrestricted access is not allowed."
  }
}
variable "certificate_arn" {
  type    = string
  default = ""
}
variable "monthly_budget_usd" {
  type = number
  validation {
    condition     = var.monthly_budget_usd > 0
    error_message = "Budget must be positive."
  }
}
variable "alert_email" {
  type = string
  validation {
    condition     = can(regex("^[^@ ]+@[^@ ]+\\.[^@ ]+$", var.alert_email))
    error_message = "A budget alert email is required."
  }
}
variable "image_tag" {
  type = string
  validation {
    condition     = can(regex("^[0-9a-f]{40}$", var.image_tag))
    error_message = "Deploy an immutable full Git commit SHA."
  }
}
variable "primary" {
  type = object({ base_url = string, model = string, input_price = string,
  output_price = string, secret_arn = string })
  validation {
    condition = startswith(var.primary.base_url, "https://") && length(var.primary.model) > 0 && can(
      regex("^arn:aws:secretsmanager:us-east-1:[0-9]{12}:secret:", var.primary.secret_arn)) && try(
    tonumber(var.primary.input_price) >= 0 && tonumber(var.primary.output_price) >= 0, false)
    error_message = "Primary requires HTTPS, a model, nonnegative USD prices and a Northern Virginia secret ARN."
  }
}
variable "backup" {
  type = object({ base_url = string, model = string, input_price = string,
  output_price = string, secret_arn = string })
  validation {
    condition = startswith(var.backup.base_url, "https://") && length(var.backup.model) > 0 && can(
      regex("^arn:aws:secretsmanager:us-east-1:[0-9]{12}:secret:", var.backup.secret_arn)) && try(
    tonumber(var.backup.input_price) >= 0 && tonumber(var.backup.output_price) >= 0, false)
    error_message = "Backup requires HTTPS, a model, nonnegative USD prices and a Northern Virginia secret ARN."
  }
}
variable "grafana_password_secret_arn" {
  type = string
  validation {
    condition     = can(regex("^arn:aws:secretsmanager:us-east-1:[0-9]{12}:secret:", var.grafana_password_secret_arn))
    error_message = "Supply an existing Northern Virginia Secrets Manager ARN for Grafana's password."
  }
}
