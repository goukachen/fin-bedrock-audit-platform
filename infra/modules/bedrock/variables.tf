variable "project_name" {
  description = "Guardrail の命名および共通タグに使用するプロジェクト名"
  type        = string
}

variable "environment" {
  description = "デプロイ先環境名（例: dev, stg, prod）"
  type        = string
}

variable "default_model_id" {
  description = "監査推論に使用する既定の Bedrock 推論プロファイル ID（FinOps 規約により低単価軽量モデルのみ許可。jp. 接頭辞は推論を日本国内リージョンに限定し、apac. 接頭辞は日本国外の APAC リージョンへルーティングされる場合がある）"
  type        = string
  default     = "jp.anthropic.claude-haiku-4-5-20251001-v1:0"

  # jp.anthropic.claude-haiku-5-5 は切替候補として許可しているが、当該アカウントでは新しいモデルに対する
  # アカウント単位の提供制限が解除されるまで、Converse の実行時に AccessDeniedException となる
  validation {
    condition = contains([
      "jp.anthropic.claude-haiku-4-5-20251001-v1:0",
      "jp.anthropic.claude-haiku-5-5",
      "apac.amazon.nova-lite-v1:0",
    ], var.default_model_id)
    error_message = "default_model_id は jp.anthropic.claude-haiku-4-5-20251001-v1:0、jp.anthropic.claude-haiku-5-5、apac.amazon.nova-lite-v1:0 のいずれかを指定してください。"
  }
}

variable "prompt_attack_filter_strength" {
  description = "プロンプトインジェクション（PROMPT_ATTACK）フィルターの入力側検知強度（無効化防止のため MEDIUM 以上のみ許可）"
  type        = string
  default     = "HIGH"

  validation {
    condition     = contains(["MEDIUM", "HIGH"], var.prompt_attack_filter_strength)
    error_message = "prompt_attack_filter_strength は MEDIUM または HIGH を指定してください。"
  }
}

variable "content_filter_strength" {
  description = "有害コンテンツ（ヘイト・侮辱・性的・暴力・不正行為）フィルターの入出力検知強度"
  type        = string
  default     = "MEDIUM"

  validation {
    condition     = contains(["LOW", "MEDIUM", "HIGH"], var.content_filter_strength)
    error_message = "content_filter_strength は LOW / MEDIUM / HIGH のいずれかを指定してください。"
  }
}

variable "misconduct_input_filter_strength" {
  description = "不正行為（MISCONDUCT）フィルターの入力側検知強度（AML・不正調査に関する正当な質問の誤遮断を避けるため既定は LOW。犯罪手口の指南は拒否トピックで遮断）"
  type        = string
  default     = "LOW"

  validation {
    condition     = contains(["LOW", "MEDIUM", "HIGH"], var.misconduct_input_filter_strength)
    error_message = "misconduct_input_filter_strength は無効化防止のため LOW / MEDIUM / HIGH のいずれかを指定してください。"
  }
}

variable "pii_anonymize_entity_types" {
  description = "検知時にマスキング（ANONYMIZE）する PII エンティティ種別の一覧"
  type        = list(string)
  default = [
    "NAME",
    "PHONE",
    "EMAIL",
    "ADDRESS",
  ]

  validation {
    condition     = length(var.pii_anonymize_entity_types) > 0
    error_message = "PII マスキングを無効化しないため、pii_anonymize_entity_types には 1 件以上を指定してください。"
  }
}

variable "pii_block_entity_types" {
  description = "検知時にリクエスト自体を遮断（BLOCK）する高機密 PII エンティティ種別の一覧"
  type        = list(string)
  default = [
    "CREDIT_DEBIT_CARD_NUMBER",
    "CREDIT_DEBIT_CARD_CVV",
    "CREDIT_DEBIT_CARD_EXPIRY",
    "PIN",
    "PASSWORD",
    "AWS_ACCESS_KEY",
    "AWS_SECRET_KEY",
  ]

  validation {
    condition     = length(var.pii_block_entity_types) > 0
    error_message = "高機密情報の遮断を無効化しないため、pii_block_entity_types には 1 件以上を指定してください。"
  }
}

variable "blocked_input_message" {
  description = "入力プロンプトが Guardrail により遮断された際に利用者へ返却する日本語メッセージ"
  type        = string
  default     = "申し訳ございません。入力内容にセキュリティポリシー違反（機密情報の含有または不正な指示の疑い）が検知されたため、処理を中止しました。内容をご確認のうえ、再度お試しください。"
}

variable "blocked_output_message" {
  description = "モデル応答が Guardrail により遮断された際に利用者へ返却する日本語メッセージ"
  type        = string
  default     = "申し訳ございません。生成された回答にコンプライアンス上の問題が検知されたため、表示を差し止めました。担当部署までお問い合わせください。"
}

variable "tags" {
  description = "全 Bedrock 関連リソースへ付与する追加共通タグ"
  type        = map(string)
  default     = {}
}

variable "guardrail_profile_id" {
  description = "Standard 階層の Guardrail が利用するクロスリージョン Guardrail プロファイル ID（東京リージョンから利用可能なのは APAC プロファイルのみ）"
  type        = string
  default     = "apac.guardrail.v1:0"

  validation {
    condition     = contains(["apac.guardrail.v1:0"], var.guardrail_profile_id)
    error_message = "guardrail_profile_id は apac.guardrail.v1:0 を指定してください。"
  }
}

# AWS 側で APAC プロファイルの宛先リージョンが追加された場合、ApplyGuardrail が断続的に拒否される可能性があるため、
# 定期的に公式ドキュメント「Supported Regions for cross-Region guardrail inference」の表と突合すること
variable "guardrail_profile_destination_regions" {
  description = "Guardrail プロファイルのルーティング先リージョン一覧（AWS 公式ドキュメント記載の ap-northeast-1 ソース時の宛先。bedrock:ApplyGuardrail の許可対象 ARN 生成に使用）"
  type        = list(string)
  default = [
    "ap-northeast-1",
    "ap-northeast-2",
    "ap-northeast-3",
    "ap-south-1",
    "ap-southeast-1",
    "ap-southeast-2",
  ]

  validation {
    condition     = length(var.guardrail_profile_destination_regions) > 0
    error_message = "guardrail_profile_destination_regions には 1 件以上を指定してください。"
  }
}
