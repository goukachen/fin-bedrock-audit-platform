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

# プライベートサブネット用ルートテーブル（S3 Gateway Endpoint 経由の通信のみ許可）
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
  service_name      = "com.amazonaws.${data.aws_region.current.name}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-s3-gateway-vpce"
  })
}

# Bedrock Interface Endpoint 専用セキュリティグループ（enable_private_endpoints = true 時のみ作成）
resource "aws_security_group" "bedrock_endpoint" {
  count = var.enable_private_endpoints ? 1 : 0

  name        = "${local.name_prefix}-bedrock-vpce-sg"
  description = "VPC 内からの HTTPS 通信のみを Bedrock Interface Endpoint へ許可するセキュリティグループ"
  vpc_id      = aws_vpc.this.id

  ingress {
    description = "VPC CIDR からの HTTPS 通信を許可"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [aws_vpc.this.cidr_block]
  }

  egress {
    description = "VPC 内への応答トラフィックのみ許可"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [aws_vpc.this.cidr_block]
  }

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-bedrock-vpce-sg"
  })
}

# 有料の Bedrock Runtime Interface VPC Endpoint（FinOps 方針に基づき変数フラグで切替制御）
resource "aws_vpc_endpoint" "bedrock_runtime" {
  count = var.enable_private_endpoints ? 1 : 0

  vpc_id              = aws_vpc.this.id
  service_name        = "com.amazonaws.${data.aws_region.current.name}.bedrock-runtime"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = aws_subnet.private[*].id
  security_group_ids  = [aws_security_group.bedrock_endpoint[0].id]
  private_dns_enabled = true

  tags = merge(local.common_tags, {
    Name = "${local.name_prefix}-bedrock-runtime-vpce"
  })
}
