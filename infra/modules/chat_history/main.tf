locals {
  table_name = "${var.project_name}-${var.environment}-chat-history"

  common_tags = merge(
    {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Module      = "chat_history"
    },
    var.tags
  )
}

# マルチユーザー会話履歴テーブル
# - pk = USER#{user_id}#SESSION#{session_id}：パーティションキーに認証済み user_id を必ず含め、利用者間のデータ混在（IDOR）を防止
# - sk = MSG#{ISO8601 タイムスタンプ}：同一セッション内のメッセージを時系列で取得
# - user_id はサーバー側の JWT 認証コンテキストからのみ抽出し、リクエストボディの値は採用しない（アプリケーション層で実装）
# Trivy AWS-0024（PITR 未有効）は dev 環境の意図的な例外：会話履歴は TTL（既定 30 日、message_retention_days で設定）で自動削除される一時データであり、
# PITR の継続課金を避けるため enable_pitr 変数で制御する（本番相当の環境で復旧要件があれば true を指定）
#trivy:ignore:AWS-0024
resource "aws_dynamodb_table" "chat_history" {
  name = local.table_name

  # 従量課金（オンデマンド）によりアイドル時の固定費をゼロ化
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"
  table_class  = "STANDARD"

  deletion_protection_enabled = var.enable_deletion_protection

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  # 期限切れメッセージを無料の TTL 削除で自動消去（書き込み時に 30 日後のエポック秒を設定）
  # 注記：属性名 ttl は DynamoDB の予約語のため、式で参照する場合は ExpressionAttributeNames を使用すること
  ttl {
    attribute_name = var.ttl_attribute_name
    enabled        = true
  }

  # PITR は継続課金が発生するため変数で制御（dev 環境は無効）
  point_in_time_recovery {
    enabled = var.enable_pitr
  }

  # server_side_encryption ブロックは意図的に省略し、追加料金のない AWS 所有キーによる既定の保管時暗号化を適用
  # （kms_key_arn 指定や AWS マネージドキー利用時に発生する KMS リクエスト料金を回避）

  tags = merge(local.common_tags, {
    Name = local.table_name
  })
}
