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

output "quarantine_table_name" {
  description = "隔離 CSV の Glue テーブル名"
  value       = aws_glue_catalog_table.quarantine.name
}

output "raw_transactions_table_name" {
  description = "取込元取引 CSV（件数突合用）の Glue テーブル名"
  value       = aws_glue_catalog_table.raw_transactions.name
}

output "dbt_database_prefix" {
  description = "dbt-athena の出力先 Glue データベース名の接頭辞（<接頭辞>_<層名> 形式、profiles.yml の schema に対応）"
  value       = local.dbt_database_prefix
}

output "dbt_database_names" {
  description = "dbt-athena の層名と出力先 Glue データベース名の対応"
  value       = { for layer, db in aws_glue_catalog_database.dbt : layer => db.name }
}

output "dbt_s3_data_dir" {
  description = "dbt-athena のテーブルデータ出力先 S3 URI（profiles.yml の s3_data_dir に対応）"
  value       = "s3://${aws_s3_bucket.athena_results.id}/${local.dbt_data_prefix}"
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
