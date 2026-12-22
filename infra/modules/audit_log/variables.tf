variable "project_name" {
  description = "監査ログ用リソースの命名および共通タグに使用するプロジェクト名"
  type        = string
}

variable "environment" {
  description = "デプロイ先環境名（例: dev, stg, prod）"
  type        = string
}

variable "retention_days" {
  description = "監査ログ（監査イベント・CloudTrail ログ）を自動削除するまでの保持日数（本番環境では社内規程に基づき年単位で設定する）"
  type        = number
  default     = 30

  validation {
    condition     = var.retention_days >= 1
    error_message = "retention_days は 1 以上の整数を指定してください。"
  }
}

variable "enable_versioning" {
  description = "監査ログバケットの S3 バージョニングを有効化するフラグ（dev 環境のニアゼロコスト運用のため既定値は false）"
  type        = bool
  default     = false
}

variable "force_destroy" {
  description = "バケット削除時に監査ログが残存していても強制削除を許可するフラグ（本番環境では false を推奨）"
  type        = bool
  default     = false
}

variable "enable_cloudtrail" {
  description = "機密データへの直接アクセスを記録する CloudTrail 証跡を作成するフラグ"
  type        = bool
  default     = true
}

variable "existing_management_trail_bucket" {
  description = "管理イベントを記録する既存の CloudTrail 証跡の配信先バケット名（指定時は管理イベントの重複課金を避けるため本証跡をデータイベントのみに限定する。空文字の場合は本証跡で管理イベントも記録する）"
  type        = string
  default     = ""
}

variable "sensitive_bucket_arns" {
  description = "オブジェクト単位のアクセスを CloudTrail で記録する S3 バケット ARN 一覧（マスキング前の備考欄を含む raw・quarantine）"
  type        = list(string)

  validation {
    condition     = length(var.sensitive_bucket_arns) > 0 && alltrue([for arn in var.sensitive_bucket_arns : !strcontains(arn, "*")])
    error_message = "sensitive_bucket_arns にはワイルドカードを含まないバケット ARN を 1 件以上指定してください。"
  }
}

variable "chat_table_arn" {
  description = "項目単位のアクセスを CloudTrail で記録する会話履歴 DynamoDB テーブル ARN"
  type        = string
}

variable "glue_database_name" {
  description = "監査イベント・CloudTrail ログの Glue テーブルを作成するデータベース名"
  type        = string
}

variable "bytes_scanned_cutoff_per_query" {
  description = "監査用 Athena ワークグループの 1 クエリあたりスキャン量上限（バイト）"
  type        = number
  default     = 104857600

  validation {
    condition     = var.bytes_scanned_cutoff_per_query >= 10000000 && var.bytes_scanned_cutoff_per_query <= 1073741824
    error_message = "bytes_scanned_cutoff_per_query は 10000000（10 MB）以上 1073741824（1 GiB）以下で指定してください。"
  }
}

variable "partition_projection_start_date" {
  description = "日付パーティション射影の開始日（yyyy-MM-dd 形式、終了日は UTC 基準の翌日）"
  type        = string
  default     = "2026-12-01"

  validation {
    condition     = can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", var.partition_projection_start_date))
    error_message = "partition_projection_start_date は yyyy-MM-dd 形式で指定してください。"
  }
}

variable "tags" {
  description = "全監査ログリソースへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}
