# ネットワーク基盤（VPC・プライベートサブネット・無料 S3 Gateway Endpoint）
module "network" {
  source = "../../modules/network"

  project_name             = var.project_name
  environment              = var.environment
  vpc_cidr                 = var.vpc_cidr
  availability_zones       = var.availability_zones
  private_subnet_cidrs     = var.private_subnet_cidrs
  enable_private_endpoints = var.enable_private_endpoints
}

# ストレージ基盤（SSE-S3 暗号化・パブリックアクセス完全遮断の 3層バケット）
module "storage" {
  source = "../../modules/storage"

  project_name              = var.project_name
  environment               = var.environment
  force_destroy             = var.force_destroy_buckets
  enable_versioning         = false
  lifecycle_expiration_days = 30
}

# コスト監視・ログ保持基盤（月額 $1.00 予算アラート・CloudWatch Logs 3 日保持）
module "monitoring" {
  source = "../../modules/monitoring"

  project_name                   = var.project_name
  environment                    = var.environment
  monthly_budget_limit_usd       = var.monthly_budget_limit_usd
  budget_alert_threshold_percent = 80
  alert_email_addresses          = var.alert_email_addresses
  log_retention_in_days          = 3
  log_group_names = [
    "/aws/lambda/${var.project_name}-${var.environment}-validator",
  ]
}
