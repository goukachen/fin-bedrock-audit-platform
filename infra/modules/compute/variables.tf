variable "project_name" {
  description = "Lambda 関数・IAM ロールの命名および共通タグに使用するプロジェクト名"
  type        = string
}

variable "environment" {
  description = "デプロイ先環境名（例: dev, stg, prod）"
  type        = string
}

# ---------------------------------------------------------------------------
# デプロイパッケージ・ランタイム設定
# ---------------------------------------------------------------------------

variable "source_dir" {
  description = "Lambda デプロイパッケージとして ZIP 化する Python ソースディレクトリ（リポジトリの src/、tests/ は除外）"
  type        = string
}

variable "runtime" {
  description = "Lambda の Python ランタイム"
  type        = string
  default     = "python3.12"
}

variable "architecture" {
  description = "Lambda の CPU アーキテクチャ（x86_64 より単価の低い arm64 を既定値とする）"
  type        = string
  default     = "arm64"

  validation {
    condition     = contains(["arm64", "x86_64"], var.architecture)
    error_message = "architecture は arm64 または x86_64 を指定してください。"
  }
}

variable "validator_layer_arns" {
  description = "検証 Lambda に付与する Lambda レイヤー ARN 一覧（pyarrow を含む AWS SDK for pandas マネージドレイヤー等を architecture に合わせて指定）"
  type        = list(string)
  default     = []
}

variable "validator_memory_size" {
  description = "検証 Lambda のメモリサイズ（MB）"
  type        = number
  default     = 512
}

variable "validator_timeout" {
  description = "検証 Lambda のタイムアウト（秒）"
  type        = number
  default     = 60
}

variable "chat_memory_size" {
  description = "会話 API Lambda のメモリサイズ（MB）"
  type        = number
  default     = 256
}

variable "chat_timeout" {
  description = "会話 API Lambda のタイムアウト（秒、API Gateway HTTP API の統合タイムアウト上限 30 秒未満とする）"
  type        = number
  default     = 29

  validation {
    condition     = var.chat_timeout >= 1 && var.chat_timeout <= 29
    error_message = "chat_timeout は API Gateway の統合タイムアウトに収まるよう 1〜29 秒で指定してください。"
  }
}

# ---------------------------------------------------------------------------
# ネットワーク（VPC 内配置）
# ---------------------------------------------------------------------------

variable "vpc_id" {
  description = "Lambda を配置する VPC の ID"
  type        = string
}

variable "vpc_cidr_block" {
  description = "VPC の CIDR ブロック（Interface Endpoint 宛て HTTPS 通信の送信先限定用）"
  type        = string
}

variable "subnet_ids" {
  description = "Lambda を配置するプライベートサブネット ID 一覧"
  type        = list(string)
}

variable "gateway_prefix_list_ids" {
  description = "S3・DynamoDB Gateway Endpoint のプレフィックスリスト ID 一覧（Lambda セキュリティグループの送信先限定用）"
  type        = list(string)
}

# ---------------------------------------------------------------------------
# 連携リソース（最小権限 IAM の対象 ARN）
# ---------------------------------------------------------------------------

variable "raw_bucket_id" {
  description = "取込元（raw）S3 バケット名（S3 イベント通知の設定対象）"
  type        = string
}

variable "raw_bucket_arn" {
  description = "取込元（raw）S3 バケット ARN"
  type        = string
}

variable "processed_bucket_id" {
  description = "検証済 Parquet（processed）S3 バケット名"
  type        = string
}

variable "processed_bucket_arn" {
  description = "検証済 Parquet（processed）S3 バケット ARN"
  type        = string
}

variable "quarantine_bucket_id" {
  description = "異常隔離（quarantine）S3 バケット名"
  type        = string
}

variable "quarantine_bucket_arn" {
  description = "異常隔離（quarantine）S3 バケット ARN"
  type        = string
}

variable "validator_trigger_prefix" {
  description = "検証 Lambda を起動する raw バケットのオブジェクトキー接頭辞（取引 CSV のみを対象とし監査メモ CSV は除外）"
  type        = string
  default     = "daily_transactions_"
}

variable "chat_table_name" {
  description = "マルチユーザー会話履歴 DynamoDB テーブル名"
  type        = string
}

variable "chat_table_arn" {
  description = "マルチユーザー会話履歴 DynamoDB テーブル ARN"
  type        = string
}

variable "chat_ttl_attribute_name" {
  description = "会話履歴テーブルの TTL 属性名"
  type        = string
}

variable "chat_message_retention_days" {
  description = "会話履歴メッセージの保持日数（TTL 算出用）"
  type        = number
}

variable "bedrock_model_id" {
  description = "会話 API が呼び出す Bedrock 推論プロファイル ID（Converse API の modelId）"
  type        = string
}

variable "bedrock_inference_profile_arn" {
  description = "会話 API が呼び出す Bedrock 推論プロファイル ARN（bedrock:InvokeModel の対象限定）"
  type        = string
}

