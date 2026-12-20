variable "project_name" {
  description = "API Gateway リソースの命名および共通タグに使用するプロジェクト名"
  type        = string
}

variable "environment" {
  description = "デプロイ先環境名（例: dev, stg, prod）"
  type        = string
}

variable "chat_function_name" {
  description = "統合先の会話 API Lambda 関数名（呼び出し許可の付与対象）"
  type        = string
}

variable "chat_function_invoke_arn" {
  description = "統合先の会話 API Lambda の呼び出し ARN"
  type        = string
}

variable "jwt_issuer_url" {
  description = "JWT オーソライザーが検証する発行者（issuer）URL（Cognito ユーザープール）"
  type        = string
}

variable "jwt_audiences" {
  description = "JWT オーソライザーが許可する audience（Cognito アプリクライアント ID）一覧"
  type        = list(string)
}

variable "access_log_group_arn" {
  description = "API アクセスログの出力先 CloudWatch Log Group ARN（monitoring モジュールで保持期間 3 日として作成済み）"
  type        = string
}

variable "throttling_burst_limit" {
  description = "ルート単位のバーストリクエスト上限（不正利用による Bedrock 従量課金の急増を抑止）"
  type        = number
  default     = 10
}

variable "throttling_rate_limit" {
  description = "ルート単位の定常リクエストレート上限（リクエスト / 秒）"
  type        = number
  default     = 5
}

variable "cors_allow_origins" {
  description = "CORS で許可するオリジン一覧（未指定時は CORS 設定なし、ワイルドカード指定は禁止）"
  type        = list(string)
  default     = []

  validation {
    condition     = !contains(var.cors_allow_origins, "*")
    error_message = "cors_allow_origins にワイルドカード * は指定できません。許可するオリジンを明示してください。"
  }
}

variable "tags" {
  description = "全 API リソースへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}
