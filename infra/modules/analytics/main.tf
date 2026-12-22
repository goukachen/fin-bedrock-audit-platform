# クエリ結果バケット名の一意性確保のため、実行中アカウント ID を動的に取得（ハードコード禁止）
data "aws_caller_identity" "current" {}

locals {
  # Glue データベース名はハイフン不可のためアンダースコアへ変換
  database_name       = replace("${var.project_name}_${var.environment}_lakehouse", "-", "_")
  workgroup_name      = "${var.project_name}-${var.environment}-workgroup"
  results_bucket_name = "${var.project_name}-${var.environment}-athena-results-${data.aws_caller_identity.current.account_id}"
  transactions_s3_uri = "s3://${var.processed_bucket_id}/${var.transactions_prefix}/"
  quarantine_s3_uri   = "s3://${var.quarantine_bucket_id}/${var.quarantine_prefix}/"
  raw_s3_uri          = "s3://${var.raw_bucket_id}/"

  # 照会のたびに射影範囲の日数分の S3 LIST が発生するため、開始日を固定せず直近の日数に限定する
  # 射影上限の NOW は UTC 基準のため、JST 0〜9 時に取り込んだ当日分も参照できるよう翌日まで許容する
  partition_projection_range = "NOW-${var.partition_projection_lookback_days}DAYS,NOW+1DAYS"

  # dbt-athena の出力先（層ごとの Glue データベース名の接頭辞と、テーブルデータの S3 プレフィックス）
  dbt_database_prefix = replace("${var.project_name}_${var.environment}", "-", "_")
  dbt_data_prefix     = "dbt/"

  # 隔離 CSV・取込元 CSV の列（検証 Lambda の REQUIRED_COLUMNS と同順）。形式不正の原文を保持するため全列を文字列とする
  transaction_csv_columns = [
    { name = "tx_id", comment = "取引 ID" },
    { name = "tx_date", comment = "取引日時（原文の文字列）" },
    { name = "account_id", comment = "口座 ID（架空データ）" },
    { name = "amount", comment = "取引金額（原文の文字列）" },
    { name = "currency", comment = "通貨コード（原文の文字列）" },
    { name = "merchant_name", comment = "加盟店名" },
    { name = "memo", comment = "備考欄（PII を含む可能性あり）" },
  ]

  common_tags = merge(
    {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Module      = "analytics"
    },
    var.tags
  )
}

# ---------------------------------------------------------------------------
# AWS Glue Data Catalog（メタデータ管理のみで常時稼働リソースなし・カタログ無料枠内で運用）
# ---------------------------------------------------------------------------

resource "aws_glue_catalog_database" "lakehouse" {
  name        = local.database_name
  description = "金融取引監査レイクハウスのデータカタログ"
}

# 検証済み取引 Parquet テーブル（Phase 2 Lambda の Arrow スキーマおよび dt パーティションに準拠）
# パーティション射影を採用し、有料の Glue Crawler や MSCK REPAIR TABLE を不要とする
resource "aws_glue_catalog_table" "transactions" {
  name          = "transactions"
  database_name = aws_glue_catalog_database.lakehouse.name
  description   = "検証済み日次金融取引（Snappy 圧縮 Parquet・dt 日次パーティション）"
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    "classification"       = "parquet"
    "parquet.compression"  = "SNAPPY"
    "EXTERNAL"             = "TRUE"
    "projection.enabled"   = "true"
    "projection.dt.type"   = "date"
    "projection.dt.format" = "yyyy-MM-dd"
    # 日付として解釈できない dt=unknown パーティションは射影対象外となり、集計から自動除外される
    "projection.dt.range"         = local.partition_projection_range
    "projection.dt.interval"      = "1"
    "projection.dt.interval.unit" = "DAYS"
    "storage.location.template"   = "${local.transactions_s3_uri}dt=$${dt}/"
  }

  partition_keys {
    name    = "dt"
    type    = "string"
    comment = "取引ファイル日付パーティション（yyyy-MM-dd）"
  }

  storage_descriptor {
    location      = local.transactions_s3_uri
    input_format  = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat"

    ser_de_info {
      name                  = "parquet"
      serialization_library = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"

      parameters = {
        "serialization.format" = "1"
      }
    }

    columns {
      name    = "tx_id"
      type    = "string"
      comment = "取引 ID（冪等性チェックの一意キー）"
    }

    columns {
      name    = "tx_date"
      type    = "string"
      comment = "取引日時（タイムゾーン付き ISO 8601 形式の文字列、例: 2026-12-18T10:23:45+09:00）"
    }

    columns {
      name    = "account_id"
      type    = "string"
      comment = "口座 ID（架空データ）"
    }

    columns {
      name    = "amount"
      type    = "bigint"
      comment = "取引金額（円単位の整数）"
    }

    columns {
      name    = "currency"
      type    = "string"
      comment = "通貨コード（ISO 4217）"
    }

    columns {
      name    = "merchant_name"
      type    = "string"
      comment = "加盟店名"
    }

    columns {
      name    = "memo"
      type    = "string"
      comment = "備考欄（PII を含む可能性があり Bedrock Guardrails による監査対象）"
    }
  }
}

