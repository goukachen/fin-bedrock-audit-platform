output "user_pool_id" {
  description = "Cognito ユーザープール ID（テスト利用者作成用）"
  value       = aws_cognito_user_pool.this.id
}

output "user_pool_arn" {
  description = "Cognito ユーザープール ARN"
  value       = aws_cognito_user_pool.this.arn
}

output "user_pool_client_id" {
  description = "会話 API 用アプリクライアント ID（JWT オーソライザーの audience 指定用）"
  value       = aws_cognito_user_pool_client.api.id
}

output "issuer_url" {
  description = "JWT 発行者（issuer）URL（API Gateway JWT オーソライザーの検証対象）"
  value       = "https://cognito-idp.${data.aws_region.current.region}.amazonaws.com/${aws_cognito_user_pool.this.id}"
}
