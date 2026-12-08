output "bucket_ids" {
  description = "全 3層（raw / processed / quarantine）S3 バケット名のマップ"
  value       = { for k, v in aws_s3_bucket.layers : k => v.id }
}

output "bucket_arns" {
  description = "全 3層（raw / processed / quarantine）S3 バケット ARN のマップ"
  value       = { for k, v in aws_s3_bucket.layers : k => v.arn }
}

output "raw_bucket_id" {
  description = "取込元データ格納用（raw）S3 バケット名"
  value       = aws_s3_bucket.layers["raw"].id
}

output "raw_bucket_arn" {
  description = "取込元データ格納用（raw）S3 バケット ARN"
  value       = aws_s3_bucket.layers["raw"].arn
}

output "processed_bucket_id" {
  description = "検証済 Parquet データ格納用（processed）S3 バケット名"
  value       = aws_s3_bucket.layers["processed"].id
}

output "processed_bucket_arn" {
  description = "検証済 Parquet データ格納用（processed）S3 バケット ARN"
  value       = aws_s3_bucket.layers["processed"].arn
}

output "quarantine_bucket_id" {
  description = "異常データ隔離用（quarantine）S3 バケット名"
  value       = aws_s3_bucket.layers["quarantine"].id
}

output "quarantine_bucket_arn" {
  description = "異常データ隔離用（quarantine）S3 バケット ARN"
  value       = aws_s3_bucket.layers["quarantine"].arn
}
