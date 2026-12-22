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

variable "raw_bucket_id" {
  description = "取込元 CSV が格納される raw S3 バケット名（件数突合用の Glue テーブルの参照先、storage モジュールの出力を指定）"
  type        = string
}

variable "quarantine_bucket_id" {
  description = "隔離 CSV が格納される quarantine S3 バケット名（storage モジュールの出力を指定）"
  type        = string
}

variable "quarantine_prefix" {
  description = "quarantine バケット内の隔離 CSV 格納プレフィックス（検証 Lambda の出力キー quarantine/dt=YYYY-MM-DD/ に対応）"
  type        = string
  default     = "quarantine"
}

variable "dbt_layer_names" {
  description = "dbt-athena が出力先として使用する層名の一覧（層ごとに Glue データベース <project>_<env>_<層名> を作成）"
  type        = list(string)
  default     = ["staging", "marts", "audit_marts"]

  validation {
    condition     = length(var.dbt_layer_names) > 0 && alltrue([for name in var.dbt_layer_names : can(regex("^[a-z][a-z0-9_]*$", name))])
    error_message = "dbt_layer_names には英小文字・数字・アンダースコアのみからなる層名を 1 件以上指定してください。"
  }
}

variable "dbt_data_expiration_days" {
  description = "dbt-athena が作成するテーブルデータ（クエリ結果バケットの dbt/ プレフィックス）を自動削除するまでの保持日数（dbt build の再実行で再生成可能）"
  type        = number
  default     = 30

  validation {
    condition     = var.dbt_data_expiration_days >= 1 && var.dbt_data_expiration_days <= 90
    error_message = "dbt_data_expiration_days は 1〜90 の範囲で指定してください。"
  }
}

variable "transactions_prefix" {
  description = "processed バケット内の取引 Parquet 格納プレフィックス（Phase 2 Lambda の出力キー transactions/dt=YYYY-MM-DD/ に対応）"
  type        = string
  default     = "transactions"
}

variable "partition_projection_lookback_days" {
  description = "dt パーティション射影の対象日数（UTC 基準の当日から遡る日数、終了日は翌日）。日数分の S3 LIST が照会のたびに発生するため、データの保持範囲に合わせて最小限とする"
  type        = number
  default     = 90

  validation {
    condition     = var.partition_projection_lookback_days >= 1 && var.partition_projection_lookback_days <= 366 && floor(var.partition_projection_lookback_days) == var.partition_projection_lookback_days
    error_message = "partition_projection_lookback_days は 1〜366 の整数を指定してください（日数分の S3 LIST が照会のたびに発生するため上限を設けています）。"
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
