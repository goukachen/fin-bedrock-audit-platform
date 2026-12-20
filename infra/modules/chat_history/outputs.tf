output "table_name" {
  description = "マルチユーザー会話履歴 DynamoDB テーブル名（Lambda 環境変数での参照用）"
  value       = aws_dynamodb_table.chat_history.name
}

output "table_arn" {
  description = "マルチユーザー会話履歴 DynamoDB テーブル ARN（最小権限 IAM ポリシーでの参照用）"
  value       = aws_dynamodb_table.chat_history.arn
}

output "ttl_attribute_name" {
  description = "TTL 判定に使用する属性名"
  value       = aws_dynamodb_table.chat_history.ttl[0].attribute_name
}

output "message_retention_days" {
  description = "アプリケーション層が TTL を算出する際の保持日数（30 日）"
  value       = var.message_retention_days
}