# 隔離 CSV テーブル（検証 Lambda が quarantine/dt=YYYY-MM-DD/ に出力する隔離理由付き CSV）
# 形式不正を含む原文を保持するため全列を文字列とし、型の扱いは dbt の staging モデルで決定する
resource "aws_glue_catalog_table" "quarantine" {
  name          = "quarantine_transactions"
  database_name = aws_glue_catalog_database.lakehouse.name
  description   = "検証で隔離された取引と隔離理由（ヘッダー付き CSV・dt 日次パーティション）"
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    "classification"         = "csv"
    "skip.header.line.count" = "1"
    "EXTERNAL"               = "TRUE"
    "projection.enabled"     = "true"
    "projection.dt.type"     = "date"
    "projection.dt.format"   = "yyyy-MM-dd"
    # 日付として解釈できない dt=unknown パーティションは射影対象外（取込元側との件数突合で不整合として検知される）
    "projection.dt.range"         = local.partition_projection_range
    "projection.dt.interval"      = "1"
    "projection.dt.interval.unit" = "DAYS"
    "storage.location.template"   = "${local.quarantine_s3_uri}dt=$${dt}/"
  }

  partition_keys {
    name    = "dt"
    type    = "string"
    comment = "取引ファイル日付パーティション（yyyy-MM-dd）"
  }

  storage_descriptor {
    location      = local.quarantine_s3_uri
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      name                  = "csv"
      serialization_library = "org.apache.hadoop.hive.serde2.OpenCSVSerde"

      parameters = {
        "separatorChar" = ","
        "quoteChar"     = "\""
      }
    }

    dynamic "columns" {
      for_each = local.transaction_csv_columns

      content {
        name    = columns.value.name
        type    = "string"
        comment = columns.value.comment
      }
    }

    columns {
      name    = "quarantine_reason"
      type    = "string"
      comment = "隔離理由（複数該当時は「 / 」区切り）"
    }
  }
}

# 取込元 CSV テーブル（件数突合用。raw バケット直下の取引 CSV を検証前の原文のまま参照する）
# raw バケットには監査メモ CSV も配置されるため、dbt の staging モデルで "$path" により取引 CSV のみに絞り込む
resource "aws_glue_catalog_table" "raw_transactions" {
  name          = "raw_transactions"
  database_name = aws_glue_catalog_database.lakehouse.name
  description   = "検証前の取込元取引 CSV（ヘッダー付き・全列文字列、件数突合用）"
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    "classification"         = "csv"
    "skip.header.line.count" = "1"
    "EXTERNAL"               = "TRUE"
  }

  storage_descriptor {
    location      = local.raw_s3_uri
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      name                  = "csv"
      serialization_library = "org.apache.hadoop.hive.serde2.OpenCSVSerde"

      parameters = {
        "separatorChar" = ","
        "quoteChar"     = "\""
      }
    }

    dynamic "columns" {
      for_each = local.transaction_csv_columns

      content {
        name    = columns.value.name
        type    = "string"
        comment = columns.value.comment
      }
    }
  }
}

