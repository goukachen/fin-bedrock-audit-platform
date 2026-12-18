variable "project_name" {
  description = "Cognito リソースの命名および共通タグに使用するプロジェクト名"
  type        = string
}

variable "environment" {
  description = "デプロイ先環境名（例: dev, stg, prod）"
  type        = string
}

variable "password_minimum_length" {
  description = "パスワードの最小文字数（金融機関向けセキュリティ基準として 12 文字以上を強制）"
  type        = number
  default     = 12

  validation {
    condition     = var.password_minimum_length >= 12
    error_message = "password_minimum_length は 12 以上を指定してください。"
  }
}

variable "enable_password_auth_flow" {
  description = "AWS CLI によるトークン取得検証用に USER_PASSWORD_AUTH フローを許可するフラグ（本番環境では false とし SRP 認証のみに限定）"
  type        = bool
  default     = false
}

variable "access_token_validity_minutes" {
  description = "アクセストークン・ID トークンの有効期間（分）"
  type        = number
  default     = 60

  validation {
    condition     = var.access_token_validity_minutes >= 5 && var.access_token_validity_minutes <= 60
    error_message = "access_token_validity_minutes はセッション乗っ取りリスク低減のため 5〜60 分で指定してください。"
  }
}

variable "refresh_token_validity_days" {
  description = "リフレッシュトークンの有効期間（日）"
  type        = number
  default     = 1
}

variable "enable_deletion_protection" {
  description = "ユーザープールの削除保護を有効化するフラグ（dev 環境では terraform destroy を妨げないよう既定値 false）"
  type        = bool
  default     = false
}

variable "tags" {
  description = "全認証リソースへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}
