# バケット名の一意性確保のため、実行中アカウント ID を動的に取得（ハードコード禁止）
data "aws_caller_identity" "current" {}

locals {
  bucket_layers = toset(["raw", "processed", "quarantine"])
  common_tags = merge(
    {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Module      = "storage"
    },
    var.tags
  )
}

# データレイク 3層バケット（raw: 取込元 / processed: 検証済 Parquet / quarantine: 異常隔離）
resource "aws_s3_bucket" "layers" {
  for_each = local.bucket_layers

  bucket        = "${var.project_name}-${var.environment}-${each.key}-${data.aws_caller_identity.current.account_id}"
  force_destroy = var.force_destroy

  tags = merge(local.common_tags, {
    Name      = "${var.project_name}-${var.environment}-${each.key}"
    DataLayer = each.key
  })
}

# すべてのバケットでレガシー ACL を無効化し、バケット所有者強制モードを適用
resource "aws_s3_bucket_ownership_controls" "layers" {
  for_each = aws_s3_bucket.layers

  bucket = each.value.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

# パブリックアクセスを 4 項目すべてブロック（金融データの公開事故を完全防止）
resource "aws_s3_bucket_public_access_block" "layers" {
  for_each = aws_s3_bucket.layers

  bucket = each.value.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# 無料のサーバー側暗号化 SSE-S3（AES256）を強制適用（カスタム KMS CMK は使用しない）
# Trivy AWS-0132（CMK による暗号化）は、FinOps 方針（AGENTS.md：カスタム KMS CMK の作成禁止）に基づく意図的な例外
#trivy:ignore:AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "layers" {
  for_each = aws_s3_bucket.layers

  bucket = each.value.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# バージョニング設定（dev 環境ではコスト最小化のため既定で無効化）
# Trivy AWS-0090（バージョニング未有効）は dev 環境の意図的な例外：旧バージョンの保持による継続課金を避けるため
# enable_versioning 変数で制御し、本番相当の環境では true を指定して改ざん・誤削除からの復旧を担保する
#trivy:ignore:AWS-0090
resource "aws_s3_bucket_versioning" "layers" {
  for_each = aws_s3_bucket.layers

  bucket = each.value.id

  versioning_configuration {
    status = var.enable_versioning ? "Enabled" : "Suspended"
  }
}

# ライフサイクルポリシー（不要データおよび未完了マルチパートアップロードの自動削除で課金膨張を防止）
resource "aws_s3_bucket_lifecycle_configuration" "layers" {
  for_each = aws_s3_bucket.layers

  bucket = each.value.id

  rule {
    id     = "expire-objects-and-abort-multipart"
    status = "Enabled"

    filter {}

    expiration {
      days = var.lifecycle_expiration_days
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

# 非暗号化通信（HTTP）を拒否し、TLS（HTTPS）通信のみを強制するバケットポリシー
data "aws_iam_policy_document" "enforce_tls" {
  for_each = aws_s3_bucket.layers

  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    actions = ["s3:*"]

    resources = [
      each.value.arn,
      "${each.value.arn}/*",
    ]

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "layers" {
  for_each = aws_s3_bucket.layers

  bucket = each.value.id
  policy = data.aws_iam_policy_document.enforce_tls[each.key].json

  depends_on = [aws_s3_bucket_public_access_block.layers]
}
