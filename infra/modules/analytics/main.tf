# クエリ結果バケット名の一意性確保のため、実行中アカウント ID を動的に取得（ハードコード禁止）
data "aws_caller_identity" "current" {}

locals {
  # Glue データベース名はハイフン不可のためアンダースコアへ変換
  database_name       = replace("${var.project_name}_${var.environment}_lakehouse", "-", "_")
  workgroup_name      = "${var.project_name}-${var.environment}-workgroup"
  results_bucket_name = "${var.project_name}-${var.environment}-athena-results-${data.aws_caller_identity.current.account_id}"
  transactions_s3_uri = "s3://${var.processed_bucket_id}/${var.transactions_prefix}/"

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
    "projection.dt.range"         = "${var.partition_projection_start_date},NOW"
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

# クエリ結果は再生成可能な一時データのため短期間で自動削除し、ストレージ課金の累積を防止
resource "aws_s3_bucket_lifecycle_configuration" "athena_results" {
  bucket = aws_s3_bucket.athena_results.id

  rule {
    id     = "expire-query-results"
    status = "Enabled"

    filter {}

    expiration {
      days = var.query_results_expiration_days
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
