variable "project_name" {
  description = "リソース命名および共通タグに使用するプロジェクト名"
  type        = string
}

variable "environment" {
  description = "デプロイ先環境名（例: dev, stg, prod）"
  type        = string
}

variable "vpc_cidr" {
  description = "VPC に割り当てる IPv4 CIDR ブロック"
  type        = string
  default     = "10.0.0.0/16"
}

variable "availability_zones" {
  description = "プライベートサブネットを配置するアベイラビリティゾーンの一覧"
  type        = list(string)
}

variable "private_subnet_cidrs" {
  description = "プライベートサブネットに割り当てる IPv4 CIDR ブロックの一覧（availability_zones と同数）"
  type        = list(string)

  validation {
    condition     = length(var.private_subnet_cidrs) >= 2
    error_message = "可用性確保のため、private_subnet_cidrs は 2 つ以上指定してください。"
  }
}

variable "enable_private_endpoints" {
  description = "有料の Interface VPC Endpoint（AWS PrivateLink：Bedrock Runtime・SNS・Athena）を有効化するフラグ（dev 環境ではコスト最適化のため false を既定値とし、デモ実施時のみ true とする）"
  type        = bool
  default     = false
}

variable "interface_endpoint_services" {
  description = "Interface VPC Endpoint を作成する AWS サービス名の一覧（com.amazonaws.<region>. 以降の部分）"
  type        = list(string)
  default     = ["bedrock-runtime", "sns", "athena"]

  validation {
    condition     = alltrue([for s in var.interface_endpoint_services : contains(["bedrock-runtime", "sns", "athena"], s)])
    error_message = "不要な有料エンドポイントの作成を防ぐため、interface_endpoint_services には bedrock-runtime・sns・athena のみ指定できます。"
  }
}

variable "interface_endpoint_az_count" {
  description = "Interface VPC Endpoint を配置する AZ 数（時間課金は AZ 単位のため dev 環境は 1 AZ を既定値とする）"
  type        = number
  default     = 1

  validation {
    condition     = var.interface_endpoint_az_count >= 1
    error_message = "interface_endpoint_az_count は 1 以上を指定してください。"
  }
}

variable "tags" {
  description = "全ネットワークリソースへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}
