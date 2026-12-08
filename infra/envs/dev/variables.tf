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
  description = "有料の Bedrock Interface Endpoint を有効化するフラグ（dev 環境では必ず既定値 false）"
  type        = bool
  default     = false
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
