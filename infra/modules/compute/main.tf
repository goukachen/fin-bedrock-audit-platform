# 信頼ポリシーの送信元アカウント限定に使用するアカウント ID を動的に取得（ハードコード禁止）
data "aws_caller_identity" "current" {}

# Glue Data Catalog の ARN 組み立て用（照会ツールの最小権限 IAM）
data "aws_partition" "current" {}

data "aws_region" "current" {}

locals {
  name_prefix         = "${var.project_name}-${var.environment}"
  validator_func_name = "${local.name_prefix}-validator"
  chat_func_name      = "${local.name_prefix}-chat-api"

  # 会話 API の照会ツールが参照する Glue Data Catalog のリソース（marts 層の固定テーブルのみ）
  glue_arn_prefix   = "arn:${data.aws_partition.current.partition}:glue:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}"
  glue_catalog_arn  = "${local.glue_arn_prefix}:catalog"
  glue_database_arn = "${local.glue_arn_prefix}:database/${var.athena_database_name}"
  glue_table_arns   = [for t in var.athena_table_names : "${local.glue_arn_prefix}:table/${var.athena_database_name}/${t}"]

  common_tags = merge(
    {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Module      = "compute"
    },
    var.tags
  )
}

# ---------------------------------------------------------------------------
# デプロイパッケージ（src/ を ZIP 化し、テストコード・キャッシュは除外）
# ---------------------------------------------------------------------------

data "archive_file" "lambda_package" {
  type        = "zip"
  source_dir  = var.source_dir
  output_path = "${path.root}/.build/${local.name_prefix}-lambda.zip"
  excludes = [
    "tests/**",
    "**/__pycache__/**",
    "**/*.pyc",
  ]
}

# ---------------------------------------------------------------------------
# Lambda 用セキュリティグループ（受信なし・送信は VPC エンドポイント宛て HTTPS のみ）
# ---------------------------------------------------------------------------

# 注記：セキュリティグループおよびルールの description は AWS 仕様により ASCII 文字のみ受け付けるため英語表記とする
resource "aws_security_group" "lambda" {
  name        = "${local.name_prefix}-lambda-sg"
  description = "VPC Lambda SG: no ingress, HTTPS egress to VPC endpoints only"
  vpc_id      = var.vpc_id

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-lambda-sg"
  })
}

# S3・DynamoDB Gateway Endpoint 宛て HTTPS（プレフィックスリストで送信先を限定）
# プレフィックスリスト ID は apply 時まで確定しないため、件数が静的に定まる count を使用する（for_each は plan 時にエラーとなる）
resource "aws_vpc_security_group_egress_rule" "lambda_to_gateway_endpoints" {
  count = length(var.gateway_prefix_list_ids)

  security_group_id = aws_security_group.lambda.id
  description       = "HTTPS egress to S3/DynamoDB gateway endpoints"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = var.gateway_prefix_list_ids[count.index]
}

# Interface Endpoint（Bedrock Runtime・SNS・Athena）宛て HTTPS（VPC CIDR 内に限定）
resource "aws_vpc_security_group_egress_rule" "lambda_to_interface_endpoints" {
  security_group_id = aws_security_group.lambda.id
  description       = "HTTPS egress to interface endpoints (Bedrock Runtime, SNS) in VPC"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = var.vpc_cidr_block
}

# ---------------------------------------------------------------------------
# IAM 共通定義
# 注記：IAM ロールの description は AWS 仕様により日本語を受け付けないため英語表記とする
# ---------------------------------------------------------------------------

