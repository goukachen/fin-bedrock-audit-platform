locals {
  name_prefix = "${var.project_name}-${var.environment}"
  api_name    = "${local.name_prefix}-chat-api"

  # 全ルートに Cognito JWT 認証を必須とする会話 API の公開ルート一覧
  routes = toset([
    "POST /chat",
    "GET /sessions/{session_id}/messages",
  ])

  common_tags = merge(
    {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Module      = "api"
    },
    var.tags
  )
}

# マルチユーザー会話 API（REST API より低単価かつ JWT 検証をネイティブ提供する HTTP API を採用）
resource "aws_apigatewayv2_api" "chat" {
  name          = local.api_name
  description   = "金融監査担当者向けマルチユーザー会話 API（Cognito JWT 認証必須）"
  protocol_type = "HTTP"

  dynamic "cors_configuration" {
    for_each = length(var.cors_allow_origins) > 0 ? [1] : []

    content {
      allow_origins = var.cors_allow_origins
      allow_methods = ["GET", "POST"]
      allow_headers = ["authorization", "content-type"]
      max_age       = 300
    }
  }

  tags = merge(local.common_tags, {
    Name = local.api_name
  })
}

# Cognito 発行 JWT の署名・発行者・audience（client_id）を API Gateway 側で検証
# Lambda は検証済みクレーム（sub）のみを利用者識別子として扱い、リクエストボディの user_id は一切採用しない
resource "aws_apigatewayv2_authorizer" "cognito" {
  api_id           = aws_apigatewayv2_api.chat.id
  name             = "${local.name_prefix}-cognito-jwt"
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]

  jwt_configuration {
    issuer   = var.jwt_issuer_url
    audience = var.jwt_audiences
  }
}

resource "aws_apigatewayv2_integration" "chat_lambda" {
  api_id                 = aws_apigatewayv2_api.chat.id
  description            = "会話 API Lambda へのプロキシ統合"
  integration_type       = "AWS_PROXY"
  integration_method     = "POST"
  integration_uri        = var.chat_function_invoke_arn
  payload_format_version = "2.0"
  timeout_milliseconds   = 30000
}

resource "aws_apigatewayv2_route" "chat" {
  for_each = local.routes

  api_id             = aws_apigatewayv2_api.chat.id
  route_key          = each.value
  target             = "integrations/${aws_apigatewayv2_integration.chat_lambda.id}"
  authorization_type = "JWT"
  authorizer_id      = aws_apigatewayv2_authorizer.cognito.id
}

# 自動デプロイの既定ステージ（ルート単位スロットリングによる課金暴走防止・アクセスログ 3 日保持）
# 注記：default_route_settings の上限値は各ルートに個別適用されるため、API 全体の実効上限は「設定値 × ルート数」となる
resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.chat.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_burst_limit = var.throttling_burst_limit
    throttling_rate_limit  = var.throttling_rate_limit
  }

  # 監査証跡として利用者識別子（sub）を記録し、リクエストボディ・トークン本体は記録しない
  access_log_settings {
    destination_arn = var.access_log_group_arn
    format = jsonencode({
      requestId      = "$context.requestId"
      requestTime    = "$context.requestTime"
      routeKey       = "$context.routeKey"
      status         = "$context.status"
      sub            = "$context.authorizer.claims.sub"
      sourceIp       = "$context.identity.sourceIp"
      latencyMs      = "$context.responseLatency"
      integrationErr = "$context.integrationErrorMessage"
      authorizerErr  = "$context.authorizer.error"
    })
  }

  tags = local.common_tags
}

# 本 API の $default ステージに定義された各ルートからのみ Lambda 呼び出しを許可
# （source_arn 形式：<execution_arn>/<stage>/<method>/<path>、パスパラメータ部分のみワイルドカード化）
resource "aws_lambda_permission" "allow_api_gateway" {
  for_each = {
    post_chat            = "POST/chat"
    get_session_messages = "GET/sessions/*/messages"
  }

  statement_id  = "AllowExecutionFromChatApi-${each.key}"
  action        = "lambda:InvokeFunction"
  function_name = var.chat_function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.chat.execution_arn}/${aws_apigatewayv2_stage.default.name}/${each.value}"
}
