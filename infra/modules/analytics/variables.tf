variable "project_name" {
  description = "Glue・Athena リソースの命名および共通タグに使用するプロジェクト名"
  type        = string
}

variable "environment" {
  description = "デプロイ先環境名（例: dev, stg, prod）"
  type        = string
}

variable "processed_bucket_id" {
  description = "検証済 Parquet が格納される processed S3 バケット名（storage モジュールの出力を指定）"
  type        = string
}

variable "transactions_prefix" {
  description = "processed バケット内の取引 Parquet 格納プレフィックス（Phase 2 Lambda の出力キー transactions/dt=YYYY-MM-DD/ に対応）"
  type        = string
  default     = "transactions"
}

variable "partition_projection_start_date" {
  description = "dt パーティション射影の開始日（yyyy-MM-dd 形式、終了日は常に当日）"
  type        = string
  default     = "2024-01-01"

  validation {
    condition     = can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", var.partition_projection_start_date))
    error_message = "partition_projection_start_date は yyyy-MM-dd 形式で指定してください。"
  }
}

variable "bytes_scanned_cutoff_per_query" {
  description = "Athena の 1 クエリあたりスキャン量上限（バイト、既定値 100 MiB・AWS 仕様上の下限は 10 MB）"
  type        = number
  default     = 104857600

  validation {
    condition     = var.bytes_scanned_cutoff_per_query >= 10000000 && var.bytes_scanned_cutoff_per_query <= 1073741824
    error_message = "bytes_scanned_cutoff_per_query は 10000000（10 MB）以上 1073741824（1 GiB）以下で指定してください。"
  }
}

variable "query_results_expiration_days" {
  description = "Athena クエリ結果を自動削除するまでの保持日数"
  type        = number
  default     = 7

  validation {
    condition     = var.query_results_expiration_days >= 1 && var.query_results_expiration_days <= 30
    error_message = "query_results_expiration_days は 1〜30 の範囲で指定してください。"
  }
}

variable "force_destroy" {
  description = "terraform destroy 時にクエリ結果バケット内オブジェクトおよび Workgroup 内の保存済みクエリを強制削除するフラグ"
  type        = bool
  default     = false
}

variable "tags" {
  description = "全分析リソースへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}
