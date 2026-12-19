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
  description = "監査推論に使用する既定の低単価 Bedrock 推論プロファイル ID（Converse API の modelId に指定）"
  value       = var.default_model_id
}

output "inference_profile_arn" {
  description = "既定推論プロファイルの ARN（bedrock:InvokeModel 権限の対象リソース限定用）"
  value       = local.inference_profile_arn
}

output "foundation_model_arns" {
  description = "推論プロファイルのルーティング先基盤モデル ARN 一覧（プロファイル経由に限定した bedrock:InvokeModel 権限の対象）"
  value       = local.foundation_model_arns
}

output "guardrail_profile_arns" {
  description = "Guardrail プロファイルの全ルーティング先 ARN 一覧（bedrock:ApplyGuardrail 権限の対象リソース限定用）"
  value       = local.guardrail_profile_arns
}
