# バケット名の一意性確保と ARN の組み立てに使用（アカウント ID・リージョンのハードコード禁止）
data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

data "aws_region" "current" {}

# アカウントで有効な全リージョン（管理イベントのパーティション射影で使用）
data "aws_regions" "enabled" {}

locals {
  name_prefix = "${var.project_name}-${var.environment}"
  account_id  = data.aws_caller_identity.current.account_id
  region      = data.aws_region.current.region

  # 会話 API の書き込みキー（src/chat_api/audit.py の EVENT_PREFIX）と一致させる
  chat_events_prefix = "chat_events/"
  cloudtrail_prefix  = "cloudtrail"
  # 監査専用ワークグループの出力先（照会結果・監査用 mart のテーブルデータ）
  athena_results_prefix = "athena-results/"

  # 証跡とバケットポリシーの循環参照を避けるため、証跡の ARN は名称から組み立てる
  trail_name = "${local.name_prefix}-audit-trail"
  trail_arn  = "arn:${data.aws_partition.current.partition}:cloudtrail:${local.region}:${local.account_id}:trail/${local.trail_name}"

  # 管理イベントは 1 本目の証跡のみ無料のため、既存の証跡がある場合は重複して記録しない
  records_management_events = var.existing_management_trail_bucket == ""

  # CloudTrail ログの参照元。管理イベントは既存の証跡がある場合にその配信先を参照する
  own_trail_s3_uri = "s3://${aws_s3_bucket.audit.id}/${local.cloudtrail_prefix}/AWSLogs/${local.account_id}/CloudTrail/"
  cloudtrail_tables = {
    cloudtrail_data_events = {
      description = "raw・quarantine・会話履歴・監査イベントへの直接アクセス（CloudTrail データイベント）"
      location    = local.own_trail_s3_uri
      regions     = [local.region]
    }
    cloudtrail_management_events = {
      description = "モデル呼び出し・設定変更などの API 操作（CloudTrail 管理イベント）"
      location    = local.records_management_events ? local.own_trail_s3_uri : "s3://${var.existing_management_trail_bucket}/AWSLogs/${local.account_id}/CloudTrail/"
      regions     = sort(data.aws_regions.enabled.names)
    }
  }

  # 照会のたびに日数 × リージョン数の S3 LIST が発生するため、射影の範囲をログの保持日数に合わせる
  # （ライフサイクルによる削除の遅れを考慮し、2 日の余裕を持たせる）
  # NOW に続く「-」は減算を表し、日付の区切り文字ではない。このため dt の形式（yyyy-MM-dd・yyyy/MM/dd）によらず共用できる
  partition_projection_range = "NOW-${var.retention_days + 2}DAYS,NOW+1DAYS"

  common_tags = merge(
    {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Module      = "audit_log"
    },
    var.tags
  )
}

# ---------------------------------------------------------------------------
# 監査ログバケット（会話 API の監査イベント・CloudTrail ログ）
# ---------------------------------------------------------------------------

resource "aws_s3_bucket" "audit" {
  bucket        = "${local.name_prefix}-audit-logs-${local.account_id}"
  force_destroy = var.force_destroy

  tags = merge(local.common_tags, {
    Name      = "${local.name_prefix}-audit-logs"
    DataLayer = "audit-logs"
  })
}

