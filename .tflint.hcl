# TFLint 設定（CI の iac-scan ジョブで使用）
# Terraform 言語の推奨ルールに加え、AWS プロバイダー固有の検査（不正なインスタンスタイプ・
# リージョン非対応の値など）を有効化する。
config {
  # モジュール呼び出し先（infra/modules 配下）も検査対象に含める
  call_module_type = "local"
}

plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

plugin "aws" {
  enabled = true
  version = "0.50.0"
  source  = "github.com/terraform-linters/tflint-ruleset-aws"
}
