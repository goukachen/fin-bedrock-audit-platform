locals {
  name_prefix = "${var.project_name}-${var.environment}"

  # monitoring モジュールで保持期間 3 日として事前作成するロググループ名（Lambda・API Gateway の自動作成による無期限保持を防止）
  validator_log_group_name  = "/aws/lambda/${local.name_prefix}-validator"
  chat_log_group_name       = "/aws/lambda/${local.name_prefix}-chat-api"
  api_access_log_group_name = "/aws/apigateway/${local.name_prefix}-chat-api"
}

# ネットワーク基盤（VPC・プライベートサブネット・無料 S3 / DynamoDB Gateway Endpoint・切替式 Interface Endpoint）
module "network" {
  source = "../../modules/network"

  project_name                = var.project_name
  environment                 = var.environment
  vpc_cidr                    = var.vpc_cidr
  availability_zones          = var.availability_zones
  private_subnet_cidrs        = var.private_subnet_cidrs
  enable_private_endpoints    = var.enable_private_endpoints
  interface_endpoint_az_count = 1
  # 会話 API の照会ツール（Athena）を含む 3 サービス。有効化時のみ作成され、時間課金は AZ・サービス単位
  interface_endpoint_services = ["bedrock-runtime", "sns", "athena"]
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
    local.validator_log_group_name,
    local.chat_log_group_name,
    local.api_access_log_group_name,
  ]
}

# 生成 AI 監査基盤（Guardrails による PII 保護・プロンプトインジェクション防御）
module "bedrock" {
  source = "../../modules/bedrock"

  project_name     = var.project_name
  environment      = var.environment
  default_model_id = var.bedrock_model_id
}

# 分析基盤（Glue Data Catalog・スキャン量上限付き Athena ワークグループ）
module "analytics" {
  source = "../../modules/analytics"

  project_name         = var.project_name
  environment          = var.environment
  processed_bucket_id  = module.storage.processed_bucket_id
  raw_bucket_id        = module.storage.raw_bucket_id
  quarantine_bucket_id = module.storage.quarantine_bucket_id
  force_destroy        = var.force_destroy_buckets
}

# マルチユーザー会話履歴（DynamoDB オンデマンド・30 日 TTL）
module "chat_history" {
  source = "../../modules/chat_history"

  project_name = var.project_name
  environment  = var.environment
}

# 認証基盤（Cognito ユーザープール・自己サインアップ禁止）
module "auth" {
  source = "../../modules/auth"

  project_name              = var.project_name
  environment               = var.environment
  enable_password_auth_flow = var.enable_password_auth_flow
}

# 監査ログ基盤（会話 API の監査イベント・CloudTrail による直接アクセスの記録）
module "audit_log" {
  source = "../../modules/audit_log"

  project_name                     = var.project_name
  environment                      = var.environment
  retention_days                   = var.audit_log_retention_days
  force_destroy                    = var.force_destroy_buckets
  enable_cloudtrail                = var.enable_cloudtrail
  existing_management_trail_bucket = var.existing_management_trail_bucket
  sensitive_bucket_arns            = [module.storage.raw_bucket_arn, module.storage.quarantine_bucket_arn]
  chat_table_arn                   = module.chat_history.table_arn
  glue_database_name               = module.analytics.glue_database_name
  bytes_scanned_cutoff_per_query   = module.analytics.bytes_scanned_cutoff_per_query
}

# コンピュート基盤（VPC 内 Lambda 2 関数・対象 ARN 限定の最小権限 IAM）
module "compute" {
  source = "../../modules/compute"

  project_name         = var.project_name
  environment          = var.environment
  source_dir           = "${path.root}/../../../src"
  validator_layer_arns = var.validator_layer_arns

  vpc_id                  = module.network.vpc_id
  vpc_cidr_block          = module.network.vpc_cidr_block
  subnet_ids              = module.network.private_subnet_ids
  gateway_prefix_list_ids = module.network.gateway_endpoint_prefix_list_ids

  raw_bucket_id         = module.storage.raw_bucket_id
  raw_bucket_arn        = module.storage.raw_bucket_arn
  processed_bucket_id   = module.storage.processed_bucket_id
  processed_bucket_arn  = module.storage.processed_bucket_arn
  quarantine_bucket_id  = module.storage.quarantine_bucket_id
  quarantine_bucket_arn = module.storage.quarantine_bucket_arn

  chat_table_name             = module.chat_history.table_name
  chat_table_arn              = module.chat_history.table_arn
  chat_ttl_attribute_name     = module.chat_history.ttl_attribute_name
  chat_message_retention_days = module.chat_history.message_retention_days

  bedrock_model_id              = module.bedrock.default_model_id
  bedrock_inference_profile_arn = module.bedrock.inference_profile_arn
  bedrock_foundation_model_arns = module.bedrock.foundation_model_arns
  guardrail_id                  = module.bedrock.guardrail_id
  guardrail_arn                 = module.bedrock.guardrail_arn
  guardrail_profile_arns        = module.bedrock.guardrail_profile_arns
  guardrail_version             = module.bedrock.guardrail_version
  output_guardrail_id           = module.bedrock.output_guardrail_id
  output_guardrail_arn          = module.bedrock.output_guardrail_arn
  output_guardrail_version      = module.bedrock.output_guardrail_version

  athena_workgroup_name     = module.analytics.athena_workgroup_name
  athena_workgroup_arn      = module.analytics.athena_workgroup_arn
  athena_database_name      = module.analytics.dbt_database_names["marts"]
  athena_results_bucket_arn = module.analytics.athena_results_bucket_arn

  audit_log_bucket_id      = module.audit_log.bucket_id
  audit_log_bucket_arn     = module.audit_log.bucket_arn
  audit_chat_events_prefix = module.audit_log.chat_events_prefix

  alerts_topic_arn         = module.monitoring.sns_topic_arn
  validator_log_group_name = module.monitoring.log_group_names[local.validator_log_group_name]
  validator_log_group_arn  = module.monitoring.log_group_arns[local.validator_log_group_name]
  chat_log_group_name      = module.monitoring.log_group_names[local.chat_log_group_name]
  chat_log_group_arn       = module.monitoring.log_group_arns[local.chat_log_group_name]
}

# 会話 API（HTTP API・Cognito JWT オーソライザー・スロットリング）
module "api" {
  source = "../../modules/api"

  project_name             = var.project_name
  environment              = var.environment
  chat_function_name       = module.compute.chat_function_name
  chat_function_invoke_arn = module.compute.chat_function_invoke_arn
  jwt_issuer_url           = module.auth.issuer_url
  jwt_audiences            = [module.auth.user_pool_client_id]
  access_log_group_arn     = module.monitoring.log_group_arns[local.api_access_log_group_name]
}
