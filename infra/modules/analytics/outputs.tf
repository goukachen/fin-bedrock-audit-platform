output "glue_database_name" {
  description = "金融取引監査レイクハウスの Glue データベース名（dbt-athena の schema 指定用）"
  value       = aws_glue_catalog_database.lakehouse.name
}

output "glue_database_arn" {
  description = "Glue データベース ARN（最小権限 IAM ポリシーでの参照用）"
  value       = aws_glue_catalog_database.lakehouse.arn
}

output "transactions_table_name" {
  description = "検証済み取引 Parquet の Glue テーブル名"
  value       = aws_glue_catalog_table.transactions.name
}

output "transactions_table_arn" {
  description = "検証済み取引 Parquet の Glue テーブル ARN（最小権限 IAM ポリシーでの参照用）"
  value       = aws_glue_catalog_table.transactions.arn
}

output "athena_workgroup_name" {
  description = "スキャン量上限付き Athena ワークグループ名"
  value       = aws_athena_workgroup.this.name
}

output "athena_workgroup_arn" {
  description = "Athena ワークグループ ARN（最小権限 IAM ポリシーでの参照用）"
  value       = aws_athena_workgroup.this.arn
}

output "athena_results_bucket_id" {
  description = "Athena クエリ結果専用 S3 バケット名"
  value       = aws_s3_bucket.athena_results.id
}

output "athena_results_bucket_arn" {
  description = "Athena クエリ結果専用 S3 バケット ARN"
  value       = aws_s3_bucket.athena_results.arn
}

output "bytes_scanned_cutoff_per_query" {
  description = "Athena の 1 クエリあたりスキャン量上限（バイト）"
  value       = aws_athena_workgroup.this.configuration[0].bytes_scanned_cutoff_per_query
}