# dbt-athena の出力先 Glue データベース（層ごと）。Terraform で作成し、terraform destroy 時に
# dbt が作成したテーブル定義もデータベースごと削除されるようにする（テーブルデータは下記バケットの dbt/ 配下）
resource "aws_glue_catalog_database" "dbt" {
  for_each = toset(var.dbt_layer_names)

  name        = "${local.dbt_database_prefix}_${each.key}"
  description = "dbt-athena の ${each.key} 層の出力先（金融取引監査の集計モデル）"
}

# ---------------------------------------------------------------------------
# Athena クエリ結果専用バケット（SSE-S3・パブリックアクセス完全遮断・短期自動削除）
# ---------------------------------------------------------------------------

# Trivy AWS-0090（バージョニング未有効）は意図的な例外：クエリ結果は再実行で再生成できる一時データであり、
# ライフサイクルポリシーで短期削除するため旧バージョンを保持する必要がない
#trivy:ignore:AWS-0090
resource "aws_s3_bucket" "athena_results" {
  bucket        = local.results_bucket_name
  force_destroy = var.force_destroy

  tags = merge(local.common_tags, {
    Name      = "${var.project_name}-${var.environment}-athena-results"
    DataLayer = "athena-results"
  })
}

resource "aws_s3_bucket_ownership_controls" "athena_results" {
  bucket = aws_s3_bucket.athena_results.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

# パブリックアクセスを 4 項目すべてブロック（クエリ結果に含まれる金融データの漏えい防止）
resource "aws_s3_bucket_public_access_block" "athena_results" {
  bucket = aws_s3_bucket.athena_results.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# 無料の SSE-S3（AES256）を強制適用（カスタム KMS CMK は使用しない）
# Trivy AWS-0132（CMK による暗号化）は、FinOps 方針（AGENTS.md：カスタム KMS CMK の作成禁止）に基づく意図的な例外
#trivy:ignore:AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "athena_results" {
  bucket = aws_s3_bucket.athena_results.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# クエリ結果は再生成可能な一時データのため短期間で自動削除し、ストレージ課金の累積を防止する。
# dbt-athena のテーブルデータ（dbt/ 配下）は集計結果を参照し続けられるよう別の保持日数とする
resource "aws_s3_bucket_lifecycle_configuration" "athena_results" {
  bucket = aws_s3_bucket.athena_results.id

  rule {
    id     = "expire-query-results"
    status = "Enabled"

    filter {
      prefix = "query-results/"
    }

    expiration {
      days = var.query_results_expiration_days
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }

  rule {
    id     = "expire-dbt-table-data"
    status = "Enabled"

    filter {
      prefix = local.dbt_data_prefix
    }

    expiration {
      days = var.dbt_data_expiration_days
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

# 非暗号化通信（HTTP）を拒否し、TLS（HTTPS）通信のみを強制するバケットポリシー
data "aws_iam_policy_document" "athena_results_enforce_tls" {
  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    actions = ["s3:*"]

    resources = [
      aws_s3_bucket.athena_results.arn,
      "${aws_s3_bucket.athena_results.arn}/*",
    ]

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "athena_results" {
  bucket = aws_s3_bucket.athena_results.id
  policy = data.aws_iam_policy_document.athena_results_enforce_tls.json

  depends_on = [aws_s3_bucket_public_access_block.athena_results]
}

# ---------------------------------------------------------------------------
# Athena Workgroup（1 クエリあたりのスキャン量上限で想定外課金を遮断）
# ---------------------------------------------------------------------------

resource "aws_athena_workgroup" "this" {
  name          = local.workgroup_name
  description   = "金融取引監査レイクハウス用 Athena ワークグループ（スキャン量上限付き）"
  state         = "ENABLED"
  force_destroy = var.force_destroy

  configuration {
    # クライアント側の設定上書きを禁止し、スキャン上限と暗号化設定を強制
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.bytes_scanned_cutoff_per_query

    engine_version {
      selected_engine_version = "AUTO"
    }

    result_configuration {
      output_location = "s3://${aws_s3_bucket.athena_results.id}/query-results/"

      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }

  tags = merge(local.common_tags, {
    Name = local.workgroup_name
  })
}
