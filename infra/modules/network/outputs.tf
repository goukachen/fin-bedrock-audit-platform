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

output "dynamodb_gateway_endpoint_id" {
  description = "作成された無料 DynamoDB Gateway VPC Endpoint の ID"
  value       = aws_vpc_endpoint.dynamodb.id
}

output "gateway_endpoint_prefix_list_ids" {
  description = "Gateway Endpoint（S3・DynamoDB）のマネージドプレフィックスリスト ID 一覧（Lambda セキュリティグループの送信先限定用）"
  value       = [aws_vpc_endpoint.s3.prefix_list_id, aws_vpc_endpoint.dynamodb.prefix_list_id]
}

output "interface_endpoint_ids" {
  description = "Interface VPC Endpoint ID のマップ（サービス名 => ID、無効時は空マップ）"
  value       = { for k, v in aws_vpc_endpoint.interface : k => v.id }
}

output "interface_endpoint_security_group_id" {
  description = "Interface Endpoint 共通セキュリティグループの ID（無効時は null）"
  value       = var.enable_private_endpoints ? aws_security_group.interface_endpoints[0].id : null
}
