output "validator_function_name" {
  description = "取引 CSV 検証 Lambda の関数名"
  value       = aws_lambda_function.validator.function_name
}

output "validator_function_arn" {
  description = "取引 CSV 検証 Lambda の ARN"
  value       = aws_lambda_function.validator.arn
}

output "chat_function_name" {
  description = "会話 API Lambda の関数名"
  value       = aws_lambda_function.chat.function_name
}

output "chat_function_arn" {
  description = "会話 API Lambda の ARN"
  value       = aws_lambda_function.chat.arn
}

output "chat_function_invoke_arn" {
  description = "会話 API Lambda の呼び出し ARN（API Gateway 統合設定用）"
  value       = aws_lambda_function.chat.invoke_arn
}

output "validator_role_arn" {
  description = "検証 Lambda 実行ロールの ARN"
  value       = aws_iam_role.validator.arn
}

output "chat_role_arn" {
  description = "会話 API Lambda 実行ロールの ARN"
  value       = aws_iam_role.chat.arn
}

output "lambda_security_group_id" {
  description = "VPC 内 Lambda 用セキュリティグループの ID"
  value       = aws_security_group.lambda.id
}
