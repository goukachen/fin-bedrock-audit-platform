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
