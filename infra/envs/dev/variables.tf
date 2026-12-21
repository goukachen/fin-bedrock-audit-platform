variable "project_name" {
  description = "dev 環境リソースに付与するプロジェクト名"
  type        = string
  default     = "fin-bedrock-audit"
}

variable "environment" {
  description = "環境識別子（本ルートモジュールは dev 専用）"
  type        = string
  default     = "dev"
}

variable "aws_region" {
  description = "デプロイ対象の AWS リージョン（既定値は東京リージョン）"
  type        = string
  default     = "ap-northeast-1"
}

variable "vpc_cidr" {
  description = "dev 環境 VPC に割り当てる IPv4 CIDR ブロック"
  type        = string
  default     = "10.0.0.0/16"
}

variable "availability_zones" {
  description = "プライベートサブネットを配置するアベイラビリティゾーン一覧"
  type        = list(string)
  default     = ["ap-northeast-1a", "ap-northeast-1c"]
}

variable "private_subnet_cidrs" {
  description = "プライベートサブネットの IPv4 CIDR ブロック一覧"
  type        = list(string)
  default     = ["10.0.1.0/24", "10.0.2.0/24"]
}

variable "enable_private_endpoints" {
  description = "有料の Interface Endpoint（Bedrock Runtime・SNS・Athena の 3 サービス、1 AZ 配置）を有効化するフラグ（既定値 false、Bedrock 連携のデモ実施時のみ一時的に true とし終了後に false へ戻す）"
  type        = bool
  default     = false
}

variable "bedrock_model_id" {
  description = "会話 API が使用する低単価 Bedrock 推論プロファイル ID（当該アカウントでは Claude Haiku 5.5 が利用不可のため、国内推論の jp.anthropic.claude-haiku-4-5-20251001-v1:0 を既定とする）"
  type        = string
  default     = "jp.anthropic.claude-haiku-4-5-20251001-v1:0"
}

variable "enable_password_auth_flow" {
  description = "AWS CLI での動作検証用に Cognito の USER_PASSWORD_AUTH フローを許可するフラグ（dev 環境のみ true）"
  type        = bool
  default     = true
}

variable "validator_layer_arns" {
  description = "検証 Lambda に付与するレイヤー ARN 一覧（pyarrow を含む arm64 版 AWS SDK for pandas マネージドレイヤー ARN を terraform.tfvars で指定）"
  type        = list(string)
  default     = []
}

variable "monthly_budget_limit_usd" {
  description = "dev 環境の月額予算アラート上限（USD）"
  type        = string
  default     = "1.00"
}

variable "alert_email_addresses" {
  description = "予算超過・異常通知を受け取るメールアドレス一覧（未指定時は SNS トピックのみ）"
  type        = list(string)
  default     = []
}

variable "force_destroy_buckets" {
  description = "dev 環境で terraform destroy 時に S3 バケット内オブジェクトを自動削除するフラグ"
  type        = bool
  default     = true
}

variable "audit_log_retention_days" {
  description = "監査ログ（監査イベント・CloudTrail ログ）の保持日数"
  type        = number
  default     = 30
}

variable "enable_cloudtrail" {
  description = "raw・quarantine・会話履歴・監査イベントへの直接アクセスを記録する CloudTrail 証跡を作成するフラグ"
  type        = bool
  default     = true
}

variable "existing_management_trail_bucket" {
  description = "管理イベントを記録する既存の CloudTrail 証跡の配信先バケット名（アカウントに既存の証跡がある場合は、管理イベントの重複課金を避けるため terraform.tfvars で必ず指定する）"
  type        = string
  default     = ""
}
