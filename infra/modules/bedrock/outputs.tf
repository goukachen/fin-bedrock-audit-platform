output "guardrail_id" {
  description = "監査用 Bedrock Guardrail の ID（Lambda 環境変数での参照用）"
  value       = aws_bedrock_guardrail.audit.guardrail_id
}

output "guardrail_arn" {
  description = "監査用 Bedrock Guardrail の ARN（最小権限 IAM ポリシーでの参照用）"
  value       = aws_bedrock_guardrail.audit.guardrail_arn
}

output "guardrail_version" {
  description = "推論呼び出し時に指定する Guardrail の固定バージョン番号"
  value       = aws_bedrock_guardrail_version.audit.version
}

output "default_model_id" {
  description = "監査推論に使用する既定の低単価 Bedrock 基盤モデル ID"
  value       = var.default_model_id
}

output "default_model_arn" {
  description = "既定基盤モデルの ARN（bedrock:InvokeModel 権限の対象リソース限定用）"
  value       = local.default_model_arn
}
