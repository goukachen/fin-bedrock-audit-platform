# 現在の AWS リージョンを動的に取得し、エンドポイントサービス名のハードコードを防止する
data "aws_region" "current" {}

locals {
  name_prefix = "${var.project_name}-${var.environment}"
  common_tags = merge(
    {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Module      = "network"
    },
    var.tags
  )
}

# 金融データ基盤向けの閉域 VPC（NAT Gateway・Internet Gateway は作成しない）
# Trivy AWS-0178（VPC フローログ未有効）は dev 環境の意図的な例外：インターネットへの経路を持たず、
# 通信先は VPC エンドポイント経由の AWS サービスに限られるため、ログ取り込みの継続課金を避けて無効とする。
# 本番相当の環境では S3 宛てのフローログ（CloudWatch Logs より低コスト）の追加を検討する
#trivy:ignore:AWS-0178
resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-vpc"
  })
}

# Lambda 等を配置するプライベートサブネット（パブリック IP 自動付与を明示的に無効化）
resource "aws_subnet" "private" {
  count = length(var.private_subnet_cidrs)

  vpc_id                  = aws_vpc.this.id
  cidr_block              = var.private_subnet_cidrs[count.index]
  availability_zone       = var.availability_zones[count.index]
  map_public_ip_on_launch = false

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-private-${count.index + 1}"
    Tier = "private"
  })
}

# プライベートサブネット用ルートテーブル（S3・DynamoDB Gateway Endpoint 経由の通信のみ許可）
resource "aws_route_table" "private" {
  vpc_id = aws_vpc.this.id

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-private-rt"
  })
}

resource "aws_route_table_association" "private" {
  count = length(aws_subnet.private)

  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

# 無料の S3 Gateway VPC Endpoint（データ転送コストおよび NAT 課金を回避）
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${data.aws_region.current.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-s3-gateway-vpce"
  })
}

# 無料の DynamoDB Gateway VPC Endpoint（VPC 内 Lambda から会話履歴テーブルへ NAT を経由せず到達）
resource "aws_vpc_endpoint" "dynamodb" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${data.aws_region.current.region}.dynamodb"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-dynamodb-gateway-vpce"
  })
}

# Interface Endpoint 共通セキュリティグループ（enable_private_endpoints = true 時のみ作成）
# - VPC CIDR からの HTTPS 受信のみ許可（エンドポイントは自ら通信を開始しないため送信ルールは設けない）
# - description は AWS 仕様により ASCII 文字のみ受け付けるため英語表記とする
resource "aws_security_group" "interface_endpoints" {
  count = var.enable_private_endpoints ? 1 : 0

  name        = "${local.name_prefix}-interface-vpce-sg"
  description = "Interface endpoints SG: HTTPS ingress from VPC CIDR only"
  vpc_id      = aws_vpc.this.id

  ingress {
    description = "HTTPS from VPC CIDR"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [aws_vpc.this.cidr_block]
  }

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-interface-vpce-sg"
  })
}

# 有料の Interface VPC Endpoint（Bedrock Runtime・SNS・Athena）
# - FinOps 方針により変数フラグで切替制御し、時間課金を抑えるため先頭 N 個の AZ（既定 1 AZ）のみに配置する
# - 無効時は VPC 内 Lambda から Bedrock・SNS・Athena へ到達できないため、デモ実施時のみ有効化し検証後に無効化する運用とする
resource "aws_vpc_endpoint" "interface" {
  for_each = var.enable_private_endpoints ? toset(var.interface_endpoint_services) : toset([])

  vpc_id              = aws_vpc.this.id
  service_name        = "com.amazonaws.${data.aws_region.current.region}.${each.value}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = slice(aws_subnet.private[*].id, 0, min(var.interface_endpoint_az_count, length(aws_subnet.private)))
  security_group_ids  = [aws_security_group.interface_endpoints[0].id]
  private_dns_enabled = true

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-${each.value}-vpce"
  })
}
