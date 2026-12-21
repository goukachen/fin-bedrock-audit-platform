output "vpc_id" {
  description = "dev 環境 VPC の ID"
  value       = module.network.vpc_id
}

output "private_subnet_ids" {
  description = "dev 環境プライベートサブネット ID の一覧"
  value       = module.network.private_subnet_ids
}

output "s3_gateway_endpoint_id" {
  description = "dev 環境の無料 S3 Gateway VPC Endpoint ID"
  value       = module.network.s3_gateway_endpoint_id
}

output "raw_bucket_id" {
  description = "取込元（raw）S3 バケット名"
  value       = module.storage.raw_bucket_id
}

output "processed_bucket_id" {
  description = "検証済 Parquet（processed）S3 バケット名"
  value       = module.storage.processed_bucket_id
}

output "quarantine_bucket_id" {
  description = "異常隔離（quarantine）S3 バケット名"
  value       = module.storage.quarantine_bucket_id
}

output "alerts_sns_topic_arn" {
  description = "アラート通知用 SNS トピック ARN"
  value       = module.monitoring.sns_topic_arn
}

output "monthly_budget_name" {
  description = "月額 $1.00 予算アラート名"
  value       = module.monitoring.budget_name
}

output "managed_log_group_names" {
  description = "保持期間 3 日で管理される CloudWatch Log Group 名の一覧"
  value       = module.monitoring.log_group_names
}

output "dynamodb_gateway_endpoint_id" {
  description = "dev 環境の無料 DynamoDB Gateway VPC Endpoint ID"
  value       = module.network.dynamodb_gateway_endpoint_id
}

output "interface_endpoint_ids" {
  description = "有効化中の Interface VPC Endpoint ID のマップ（無効時は空マップ）"
  value       = module.network.interface_endpoint_ids
}

output "guardrail_id" {
  description = "監査用 Bedrock Guardrail の ID"
  value       = module.bedrock.guardrail_id
}

output "athena_workgroup_name" {
  description = "スキャン量上限付き Athena ワークグループ名"
  value       = module.analytics.athena_workgroup_name
}

output "chat_history_table_name" {
  description = "マルチユーザー会話履歴 DynamoDB テーブル名"
  value       = module.chat_history.table_name
}

output "validator_function_name" {
  description = "取引 CSV 検証 Lambda の関数名"
  value       = module.compute.validator_function_name
}

output "chat_function_name" {
  description = "会話 API Lambda の関数名"
  value       = module.compute.chat_function_name
}

output "cognito_user_pool_id" {
  description = "Cognito ユーザープール ID（テスト利用者作成用）"
  value       = module.auth.user_pool_id
}

output "cognito_user_pool_client_id" {
  description = "会話 API 用 Cognito アプリクライアント ID（トークン取得用）"
  value       = module.auth.user_pool_client_id
}

output "chat_api_endpoint" {
  description = "会話 HTTP API の呼び出し URL"
  value       = module.api.api_endpoint
}

output "athena_results_bucket_id" {
  description = "Athena クエリ結果・dbt テーブルデータ用 S3 バケット名（dbt-athena 実行時に環境変数 DBT_ATHENA_RESULTS_BUCKET へ設定）"
  value       = module.analytics.athena_results_bucket_id
}

output "dbt_database_names" {
  description = "dbt-athena の層名と出力先 Glue データベース名の対応"
  value       = module.analytics.dbt_database_names
}

output "audit_log_bucket_id" {
  description = "監査ログ（監査イベント・CloudTrail ログ）用 S3 バケット名"
  value       = module.audit_log.bucket_id
}

output "audit_athena_workgroup_name" {
  description = "監査ログの照会・監査用 mart の構築に使用する Athena ワークグループ名"
  value       = module.audit_log.athena_workgroup_name
}
