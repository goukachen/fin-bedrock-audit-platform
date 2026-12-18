# JWT 発行者（issuer）URL 組み立て用にリージョンを動的取得
data "aws_region" "current" {}

locals {
  name_prefix = "${var.project_name}-${var.environment}"

  common_tags = merge(
    {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Module      = "auth"
    },
    var.tags
  )
}

# 監査担当者認証用 Cognito ユーザープール
# - 自己サインアップを禁止し、管理者が作成した利用者のみ認証可能（金融機関の閉域業務システムを想定）
# - 月間アクティブユーザー無料枠内で運用し、アイドル時の固定費は発生しない
resource "aws_cognito_user_pool" "this" {
  name                = "${local.name_prefix}-users"
  deletion_protection = var.enable_deletion_protection ? "ACTIVE" : "INACTIVE"

  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]

  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  password_policy {
    minimum_length                   = var.password_minimum_length
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = true
    temporary_password_validity_days = 1
  }

  # 利用者列挙攻撃・パスワード総当たり対策としてアカウント復旧はメール検証のみに限定
  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }

  # 既定のメール送信機能を利用（Amazon SES の追加設定・課金なし）
  email_configuration {
    email_sending_account = "COGNITO_DEFAULT"
  }

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-users"
  })
}

# 会話 API 用アプリクライアント
# - クライアントシークレットを発行しないパブリッククライアント（SPA・CLI 想定）
# - 利用者存在エラーを隠蔽し、ユーザー名列挙を防止
resource "aws_cognito_user_pool_client" "api" {
  name         = "${local.name_prefix}-api-client"
  user_pool_id = aws_cognito_user_pool.this.id

  generate_secret               = false
  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true

  explicit_auth_flows = concat(
    ["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"],
    var.enable_password_auth_flow ? ["ALLOW_USER_PASSWORD_AUTH"] : []
  )

  access_token_validity  = var.access_token_validity_minutes
  id_token_validity      = var.access_token_validity_minutes
  refresh_token_validity = var.refresh_token_validity_days

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}
