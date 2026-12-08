output "vpc_id" {
  description = "作成された VPC の ID"
  value       = aws_vpc.this.id
}

output "vpc_cidr_block" {
  description = "作成された VPC の CIDR ブロック"
  value       = aws_vpc.this.cidr_block
}

output "private_subnet_ids" {
  description = "作成されたプライベートサブネット ID の一覧"
  value       = aws_subnet.private[*].id
}

output "private_route_table_id" {
  description = "プライベートサブネット用ルートテーブルの ID"
  value       = aws_route_table.private.id
}

output "s3_gateway_endpoint_id" {
  description = "作成された無料 S3 Gateway VPC Endpoint の ID"
  value       = aws_vpc_endpoint.s3.id
}

output "bedrock_interface_endpoint_id" {
  description = "Bedrock Runtime Interface VPC Endpoint の ID（無効時は null）"
  value       = var.enable_private_endpoints ? aws_vpc_endpoint.bedrock_runtime[0].id : null
}

output "bedrock_endpoint_security_group_id" {
  description = "Bedrock Interface Endpoint 用セキュリティグループの ID（無効時は null）"
  value       = var.enable_private_endpoints ? aws_security_group.bedrock_endpoint[0].id : null
}
