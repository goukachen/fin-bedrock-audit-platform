# クロスリージョン推論プロファイルの実体（ARN・ルーティング先の基盤モデル ARN 一覧）を動的取得
# リージョン・アカウント ID をハードコードせず、AWS 側のルーティング先変更にも追従する
data "aws_bedrock_inference_profile" "default" {
  inference_profile_id = var.default_model_id
}

locals {
  # Guardrail 名は英数字・ハイフン・アンダースコアのみ許可されるため既存命名規則をそのまま利用
  guardrail_name = "${var.project_name}-${var.environment}-audit-guardrail"

  # 推論プロファイル経由の呼び出しには、プロファイル自体とルーティング先全リージョンの基盤モデル双方への権限が必要
  inference_profile_arn = data.aws_bedrock_inference_profile.default.inference_profile_arn
  foundation_model_arns = sort([for m in data.aws_bedrock_inference_profile.default.models : m.model_arn])

  # 有害コンテンツフィルター対象カテゴリ（PROMPT_ATTACK は入力専用のため別定義）
  content_filter_types = toset(["HATE", "INSULTS", "SEXUAL", "VIOLENCE", "MISCONDUCT"])

  common_tags = merge(
    {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Module      = "bedrock"
    },
    var.tags
  )
}

# 金融監査向け Bedrock Guardrail（PII マスキング・高機密情報遮断・プロンプトインジェクション防御を強制適用）
# 料金は評価したテキスト量に応じた従量課金のみで、待機中の固定費は発生しない
resource "aws_bedrock_guardrail" "audit" {
  name                      = local.guardrail_name
  description               = "金融取引監査用ガードレール（PII 保護およびプロンプトインジェクション防御）"
  blocked_input_messaging   = var.blocked_input_message
  blocked_outputs_messaging = var.blocked_output_message

  content_policy_config {
    # プロンプトインジェクション・脱獄攻撃の検知（AWS 仕様により出力側強度は NONE 固定）
    filters_config {
      type            = "PROMPT_ATTACK"
      input_strength  = var.prompt_attack_filter_strength
      output_strength = "NONE"
    }

    # 有害コンテンツの入出力双方向フィルター
    dynamic "filters_config" {
      for_each = local.content_filter_types

      content {
        type            = filters_config.value
        input_strength  = var.content_filter_strength
        output_strength = var.content_filter_strength
      }
    }
  }

  sensitive_information_policy_config {
    # 氏名・電話番号などの一般 PII はプレースホルダーへ置換（ANONYMIZE）して処理を継続
    dynamic "pii_entities_config" {
      for_each = toset(var.pii_anonymize_entity_types)

      content {
        type   = pii_entities_config.value
        action = "ANONYMIZE"
      }
    }

    # カード番号・認証情報などの高機密 PII は検知時点でリクエストごと遮断（BLOCK）
    dynamic "pii_entities_config" {
      for_each = toset(var.pii_block_entity_types)

      content {
        type   = pii_entities_config.value
        action = "BLOCK"
      }
    }

    # 標準 PII 種別で検知漏れが想定される国内形式の携帯電話番号を正規表現で補完
    # 日本語本文に数字が直接隣接する表記（例: 電話090-…）でも検知できるよう、単語境界 \b は使用しない
    regexes_config {
      name        = "jp-mobile-phone-number"
      description = "国内携帯電話番号（070/080/090 から始まる 11 桁、ハイフン有無を許容）"
      pattern     = "0[789]0-?[0-9]{4}-?[0-9]{4}"
      action      = "ANONYMIZE"
    }

    # 個人番号（マイナンバー）は法令上の特定個人情報のため遮断
    # 口座番号など正当な 12 桁数値の誤遮断を避けるため、4-4-4 のハイフン区切り表記に限定して検知
    regexes_config {
      name        = "jp-individual-number"
      description = "マイナンバー形式（4 桁ずつハイフンで区切られた 12 桁の数字列）"
      pattern     = "[0-9]{4}-[0-9]{4}-[0-9]{4}"
      action      = "BLOCK"
    }
  }

  tags = merge(local.common_tags, {
    Name = local.guardrail_name
  })
}

# 推論呼び出し時に参照する Guardrail の固定バージョン（DRAFT の意図しない変更が本番挙動へ波及することを防止）
resource "aws_bedrock_guardrail_version" "audit" {
  guardrail_arn = aws_bedrock_guardrail.audit.guardrail_arn
  description   = "Terraform 管理下の監査用ガードレール固定バージョン"
}
