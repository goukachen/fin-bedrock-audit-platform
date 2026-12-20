# SNS ポリシーの送信元アカウント制限に使用するアカウント ID を動的に取得
data "aws_caller_identity" "current" {}

locals {
  name_prefix = "${var.project_name}-${var.environment}"
  common_tags = merge(
    {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Module      = "monitoring"
    },
    var.tags
  )
}

# 予算アラートおよび監査異常通知用の SNS トピック（カスタム KMS CMK は不使用）
# Trivy AWS-0095（トピック暗号化）は意図的な例外：AWS Budgets から暗号化トピックへ発行するには
# キーポリシーで budgets.amazonaws.com を許可する必要があり、ポリシーを変更できない AWS 管理キー
# （alias/aws/sns）では発行できない。CMK は FinOps 方針により作成しないため、暗号化を行わない。
# 通知本文には入力内容・応答内容・認証情報を含めず、利用者は Cognito の sub（仮名識別子）とセッション ID のみで示す
#trivy:ignore:AWS-0095
resource "aws_sns_topic" "alerts" {
  name = "${local.name_prefix}-alerts"

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-alerts"
  })
}

# AWS Budgets サービスからのみ本 SNS トピックへの Publish を許可する最小権限ポリシー
data "aws_iam_policy_document" "sns_alerts" {
  statement {
    sid    = "AllowAwsBudgetsPublish"
    effect = "Allow"

    principals {
      type        = "Service"
      identifiers = ["budgets.amazonaws.com"]
    }

    actions   = ["SNS:Publish"]
    resources = [aws_sns_topic.alerts.arn]

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "alerts" {
  arn    = aws_sns_topic.alerts.arn
  policy = data.aws_iam_policy_document.sns_alerts.json
}

# 任意のメールアドレス購読設定（未指定時は SNS トピックのみ作成）
resource "aws_sns_topic_subscription" "email" {
  for_each = toset(var.alert_email_addresses)

  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = each.value
}

# FinOps 月額 $1.00 予算アラート（実績・予測ともに 80% 超過で通知）
resource "aws_budgets_budget" "monthly_cost" {
  name         = "${local.name_prefix}-monthly-budget"
  budget_type  = "COST"
  limit_amount = var.monthly_budget_limit_usd
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = var.budget_alert_threshold_percent
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_sns_topic_arns  = [aws_sns_topic.alerts.arn]
    subscriber_email_addresses = var.alert_email_addresses
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = var.budget_alert_threshold_percent
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_sns_topic_arns  = [aws_sns_topic.alerts.arn]
    subscriber_email_addresses = var.alert_email_addresses
  }

  depends_on = [aws_sns_topic_policy.alerts]
}

# CloudWatch Logs グループ（FinOps 規約に基づき保持期間 3 日を強制・CMK 不使用）
resource "aws_cloudwatch_log_group" "managed" {
  for_each = toset(var.log_group_names)

  name              = each.value
  retention_in_days = var.log_retention_in_days

  tags = merge(local.common_tags, {
    Name = each.value
  })
}
