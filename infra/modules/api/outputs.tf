output "api_id" {
  description = "会話 HTTP API の ID"
  value       = aws_apigatewayv2_api.chat.id
}

output "api_endpoint" {
  description = "会話 HTTP API の呼び出し URL（$default ステージ）"
  value       = aws_apigatewayv2_stage.default.invoke_url
}

output "api_execution_arn" {
  description = "会話 HTTP API の実行 ARN"
  value       = aws_apigatewayv2_api.chat.execution_arn
}

output "route_keys" {
  description = "JWT 認証必須で公開されているルート一覧"
  value       = sort([for r in aws_apigatewayv2_route.chat : r.route_key])
}
