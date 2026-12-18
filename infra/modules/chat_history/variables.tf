variable "project_name" {
  description = "DynamoDB テーブルの命名および共通タグに使用するプロジェクト名"
  type        = string
}

variable "environment" {
  description = "デプロイ先環境名（例: dev, stg, prod）"
  type        = string
}

variable "ttl_attribute_name" {
  description = "TTL 判定に使用する属性名（アプリケーション層が書き込み時に 30 日後の Unix エポック秒を設定）"
  type        = string
  default     = "ttl"
}

variable "message_retention_days" {
  description = "会話履歴メッセージの保持日数（アプリケーション層の TTL 算出値、規約により 30 日固定）"
  type        = number
  default     = 30

  validation {
    condition     = var.message_retention_days == 30
    error_message = "セキュリティ規約に基づき、message_retention_days は 30 を指定してください。"
  }
}

variable "enable_pitr" {
  description = "ポイントインタイムリカバリ（PITR）を有効化するフラグ（dev 環境ではコスト抑制のため既定値 false）"
  type        = bool
  default     = false
}

variable "enable_deletion_protection" {
  description = "テーブルの削除保護を有効化するフラグ（dev 環境では terraform destroy を妨げないよう既定値 false）"
  type        = bool
  default     = false
}

variable "tags" {
  description = "会話履歴テーブルへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}
