output "bucket_id" {
  description = "監査ログ S3 バケット名（会話 API の環境変数 AUDIT_LOG_BUCKET で使用）"
  value       = aws_s3_bucket.audit.id
}

output "bucket_arn" {
  description = "監査ログ S3 バケット ARN（最小権限 IAM ポリシーでの参照用）"
  value       = aws_s3_bucket.audit.arn
}

output "chat_events_prefix" {
  description = "会話 API の監査イベントを格納するプレフィックス"
  value       = local.chat_events_prefix
}

output "trail_arn" {
  description = "CloudTrail 証跡の ARN（無効時は null）"
  value       = one(aws_cloudtrail.audit[*].arn)
}

output "athena_workgroup_name" {
  description = "監査ログの照会・監査用 mart の構築に使用する Athena ワークグループ名"
  value       = aws_athena_workgroup.audit.name
}

output "glue_table_names" {
  description = "監査ログを参照する Glue テーブル名の一覧"
  value       = concat([aws_glue_catalog_table.chat_events.name], [for t in aws_glue_catalog_table.cloudtrail : t.name])
}