variable "bedrock_foundation_model_arns" {
  description = "推論プロファイルのルーティング先基盤モデル ARN 一覧（プロファイル経由の呼び出しに限定して許可）"
  type        = list(string)

  validation {
    condition     = length(var.bedrock_foundation_model_arns) > 0
    error_message = "bedrock_foundation_model_arns には 1 件以上を指定してください。"
  }
}

variable "guardrail_id" {
  description = "利用者入力の評価に適用する入力評価用 Bedrock Guardrail の ID"
  type        = string
}

variable "guardrail_arn" {
  description = "推論時に適用する Bedrock Guardrail の ARN（bedrock:ApplyGuardrail の対象限定）"
  type        = string
}

variable "guardrail_profile_arns" {
  description = "Standard 階層 Guardrail のクロスリージョン評価で利用される Guardrail プロファイル ARN 一覧（bedrock:ApplyGuardrail の対象限定）"
  type        = list(string)

  validation {
    condition     = length(var.guardrail_profile_arns) > 0
    error_message = "Standard 階層の Guardrail 評価には Guardrail プロファイル ARN が必要なため、guardrail_profile_arns には 1 件以上を指定してください。"
  }
}

variable "guardrail_version" {
  description = "推論時に適用する Bedrock Guardrail の固定バージョン"
  type        = string
}

variable "output_guardrail_id" {
  description = "モデル応答の評価に適用する出力評価用 Bedrock Guardrail の ID（拒否トピックを持たない構成）"
  type        = string
}

variable "output_guardrail_arn" {
  description = "出力評価用 Bedrock Guardrail の ARN（bedrock:ApplyGuardrail の対象限定）"
  type        = string
}

variable "output_guardrail_version" {
  description = "出力評価用 Bedrock Guardrail の固定バージョン"
  type        = string
}

variable "alerts_topic_arn" {
  description = "コンプライアンス違反検知時の日本語アラート送信先 SNS トピック ARN"
  type        = string
}

variable "athena_workgroup_name" {
  description = "会話 API の照会ツールがクエリを実行する Athena ワークグループ名（スキャン量上限付き）"
  type        = string
}

variable "athena_workgroup_arn" {
  description = "会話 API の照会ツールが使用する Athena ワークグループ ARN（athena:* 操作の対象限定）"
  type        = string
}

variable "athena_database_name" {
  description = "会話 API の照会ツールが参照する dbt marts 層の Glue データベース名"
  type        = string
}

variable "athena_table_names" {
  description = "会話 API の照会ツールが参照する marts 層のテーブル名一覧（glue:Get* の対象限定）"
  type        = list(string)
  default = [
    "mart_daily_compliance_summary",
    "mart_transaction_risk_flags",
    "mart_quarantine_reason_summary",
    "mart_account_risk_scores",
    "mart_daily_risk_forecast",
  ]

  validation {
    condition     = length(var.athena_table_names) > 0 && alltrue([for t in var.athena_table_names : can(regex("^[a-z][a-z0-9_]*$", t))])
    error_message = "athena_table_names には英小文字・数字・アンダースコアのみからなるテーブル名を 1 件以上指定してください（ワイルドカード不可）。"
  }
}

variable "athena_results_bucket_arn" {
  description = "Athena クエリ結果・dbt テーブルデータを格納する S3 バケット ARN"
  type        = string
}

variable "athena_dbt_data_prefix" {
  description = "Athena 結果バケット内の dbt テーブルデータのプレフィックス（読み取りのみ許可）"
  type        = string
  default     = "dbt/"
}

variable "audit_log_bucket_id" {
  description = "会話 API が監査イベントを記録する S3 バケット名（audit_log モジュールの出力を指定）"
  type        = string
}

variable "audit_log_bucket_arn" {
  description = "会話 API が監査イベントを記録する S3 バケット ARN（s3:PutObject の対象限定）"
  type        = string
}

variable "audit_chat_events_prefix" {
  description = "監査ログバケット内の監査イベントのプレフィックス（書き込みのみ許可）"
  type        = string
}

variable "athena_query_results_prefix" {
  description = "Athena 結果バケット内のクエリ結果のプレフィックス（ワークグループの出力先と一致させる）"
  type        = string
  default     = "query-results/"
}

variable "validator_log_group_name" {
  description = "検証 Lambda の出力先 CloudWatch Log Group 名（monitoring モジュールで保持期間 3 日として作成済み）"
  type        = string
}

variable "validator_log_group_arn" {
  description = "検証 Lambda の出力先 CloudWatch Log Group ARN"
  type        = string
}

variable "chat_log_group_name" {
  description = "会話 API Lambda の出力先 CloudWatch Log Group 名（monitoring モジュールで保持期間 3 日として作成済み）"
  type        = string
}

variable "chat_log_group_arn" {
  description = "会話 API Lambda の出力先 CloudWatch Log Group ARN"
  type        = string
}

variable "tags" {
  description = "全コンピュートリソースへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}
