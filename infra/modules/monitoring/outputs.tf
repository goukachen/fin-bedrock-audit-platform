output "sns_topic_arn" {
  description = "アラート通知用 SNS トピックの ARN"
  value       = aws_sns_topic.alerts.arn
}

output "sns_topic_name" {
  description = "アラート通知用 SNS トピック名"
  value       = aws_sns_topic.alerts.name
}

output "budget_name" {
  description = "作成された AWS Budgets 月額予算名"
  value       = aws_budgets_budget.monthly_cost.name
}

output "log_group_names" {
  description = "保持期間 3 日で管理される CloudWatch Log Group 名のマップ"
  value       = { for k, v in aws_cloudwatch_log_group.managed : k => v.name }
}

output "log_group_arns" {
  description = "保持期間 3 日で管理される CloudWatch Log Group ARN のマップ"
  value       = { for k, v in aws_cloudwatch_log_group.managed : k => v.arn }
}
