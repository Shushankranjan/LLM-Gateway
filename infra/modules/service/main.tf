variable "name" { type = string }
variable "image_tag" { type = string }
variable "primary" {
  type = object({ base_url = string, model = string, input_price = string,
  output_price = string, secret_arn = string })
}
variable "backup" {
  type = object({ base_url = string, model = string, input_price = string,
  output_price = string, secret_arn = string })
}
variable "grafana_password_secret_arn" { type = string }
variable "subnet_ids" { type = list(string) }
variable "task_security_group_id" { type = string }
variable "redis_security_group_id" { type = string }
variable "gateway_target_arn" { type = string }
variable "grafana_target_arn" { type = string }
data "aws_ecr_repository" "images" {
  for_each = toset(["gateway", "prometheus", "grafana"])
  name     = "${var.name}/${each.value}"
}
resource "aws_cloudwatch_log_group" "this" {
  name              = "/ecs/${var.name}"
  retention_in_days = 7
}
resource "aws_elasticache_subnet_group" "this" {
  name       = var.name
  subnet_ids = var.subnet_ids
}
resource "aws_elasticache_parameter_group" "this" {
  name   = var.name
  family = "redis7"
  parameter {
    name  = "maxmemory-policy"
    value = "noeviction"
  }
}
resource "aws_elasticache_replication_group" "this" {
  replication_group_id       = var.name
  description                = "Gateway limits and budgets"
  engine                     = "redis"
  engine_version             = "7.1"
  node_type                  = "cache.t4g.micro"
  num_cache_clusters         = 1
  automatic_failover_enabled = false
  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
  transit_encryption_mode    = "required"
  subnet_group_name          = aws_elasticache_subnet_group.this.name
  security_group_ids         = [var.redis_security_group_id]
  parameter_group_name       = aws_elasticache_parameter_group.this.name
  snapshot_retention_limit   = 0
  apply_immediately          = true
}
locals {
  assume_task = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow",
  Principal = { Service = "ecs-tasks.amazonaws.com" }, Action = "sts:AssumeRole" }] })
  model_config = jsonencode({ default = {
    for name, provider in { primary = var.primary, backup = var.backup } : name => {
      model                         = provider.model, input_usd_per_million = provider.input_price,
      output_usd_per_million        = provider.output_price
    }
  } })
  logging = { logDriver = "awslogs", options = {
    awslogs-group  = aws_cloudwatch_log_group.this.name,
    awslogs-region = "us-east-1", awslogs-stream-prefix = "ecs"
  } }
}
resource "aws_iam_role" "execution" {
  name               = "${var.name}-execution"
  assume_role_policy = local.assume_task
}
resource "aws_iam_role_policy" "execution" {
  role = aws_iam_role.execution.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [
    { Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = "*" },
    { Effect = "Allow", Action = ["ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer",
    "ecr:BatchGetImage"], Resource = [for repository in data.aws_ecr_repository.images : repository.arn] },
    { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"],
    Resource = "${aws_cloudwatch_log_group.this.arn}:*" },
    { Effect = "Allow", Action = ["secretsmanager:GetSecretValue"],
    Resource = distinct([var.primary.secret_arn, var.backup.secret_arn, var.grafana_password_secret_arn]) }
  ] })
}
resource "aws_iam_role" "task" {
  name               = "${var.name}-task"
  assume_role_policy = local.assume_task
}
# ECS Exec permits key administration without exposing Redis or a shell port.
resource "aws_iam_role_policy" "exec" {
  role = aws_iam_role.task.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow",
    Action = ["ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel",
  "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"], Resource = "*" }] })
}
resource "aws_ecs_cluster" "this" { name = var.name }
resource "aws_ecs_task_definition" "this" {
  family                   = var.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "1024"
  memory                   = "2048"
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  container_definitions = jsonencode([
    {
      name            = "gateway", image = "${data.aws_ecr_repository.images["gateway"].repository_url}:${var.image_tag}",
      essential       = true, memoryReservation = 384,
      portMappings    = [{ containerPort = 8000 }], logConfiguration = local.logging,
      linuxParameters = { initProcessEnabled = true },
      environment = [
        { name = "REDIS_URL", value = "rediss://${aws_elasticache_replication_group.this.primary_endpoint_address}:6379/0" },
        { name = "METRICS_HOST", value = "127.0.0.1" },
        { name = "PRIMARY_BASE_URL", value = var.primary.base_url },
        { name = "BACKUP_BASE_URL", value = var.backup.base_url },
        { name = "MODELS_JSON", value = local.model_config }
      ],
      secrets = [{ name = "PRIMARY_API_KEY", valueFrom = var.primary.secret_arn },
      { name = "BACKUP_API_KEY", valueFrom = var.backup.secret_arn }],
      healthCheck = { command = ["CMD", "python", "-c",
        "import urllib.request; urllib.request.urlopen('http://localhost:8000/readyz')"],
      interval = 30, timeout = 5, retries = 3, startPeriod = 20 }
    },
    {
      name      = "prometheus", image = "${data.aws_ecr_repository.images["prometheus"].repository_url}:${var.image_tag}",
      essential = true, memoryReservation = 384, logConfiguration = local.logging,
      command = ["--config.file=/etc/prometheus/prometheus.yml", "--web.listen-address=127.0.0.1:9090",
      "--storage.tsdb.retention.time=24h", "--storage.tsdb.retention.size=256MB"]
    },
    {
      name         = "grafana", image = "${data.aws_ecr_repository.images["grafana"].repository_url}:${var.image_tag}",
      essential    = true, memoryReservation = 384, logConfiguration = local.logging,
      portMappings = [{ containerPort = 3000 }],
      environment = [{ name = "GF_AUTH_ANONYMOUS_ENABLED", value = "false" },
        { name = "GF_ANALYTICS_REPORTING_ENABLED", value = "false" },
      { name = "GF_USERS_ALLOW_SIGN_UP", value = "false" }],
      secrets = [{ name = "GF_SECURITY_ADMIN_PASSWORD", valueFrom = var.grafana_password_secret_arn }]
    }
  ])
}
resource "aws_ecs_service" "this" {
  name                              = var.name
  cluster                           = aws_ecs_cluster.this.id
  task_definition                   = aws_ecs_task_definition.this.arn
  desired_count                     = 1
  launch_type                       = "FARGATE"
  platform_version                  = "1.4.0"
  enable_execute_command            = true
  wait_for_steady_state             = true
  health_check_grace_period_seconds = 60
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  network_configuration {
    subnets          = var.subnet_ids
    security_groups  = [var.task_security_group_id]
    assign_public_ip = true
  }
  load_balancer {
    target_group_arn = var.gateway_target_arn
    container_name   = "gateway"
    container_port   = 8000
  }
  load_balancer {
    target_group_arn = var.grafana_target_arn
    container_name   = "grafana"
    container_port   = 3000
  }
  depends_on = [aws_iam_role_policy.execution, aws_iam_role_policy.exec]
}
output "cluster" { value = aws_ecs_cluster.this.name }
output "service" { value = aws_ecs_service.this.name }
output "task_definition" { value = aws_ecs_task_definition.this.arn }
output "repository_url" { value = data.aws_ecr_repository.images["gateway"].repository_url }
