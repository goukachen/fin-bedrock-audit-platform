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
  description = "有料の Bedrock Runtime Interface VPC Endpoint（AWS PrivateLink）を有効化するフラグ（dev 環境ではコスト最適化のため false を既定値とする）"
  type        = bool
  default     = false
}

variable "tags" {
  description = "全ネットワークリソースへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}
