variable "project_name" {
  description = "監視・予算リソースの命名および共通タグに使用するプロジェクト名"
  type        = string
}

variable "environment" {
  description = "デプロイ先環境名（例: dev, stg, prod）"
  type        = string
}

variable "monthly_budget_limit_usd" {
  description = "AWS Budgets の月額上限金額（USD・既定値は FinOps 規約に基づき 1.00）"
  type        = string
  default     = "1.00"

  validation {
    condition     = can(tonumber(var.monthly_budget_limit_usd)) && tonumber(var.monthly_budget_limit_usd) > 0
    error_message = "monthly_budget_limit_usd は 0 より大きい数値文字列で指定してください。"
  }
}

variable "budget_alert_threshold_percent" {
  description = "予算アラートを発火させる使用率しきい値（%・実績および予測の両方に適用）"
  type        = number
  default     = 80

  validation {
    condition     = var.budget_alert_threshold_percent > 0 && var.budget_alert_threshold_percent <= 100
    error_message = "budget_alert_threshold_percent は 1〜100 の範囲で指定してください。"
  }
}

variable "alert_email_addresses" {
  description = "予算超過・コンプライアンス異常通知を受信するメールアドレス一覧（任意）"
  type        = list(string)
  default     = []
}

variable "log_retention_in_days" {
  description = "CloudWatch Logs の保持日数（FinOps 規約により既定値は 3 日）"
  type        = number
  default     = 3

  validation {
    condition     = var.log_retention_in_days == 3
    error_message = "FinOps 規約に基づき、log_retention_in_days は 3 を指定してください。"
  }
}

variable "log_group_names" {
  description = "保持期間 3 日を強制適用して作成する CloudWatch Log Group 名の一覧"
  type        = list(string)
  default     = []
}

variable "tags" {
  description = "全監視リソースへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}
