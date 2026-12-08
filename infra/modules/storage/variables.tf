variable "project_name" {
  description = "バケット命名および共通タグに使用するプロジェクト名"
  type        = string
}

variable "environment" {
  description = "デプロイ先環境名（例: dev, stg, prod）"
  type        = string
}

variable "force_destroy" {
  description = "バケット削除時にオブジェクトが残存していても強制削除を許可するフラグ（本番環境では false を推奨）"
  type        = bool
  default     = false
}

variable "enable_versioning" {
  description = "S3 バージョニングを有効化するフラグ（dev 環境のニアゼロコスト運用のため既定値は false）"
  type        = bool
  default     = false
}

variable "lifecycle_expiration_days" {
  description = "コスト制御のためオブジェクトを自動削除する保持日数"
  type        = number
  default     = 30

  validation {
    condition     = var.lifecycle_expiration_days >= 1
    error_message = "lifecycle_expiration_days は 1 以上の整数を指定してください。"
  }
}

variable "tags" {
  description = "全ストレージリソースへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}