# Lambda サービスのみが引き受け可能な信頼ポリシー（自アカウントからの呼び出しに限定）
data "aws_iam_policy_document" "lambda_assume" {
  statement {
    sid     = "AllowLambdaAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

# VPC 内 Lambda の ENI 管理権限
# 注記：ec2:Describe* 系および Lambda サービスによる ENI 作成・削除はリソース単位の制限に対応していないため、
#       AWS 仕様上の制約として本ステートメントのみ Resource "*" を許容する（AWSLambdaVPCAccessExecutionRole 相当、
#       ただし同マネージドポリシーに含まれる全ロググループへの書き込み権限は付与しない）
data "aws_iam_policy_document" "vpc_eni" {
  statement {
    sid    = "AllowVpcNetworkInterfaceManagement"
    effect = "Allow"
    actions = [
      "ec2:CreateNetworkInterface",
      "ec2:DescribeNetworkInterfaces",
      "ec2:DescribeSubnets",
      "ec2:DeleteNetworkInterface",
      "ec2:AssignPrivateIpAddresses",
      "ec2:UnassignPrivateIpAddresses",
    ]
    resources = ["*"]
  }
}

# ---------------------------------------------------------------------------
# 検証 Lambda（raw CSV → 検証・隔離・Parquet 変換）
# ---------------------------------------------------------------------------

resource "aws_iam_role" "validator" {
  name               = "${local.validator_func_name}-role"
  description        = "Least-privilege execution role for transaction CSV validator Lambda"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json

  tags = local.common_tags
}

data "aws_iam_policy_document" "validator" {
  source_policy_documents = [data.aws_iam_policy_document.vpc_eni.json]

  statement {
    sid       = "ReadRawObjects"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = ["${var.raw_bucket_arn}/*"]
  }

  # HeadObject による冪等性チェックで未存在時に 403 ではなく 404 を受け取るため ListBucket を付与
  statement {
    sid       = "ListProcessedBucketForIdempotency"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [var.processed_bucket_arn]
  }

  statement {
    sid       = "ReadWriteProcessedObjects"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${var.processed_bucket_arn}/*"]
  }

  statement {
    sid       = "WriteQuarantineObjects"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = ["${var.quarantine_bucket_arn}/*"]
  }

  # 保持期間 3 日で事前作成済みのロググループ内ストリームのみに書き込みを限定
  statement {
    sid       = "WriteOwnLogStreams"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${var.validator_log_group_arn}:log-stream:*"]
  }
}

resource "aws_iam_role_policy" "validator" {
  name   = "${local.validator_func_name}-policy"
  role   = aws_iam_role.validator.id
  policy = data.aws_iam_policy_document.validator.json
}

resource "aws_lambda_function" "validator" {
  function_name    = local.validator_func_name
  description      = "raw バケットの取引 CSV を検証し、正常データを Parquet、異常データを quarantine へ出力する"
  role             = aws_iam_role.validator.arn
  runtime          = var.runtime
  architectures    = [var.architecture]
  handler          = "lambda_validator.handler.lambda_handler"
  filename         = data.archive_file.lambda_package.output_path
  source_code_hash = data.archive_file.lambda_package.output_base64sha256
  layers           = var.validator_layer_arns
  memory_size      = var.validator_memory_size
  timeout          = var.validator_timeout

  vpc_config {
    subnet_ids         = var.subnet_ids
    security_group_ids = [aws_security_group.lambda.id]
  }

  logging_config {
    log_format = "Text"
    log_group  = var.validator_log_group_name
  }

  environment {
    variables = {
      PROCESSED_BUCKET  = var.processed_bucket_id
      QUARANTINE_BUCKET = var.quarantine_bucket_id
    }
  }

  tags = merge(local.common_tags, {
    Name = local.validator_func_name
  })

  # ENI 権限付与前に関数作成が走ると VPC 設定の検証で失敗するため、ポリシー適用後に作成する
  depends_on = [aws_iam_role_policy.validator]
}

# 非同期呼び出し（S3 イベント）の再試行回数を抑制し、不正ファイルによる無駄な再実行課金を防止
resource "aws_lambda_function_event_invoke_config" "validator" {
  function_name                = aws_lambda_function.validator.function_name
  maximum_retry_attempts       = 1
  maximum_event_age_in_seconds = 3600
}

# raw バケットからの呼び出しのみを許可するリソースベースポリシー
resource "aws_lambda_permission" "allow_raw_bucket" {
  statement_id   = "AllowExecutionFromRawBucket"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.validator.function_name
  principal      = "s3.amazonaws.com"
  source_arn     = var.raw_bucket_arn
  source_account = data.aws_caller_identity.current.account_id
}

# 取引 CSV（既定接頭辞 daily_transactions_ かつ拡張子 .csv）のアップロードのみを契機に起動
# pyarrow レイヤー未指定時は Parquet 変換が import エラーで必ず失敗するため、イベント通知自体を作成しない
resource "aws_s3_bucket_notification" "raw" {
  count = length(var.validator_layer_arns) > 0 ? 1 : 0

  bucket = var.raw_bucket_id

  lambda_function {
    lambda_function_arn = aws_lambda_function.validator.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = var.validator_trigger_prefix
    filter_suffix       = ".csv"
  }

  depends_on = [aws_lambda_permission.allow_raw_bucket]
}

# ---------------------------------------------------------------------------
# 会話 API Lambda（API Gateway → Bedrock + Guardrails → DynamoDB 会話履歴）
# ---------------------------------------------------------------------------

resource "aws_iam_role" "chat" {
  name               = "${local.chat_func_name}-role"
  description        = "Least-privilege execution role for multi-user chat API Lambda"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json

  tags = local.common_tags
}

data "aws_iam_policy_document" "chat" {
  source_policy_documents = [data.aws_iam_policy_document.vpc_eni.json]

  # 会話履歴の追記・時系列取得のみ許可（Scan・削除・テーブル操作は不可）
  statement {
    sid       = "ReadWriteChatHistory"
    effect    = "Allow"
    actions   = ["dynamodb:PutItem", "dynamodb:Query"]
    resources = [var.chat_table_arn]
  }

  # 推論プロファイル自体の呼び出し権限
  statement {
    sid       = "InvokeDefaultInferenceProfile"
    effect    = "Allow"
    actions   = ["bedrock:InvokeModel"]
    resources = [var.bedrock_inference_profile_arn]
  }

  # ルーティング先基盤モデルの呼び出し権限（当該推論プロファイル経由の呼び出しに限定し、基盤モデルの直接呼び出しは不可）
  statement {
    sid       = "InvokeFoundationModelsViaProfileOnly"
    effect    = "Allow"
    actions   = ["bedrock:InvokeModel"]
    resources = var.bedrock_foundation_model_arns

    condition {
      test     = "StringEquals"
      variable = "bedrock:InferenceProfileArn"
      values   = [var.bedrock_inference_profile_arn]
    }
  }

  statement {
    sid       = "ApplyAuditGuardrail"
    effect    = "Allow"
    actions   = ["bedrock:ApplyGuardrail"]
    resources = concat([var.guardrail_arn, var.output_guardrail_arn], var.guardrail_profile_arns)
  }

  statement {
    sid       = "PublishComplianceAlerts"
    effect    = "Allow"
    actions   = ["sns:Publish"]
    resources = [var.alerts_topic_arn]
  }

  statement {
    sid       = "WriteOwnLogStreams"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${var.chat_log_group_arn}:log-stream:*"]
  }

  # 照会ツール：スキャン量上限付きワークグループでのクエリ実行・結果取得・期限超過時の停止のみ
  statement {
    sid    = "RunAuditQueriesOnWorkgroup"
    effect = "Allow"
    actions = [
      "athena:StartQueryExecution",
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:StopQueryExecution",
    ]
    resources = [var.athena_workgroup_arn]
  }

  # Athena が呼び出し元の権限で参照するテーブル定義（marts 層の固定テーブルのみ、変更系は不可）
  statement {
    sid    = "ReadMartsCatalog"
    effect = "Allow"
    actions = [
      "glue:GetDatabase",
      "glue:GetTable",
      "glue:GetPartitions",
    ]
    resources = concat([local.glue_catalog_arn, local.glue_database_arn], local.glue_table_arns)
  }

  # Athena がバケットの所在リージョンを確認するための権限（バケット単位の操作のみ）
  statement {
    sid       = "GetAthenaResultsBucketLocation"
    effect    = "Allow"
    actions   = ["s3:GetBucketLocation"]
    resources = [var.athena_results_bucket_arn]
  }

  # 一覧取得は dbt テーブルデータ・クエリ結果のプレフィックス配下に限定
  statement {
    sid       = "ListAthenaResultsPrefixes"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [var.athena_results_bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["${var.athena_dbt_data_prefix}*", "${var.athena_query_results_prefix}*"]
    }
  }

  # dbt-athena が出力した marts テーブルデータの読み取りのみ（書き込み・削除は不可）
  statement {
    sid       = "ReadDbtTableData"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = ["${var.athena_results_bucket_arn}/${var.athena_dbt_data_prefix}*"]
  }

  # Athena のクエリ結果の書き込み・読み取り（ワークグループ設定の出力先プレフィックスのみ）
  statement {
    sid    = "ReadWriteQueryResults"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]
    resources = ["${var.athena_results_bucket_arn}/${var.athena_query_results_prefix}*"]
  }

  # 監査イベントの書き込みのみ許可（証跡の参照・削除は不可。上書きはバケットポリシーで拒否）
  statement {
    sid       = "WriteAuditEvents"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = ["${var.audit_log_bucket_arn}/${var.audit_chat_events_prefix}*"]
  }
}

resource "aws_iam_role_policy" "chat" {
  name   = "${local.chat_func_name}-policy"
  role   = aws_iam_role.chat.id
  policy = data.aws_iam_policy_document.chat.json
}

resource "aws_lambda_function" "chat" {
  function_name    = local.chat_func_name
  description      = "Cognito 認証済み利用者の監査相談に Bedrock（Guardrails 適用・Athena 照会ツール付き）で応答し、会話履歴を利用者単位で保存する"
  role             = aws_iam_role.chat.arn
  runtime          = var.runtime
  architectures    = [var.architecture]
  handler          = "chat_api.handler.lambda_handler"
  filename         = data.archive_file.lambda_package.output_path
  source_code_hash = data.archive_file.lambda_package.output_base64sha256
  memory_size      = var.chat_memory_size
  timeout          = var.chat_timeout

  vpc_config {
    subnet_ids         = var.subnet_ids
    security_group_ids = [aws_security_group.lambda.id]
  }

  logging_config {
    log_format = "Text"
    log_group  = var.chat_log_group_name
  }

  environment {
    variables = {
      CHAT_TABLE_NAME          = var.chat_table_name
      TTL_ATTRIBUTE_NAME       = var.chat_ttl_attribute_name
      MESSAGE_RETENTION_DAYS   = tostring(var.chat_message_retention_days)
      BEDROCK_MODEL_ID         = var.bedrock_model_id
      GUARDRAIL_ID             = var.guardrail_id
      GUARDRAIL_VERSION        = var.guardrail_version
      OUTPUT_GUARDRAIL_ID      = var.output_guardrail_id
      OUTPUT_GUARDRAIL_VERSION = var.output_guardrail_version
      ALERT_TOPIC_ARN          = var.alerts_topic_arn
      ATHENA_WORKGROUP         = var.athena_workgroup_name
      ATHENA_DATABASE          = var.athena_database_name
      AUDIT_LOG_BUCKET         = var.audit_log_bucket_id
    }
  }

  tags = merge(local.common_tags, {
    Name = local.chat_func_name
  })

  depends_on = [aws_iam_role_policy.chat]
}