resource "aws_s3_bucket_ownership_controls" "audit" {
  bucket = aws_s3_bucket.audit.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

# パブリックアクセスを 4 項目すべてブロック（利用者識別子を含む証跡の漏えい防止）
resource "aws_s3_bucket_public_access_block" "audit" {
  bucket = aws_s3_bucket.audit.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# 無料の SSE-S3（AES256）を強制適用（カスタム KMS CMK は使用しない）
# Trivy AWS-0132（CMK による暗号化）は、FinOps 方針（AGENTS.md：カスタム KMS CMK の作成禁止）に基づく意図的な例外
#trivy:ignore:AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "audit" {
  bucket = aws_s3_bucket.audit.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Trivy AWS-0090（バージョニング未有効）は dev 環境の意図的な例外：監査イベントの上書きは条件付き書き込みの
# 強制（下記バケットポリシー）で防止し、旧バージョンの保持による継続課金を避ける。本番相当の環境では true を指定する
#trivy:ignore:AWS-0090
resource "aws_s3_bucket_versioning" "audit" {
  bucket = aws_s3_bucket.audit.id

  versioning_configuration {
    status = var.enable_versioning ? "Enabled" : "Suspended"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "audit" {
  bucket = aws_s3_bucket.audit.id

  rule {
    id     = "expire-audit-logs"
    status = "Enabled"

    filter {}

    expiration {
      days = var.retention_days
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

data "aws_iam_policy_document" "audit_bucket" {
  # 非暗号化通信（HTTP）を拒否
  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    actions = ["s3:*"]

    resources = [
      aws_s3_bucket.audit.arn,
      "${aws_s3_bucket.audit.arn}/*",
    ]

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  # 記録済みの監査イベントの上書きを防ぐため、If-None-Match ヘッダーのない書き込みを全主体に対して拒否
  statement {
    sid    = "DenyUnconditionalAuditEventWrite"
    effect = "Deny"

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.audit.arn}/${local.chat_events_prefix}*"]

    condition {
      test     = "Null"
      variable = "s3:if-none-match"
      values   = ["true"]
    }
  }

  # CloudTrail の配信許可（本モジュールの証跡のみ）
  dynamic "statement" {
    for_each = var.enable_cloudtrail ? [1] : []

    content {
      sid       = "AllowCloudTrailAclCheck"
      effect    = "Allow"
      actions   = ["s3:GetBucketAcl"]
      resources = [aws_s3_bucket.audit.arn]

      principals {
        type        = "Service"
        identifiers = ["cloudtrail.amazonaws.com"]
      }

      condition {
        test     = "StringEquals"
        variable = "aws:SourceArn"
        values   = [local.trail_arn]
      }
    }
  }

  dynamic "statement" {
    for_each = var.enable_cloudtrail ? [1] : []

    content {
      sid       = "AllowCloudTrailWrite"
      effect    = "Allow"
      actions   = ["s3:PutObject"]
      resources = ["${aws_s3_bucket.audit.arn}/${local.cloudtrail_prefix}/AWSLogs/${local.account_id}/*"]

      principals {
        type        = "Service"
        identifiers = ["cloudtrail.amazonaws.com"]
      }

      condition {
        test     = "StringEquals"
        variable = "aws:SourceArn"
        values   = [local.trail_arn]
      }

      condition {
        test     = "StringEquals"
        variable = "s3:x-amz-acl"
        values   = ["bucket-owner-full-control"]
      }
    }
  }
}

resource "aws_s3_bucket_policy" "audit" {
  bucket = aws_s3_bucket.audit.id
  policy = data.aws_iam_policy_document.audit_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.audit]
}

# ---------------------------------------------------------------------------
# CloudTrail（会話 API を経由しない直接アクセスの記録）
# ---------------------------------------------------------------------------

# Trivy AWS-0015（CMK による暗号化）は、FinOps 方針（AGENTS.md：カスタム KMS CMK の作成禁止）に基づく意図的な例外。
# ログは SSE-S3 で暗号化される
#trivy:ignore:AWS-0015
resource "aws_cloudtrail" "audit" {
  count = var.enable_cloudtrail ? 1 : 0

  name           = local.trail_name
  s3_bucket_name = aws_s3_bucket.audit.id
  s3_key_prefix  = local.cloudtrail_prefix

  # 管理イベントを記録する場合は、IAM などグローバルサービスの変更（us-east-1 で記録）を含めるため全リージョンを対象とする。
  # データイベントのみの場合、対象リソースは本リージョンにのみ存在するため単一リージョンとする
  is_multi_region_trail         = local.records_management_events
  include_global_service_events = local.records_management_events

  # ダイジェストファイルにより、配信後のログの改ざん・削除を検知可能にする
  enable_log_file_validation = true

  dynamic "advanced_event_selector" {
    for_each = local.records_management_events ? [1] : []

    content {
      name = "Management events"

      field_selector {
        field  = "eventCategory"
        equals = ["Management"]
      }
    }
  }

  # 監査イベントに加え、監査用 mart・照会結果（athena-results/）への直接アクセスも記録する。
  # cloudtrail/ 配下は対象外とし、ログの配信・参照が新たなイベントを生む循環を避ける
  advanced_event_selector {
    name = "Sensitive S3 objects and chat audit events"

    field_selector {
      field  = "eventCategory"
      equals = ["Data"]
    }

    field_selector {
      field  = "resources.type"
      equals = ["AWS::S3::Object"]
    }

    field_selector {
      field = "resources.ARN"
      starts_with = concat(
        [for arn in var.sensitive_bucket_arns : "${arn}/"],
        [
          "${aws_s3_bucket.audit.arn}/${local.chat_events_prefix}",
          "${aws_s3_bucket.audit.arn}/${local.athena_results_prefix}",
        ],
      )
    }
  }

  advanced_event_selector {
    name = "Chat history table"

    field_selector {
      field  = "eventCategory"
      equals = ["Data"]
    }

    field_selector {
      field  = "resources.type"
      equals = ["AWS::DynamoDB::Table"]
    }

    field_selector {
      field  = "resources.ARN"
      equals = [var.chat_table_arn]
    }
  }

  tags = merge(local.common_tags, {
    Name = local.trail_name
  })

  depends_on = [aws_s3_bucket_policy.audit]
}

# ---------------------------------------------------------------------------
# 監査専用 Athena ワークグループ
# 会話 API は既存ワークグループの出力先（query-results/）を読み取れるため、監査ログの照会結果と監査用 mart の
# テーブルデータは、会話 API に読み取り権限のない監査ログバケットへ出力して閲覧権限を分離する
# ---------------------------------------------------------------------------

resource "aws_athena_workgroup" "audit" {
  name          = "${local.name_prefix}-audit-workgroup"
  description   = "監査ログの照会・監査用 mart の構築専用 Athena ワークグループ（スキャン量上限付き）"
  state         = "ENABLED"
  force_destroy = var.force_destroy

  configuration {
    # クライアント側の設定上書きを禁止し、出力先・スキャン上限・暗号化設定を強制
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.bytes_scanned_cutoff_per_query

    engine_version {
      selected_engine_version = "AUTO"
    }

    result_configuration {
      output_location = "s3://${aws_s3_bucket.audit.id}/${local.athena_results_prefix}"

      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-audit-workgroup"
  })
}

# ---------------------------------------------------------------------------
# Glue テーブル（パーティション射影により Crawler・MSCK REPAIR を不要とする）
# ---------------------------------------------------------------------------

# 会話 API の監査イベント。受信イベントに存在しない項目は NULL となる
resource "aws_glue_catalog_table" "chat_events" {
  name          = "chat_audit_events"
  database_name = var.glue_database_name
  description   = "会話 API の利用証跡（1 リクエストにつき受信・完了の 2 件、会話本文は含まない）"
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    "classification"              = "json"
    "EXTERNAL"                    = "TRUE"
    "projection.enabled"          = "true"
    "projection.dt.type"          = "date"
    "projection.dt.format"        = "yyyy-MM-dd"
    "projection.dt.range"         = local.partition_projection_range
    "projection.dt.interval"      = "1"
    "projection.dt.interval.unit" = "DAYS"
    "storage.location.template"   = "s3://${aws_s3_bucket.audit.id}/${local.chat_events_prefix}dt=$${dt}/"
  }

  partition_keys {
    name    = "dt"
    type    = "string"
    comment = "受信日（JST、yyyy-MM-dd）"
  }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.audit.id}/${local.chat_events_prefix}"
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      name                  = "json"
      serialization_library = "org.openx.data.jsonserde.JsonSerDe"
    }

    dynamic "columns" {
      for_each = [
        { name = "schema_version", type = "string", comment = "イベント形式の版数" },
        { name = "event_type", type = "string", comment = "request_received（受信）/ request_completed（完了）" },
        { name = "request_id", type = "string", comment = "API Gateway のリクエスト ID（直接呼び出しは direct- で始まる）" },
        { name = "occurred_at", type = "string", comment = "記録日時（UTC、ISO 8601）" },
        { name = "user_sub", type = "string", comment = "検証済み JWT クレーム sub" },
        { name = "route", type = "string", comment = "ルートキー（未定義のルートは unknown）" },
        { name = "session_id", type = "string", comment = "セッション ID" },
        { name = "outcome", type = "string", comment = "結果区分" },
        { name = "http_status", type = "int", comment = "応答ステータス" },
        { name = "latency_ms", type = "bigint", comment = "処理時間（ミリ秒）" },
        { name = "message_length", type = "int", comment = "入力の文字数" },
        { name = "input_masked", type = "boolean", comment = "入力のマスキング有無（未評価は NULL）" },
        { name = "output_masked", type = "boolean", comment = "応答のマスキング有無（未評価は NULL）" },
        { name = "blocked_categories", type = "array<string>", comment = "Guardrail による遮断の検知種別" },
        { name = "input_guardrail", type = "string", comment = "入力評価用 Guardrail の ID とバージョン" },
        { name = "output_guardrail", type = "string", comment = "出力評価用 Guardrail の ID とバージョン" },
        { name = "model_id", type = "string", comment = "推論プロファイル ID" },
        { name = "converse_request_ids", type = "array<string>", comment = "Converse の AWS リクエスト ID" },
        { name = "input_tokens", type = "bigint", comment = "入力トークン数の合計" },
        { name = "output_tokens", type = "bigint", comment = "出力トークン数の合計" },
        { name = "tool_calls", type = "array<struct<name:string,arguments:struct<date:string,flag_type:string,min_level:string,limit:int>,status:string,row_count:int,query_execution_ids:array<string>>>", comment = "照会ツールの実行記録" },
      ]

      content {
        name    = columns.value.name
        type    = columns.value.type
        comment = columns.value.comment
      }
    }
  }
}

# CloudTrail ログ。分析で使用する項目のみを定義する（定義のない項目は読み飛ばされる）
resource "aws_glue_catalog_table" "cloudtrail" {
  for_each = local.cloudtrail_tables

  name          = each.key
  database_name = var.glue_database_name
  description   = each.value.description
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    "classification"              = "cloudtrail"
    "EXTERNAL"                    = "TRUE"
    "projection.enabled"          = "true"
    "projection.region.type"      = "enum"
    "projection.region.values"    = join(",", each.value.regions)
    "projection.dt.type"          = "date"
    "projection.dt.format"        = "yyyy/MM/dd"
    "projection.dt.range"         = local.partition_projection_range
    "projection.dt.interval"      = "1"
    "projection.dt.interval.unit" = "DAYS"
    "storage.location.template"   = "${each.value.location}$${region}/$${dt}/"
  }

  partition_keys {
    name    = "region"
    type    = "string"
    comment = "イベントが記録されたリージョン"
  }

  partition_keys {
    name    = "dt"
    type    = "string"
    comment = "配信日（UTC、yyyy/MM/dd）"
  }

  storage_descriptor {
    location      = each.value.location
    input_format  = "com.amazon.emr.cloudtrail.CloudTrailInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      name                  = "cloudtrail"
      serialization_library = "org.apache.hive.hcatalog.data.JsonSerDe"
    }

    dynamic "columns" {
      for_each = [
        { name = "useridentity", type = "struct<type:string,principalid:string,arn:string,accountid:string,invokedby:string,username:string,sessioncontext:struct<sessionissuer:struct<type:string,principalid:string,arn:string,accountid:string,username:string>>>", comment = "操作の主体" },
        { name = "eventtime", type = "string", comment = "発生日時（UTC、ISO 8601）" },
        { name = "eventsource", type = "string", comment = "対象サービス" },
        { name = "eventname", type = "string", comment = "API 操作名" },
        { name = "awsregion", type = "string", comment = "操作対象のリージョン" },
        { name = "sourceipaddress", type = "string", comment = "送信元 IP アドレス" },
        { name = "useragent", type = "string", comment = "ユーザーエージェント" },
        { name = "errorcode", type = "string", comment = "エラーコード" },
        { name = "requestparameters", type = "string", comment = "要求パラメーター（JSON 文字列）" },
        { name = "responseelements", type = "string", comment = "応答要素（JSON 文字列）" },
        { name = "requestid", type = "string", comment = "AWS リクエスト ID" },
        { name = "eventid", type = "string", comment = "イベントの一意識別子" },
        { name = "readonly", type = "string", comment = "読み取り専用操作か" },
        { name = "resources", type = "array<struct<arn:string,accountid:string,type:string>>", comment = "対象リソース" },
        { name = "eventcategory", type = "string", comment = "イベント区分（Management / Data）" },
      ]

      content {
        name    = columns.value.name
        type    = columns.value.type
        comment = columns.value.comment
      }
    }
  }
}
