# パラメータシート：金融取引データ統合・AWS Bedrock コンプライアンス監査基盤

| 項目 | 内容 |
| :--- | :--- |
| 対象環境 | dev（AWS 東京リージョン `ap-northeast-1`） |
| 対象範囲 | Terraform 変数（ルートモジュール・各モジュール）、Lambda 環境変数、アプリケーション固定値、dbt 変数、CI 設定 |
| 出典 | `infra/envs/dev/*.tf`、`infra/modules/*/variables.tf`、`src/`、`dbt_project/dbt_project.yml`、`.github/workflows/*.yml` |
| 関連文書 | [`basic_design.md`](basic_design.md)、[`README.md`](../README.md) |

## 凡例・記載ルール

- **既定値**：`variables.tf` の `default`。「（必須）」は既定値がなく呼び出し側での指定が必要な変数を示す。
- **dev 設定値**：`infra/envs/dev/main.tf` からモジュールへ渡している値。ルート変数経由の場合は括弧内にルート変数名を併記する。「既定値」はモジュールの既定値をそのまま使用していることを示す。`module.*` は他モジュールの出力参照を示す。
- **※入力値検証あり**：`validation` ブロックにより、FinOps・セキュリティ方針に反する値を `terraform plan` 時点で拒否する変数。
- AWS アカウント ID は `<AWS_ACCOUNT_ID>` とマスキングして表記する。実際の `terraform.tfvars`（Git 管理対象外）の内容は本書に転記しない。
- 本書は Terraform ソースから機械的に抽出した値を基に作成している。値を変更した場合は本書も更新すること。

---

## 1. ルートモジュール変数（`infra/envs/dev/variables.tf`）

`terraform.tfvars.example` を `terraform.tfvars` にコピーして値を上書きする。

| 変数名 | 型 | 既定値 | `terraform.tfvars.example` の値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | `"fin-bedrock-audit"` | `"fin-bedrock-audit"` | dev 環境リソースに付与するプロジェクト名 |
| `environment` | `string` | `"dev"` | `"dev"` | 環境識別子（本ルートモジュールは dev 専用） |
| `aws_region` | `string` | `"ap-northeast-1"` | `"ap-northeast-1"` | デプロイ対象の AWS リージョン（既定値は東京リージョン） |
| `vpc_cidr` | `string` | `"10.0.0.0/16"` | （記載なし・既定値） | dev 環境 VPC に割り当てる IPv4 CIDR ブロック |
| `availability_zones` | `list(string)` | `["ap-northeast-1a", "ap-northeast-1c"]` | （記載なし・既定値） | プライベートサブネットを配置するアベイラビリティゾーン一覧 |
| `private_subnet_cidrs` | `list(string)` | `["10.0.1.0/24", "10.0.2.0/24"]` | （記載なし・既定値） | プライベートサブネットの IPv4 CIDR ブロック一覧 |
| `enable_private_endpoints` | `bool` | `false` | `false` | 有料の Interface Endpoint（Bedrock Runtime・SNS・Athena の 3 サービス、1 AZ 配置）を有効化するフラグ（既定値 false、Bedrock 連携のデモ実施時のみ一時的に true とし終了後に false へ戻す） |
| `bedrock_model_id` | `string` | `"jp.anthropic.claude-haiku-4-5-20251001-v1:0"` | `"jp.anthropic.claude-haiku-4-5-20251001-v1:0"` | 会話 API が使用する低単価 Bedrock 推論プロファイル ID（当該アカウントでは Claude Haiku 5.5 が利用不可のため、国内推論の jp.anthropic.claude-haiku-4-5-20251001-v1:0 を既定とする） |
| `enable_password_auth_flow` | `bool` | `true` | `true` | AWS CLI での動作検証用に Cognito の USER_PASSWORD_AUTH フローを許可するフラグ（dev 環境のみ true） |
| `validator_layer_arns` | `list(string)` | `[]` | `[]` | 検証 Lambda に付与するレイヤー ARN 一覧（pyarrow を含む arm64 版 AWS SDK for pandas マネージドレイヤー ARN を terraform.tfvars で指定） |
| `monthly_budget_limit_usd` | `string` | `"1.00"` | `"1.00"` | dev 環境の月額予算アラート上限（USD） |
| `alert_email_addresses` | `list(string)` | `[]` | `[]` | 予算超過・異常通知を受け取るメールアドレス一覧（未指定時は SNS トピックのみ） |
| `force_destroy_buckets` | `bool` | `true` | `true` | dev 環境で terraform destroy 時に S3 バケット内オブジェクトを自動削除するフラグ |
| `audit_log_retention_days` | `number` | `30` | `30` | 監査ログ（監査イベント・CloudTrail ログ）の保持日数 |
| `enable_cloudtrail` | `bool` | `true` | `true` | raw・quarantine・会話履歴・監査イベントへの直接アクセスを記録する CloudTrail 証跡を作成するフラグ |
| `existing_management_trail_bucket` | `string` | `""` | `""` | 管理イベントを記録する既存の CloudTrail 証跡の配信先バケット名（アカウントに既存の証跡がある場合は、管理イベントの重複課金を避けるため terraform.tfvars で必ず指定する） |
### 1.1 運用時に変更する変数

| 変数名 | 通常時 | 変更する場面 | 注意事項 |
| :--- | :--- | :--- | :--- |
| `enable_private_endpoints` | `false` | 会話 API のデモ・実機検証時のみ `true` | 時間課金（3 サービス × 1 AZ で約 $0.042／時）のため検証後は直ちに `false` で apply する。作成直後 1〜2 分は接続タイムアウトとなる場合がある |
| `bedrock_model_id` | `"jp.anthropic.claude-haiku-4-5-20251001-v1:0"` | Claude Haiku 5.5 が利用可能になった場合に `"jp.anthropic.claude-haiku-5-5"` | 許可モデルは bedrock モジュールの validation で限定。IAM の修正は不要 |
| `validator_layer_arns` | `[]` | 検証 Lambda を実機で動かす場合 | 東京リージョン arm64 版 AWS SDK for pandas マネージドレイヤーの ARN（`arn:aws:lambda:ap-northeast-1:<AWS_ACCOUNT_ID>:layer:AWSSDKPandas-Python312-Arm64:<バージョン>` 形式）を AWS 公式ドキュメントから転記する。未指定の間は S3 イベント通知を作成しない |
| `existing_management_trail_bucket` | `""` | アカウントに管理イベントを記録する証跡が既にある場合は、その配信先バケット名 | 未指定のまま適用すると管理イベントが二重に記録され、2 本目として課金される。バケット名はアカウント ID を含むことがあるためコミットしない |
| `alert_email_addresses` | `[]` | アラートをメールで受信する場合 | 実在のメールアドレスはリポジトリにコミットしない。購読は受信者の確認操作で有効になる |
| `force_destroy_buckets` | `true` | 削除時にデータを保護したい場合は `false` | `false` の場合、オブジェクトが残るバケットの削除に失敗する（[削除手順](basic_design.md#95-削除terraform-destroy手順) を参照） |

---

## 2. モジュール別パラメータ（`infra/modules/*/variables.tf`）

### 2.1 network（ネットワーク）

| 変数名 | 型 | 既定値 | dev 設定値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | （必須） | `"fin-bedrock-audit"`（`project_name`） | リソース命名および共通タグに使用するプロジェクト名 |
| `environment` | `string` | （必須） | `"dev"`（`environment`） | デプロイ先環境名（例: dev, stg, prod） |
| `vpc_cidr` | `string` | `"10.0.0.0/16"` | `"10.0.0.0/16"`（`vpc_cidr`） | VPC に割り当てる IPv4 CIDR ブロック |
| `availability_zones` | `list(string)` | （必須） | `["ap-northeast-1a", "ap-northeast-1c"]`（`availability_zones`） | プライベートサブネットを配置するアベイラビリティゾーンの一覧 |
| `private_subnet_cidrs` | `list(string)` | （必須） | `["10.0.1.0/24", "10.0.2.0/24"]`（`private_subnet_cidrs`） | プライベートサブネットに割り当てる IPv4 CIDR ブロックの一覧（availability_zones と同数） ※入力値検証あり |
| `enable_private_endpoints` | `bool` | `false` | `false`（`enable_private_endpoints`） | 有料の Interface VPC Endpoint（AWS PrivateLink：Bedrock Runtime・SNS・Athena）を有効化するフラグ（dev 環境ではコスト最適化のため false を既定値とし、デモ実施時のみ true とする） |
| `interface_endpoint_services` | `list(string)` | `["bedrock-runtime", "sns", "athena"]` | `["bedrock-runtime", "sns", "athena"]` | Interface VPC Endpoint を作成する AWS サービス名の一覧（com.amazonaws.<region>. 以降の部分） ※入力値検証あり |
| `interface_endpoint_az_count` | `number` | `1` | `1` | Interface VPC Endpoint を配置する AZ 数（時間課金は AZ 単位のため dev 環境は 1 AZ を既定値とする） ※入力値検証あり |
| `tags` | `map(string)` | `{}` | 既定値 | 全ネットワークリソースへ付与する追加共通タグ |

### 2.2 storage（S3 3層バケット）

| 変数名 | 型 | 既定値 | dev 設定値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | （必須） | `"fin-bedrock-audit"`（`project_name`） | バケット命名および共通タグに使用するプロジェクト名 |
| `environment` | `string` | （必須） | `"dev"`（`environment`） | デプロイ先環境名（例: dev, stg, prod） |
| `force_destroy` | `bool` | `false` | `true`（`force_destroy_buckets`） | バケット削除時にオブジェクトが残存していても強制削除を許可するフラグ（本番環境では false を推奨） |
| `enable_versioning` | `bool` | `false` | `false` | S3 バージョニングを有効化するフラグ（dev 環境のニアゼロコスト運用のため既定値は false） |
| `lifecycle_expiration_days` | `number` | `30` | `30` | コスト制御のためオブジェクトを自動削除する保持日数 ※入力値検証あり |
| `tags` | `map(string)` | `{}` | 既定値 | 全ストレージリソースへ付与する追加共通タグ |

### 2.3 monitoring（監視・予算・ログ）

| 変数名 | 型 | 既定値 | dev 設定値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | （必須） | `"fin-bedrock-audit"`（`project_name`） | 監視・予算リソースの命名および共通タグに使用するプロジェクト名 |
| `environment` | `string` | （必須） | `"dev"`（`environment`） | デプロイ先環境名（例: dev, stg, prod） |
| `monthly_budget_limit_usd` | `string` | `"1.00"` | `"1.00"`（`monthly_budget_limit_usd`） | AWS Budgets の月額上限金額（USD・既定値は FinOps 規約に基づき 1.00） ※入力値検証あり |
| `budget_alert_threshold_percent` | `number` | `80` | `80` | 予算アラートを発火させる使用率しきい値（%・実績および予測の両方に適用） ※入力値検証あり |
| `alert_email_addresses` | `list(string)` | `[]` | `[]`（`alert_email_addresses`） | 予算超過・コンプライアンス異常通知を受信するメールアドレス一覧（任意） |
| `log_retention_in_days` | `number` | `3` | `3` | CloudWatch Logs の保持日数（FinOps 規約により既定値は 3 日） ※入力値検証あり |
| `log_group_names` | `list(string)` | `[]` | ルートモジュールの local 値 | 保持期間 3 日を強制適用して作成する CloudWatch Log Group 名の一覧 |
| `tags` | `map(string)` | `{}` | 既定値 | 全監視リソースへ付与する追加共通タグ |

### 2.4 bedrock（Bedrock Guardrails）

| 変数名 | 型 | 既定値 | dev 設定値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | （必須） | `"fin-bedrock-audit"`（`project_name`） | Guardrail の命名および共通タグに使用するプロジェクト名 |
| `environment` | `string` | （必須） | `"dev"`（`environment`） | デプロイ先環境名（例: dev, stg, prod） |
| `default_model_id` | `string` | `"jp.anthropic.claude-haiku-4-5-20251001-v1:0"` | `"jp.anthropic.claude-haiku-4-5-20251001-v1:0"`（`bedrock_model_id`） | 監査推論に使用する既定の Bedrock 推論プロファイル ID（FinOps 規約により低単価軽量モデルのみ許可。jp. 接頭辞は推論を日本国内リージョンに限定し、apac. 接頭辞は日本国外の APAC リージョンへルーティングされる場合がある） ※入力値検証あり |
| `prompt_attack_filter_strength` | `string` | `"HIGH"` | 既定値 | プロンプトインジェクション（PROMPT_ATTACK）フィルターの入力側検知強度（無効化防止のため MEDIUM 以上のみ許可） ※入力値検証あり |
| `content_filter_strength` | `string` | `"MEDIUM"` | 既定値 | 有害コンテンツ（ヘイト・侮辱・性的・暴力・不正行為）フィルターの入出力検知強度 ※入力値検証あり |
| `misconduct_input_filter_strength` | `string` | `"LOW"` | 既定値 | 不正行為（MISCONDUCT）フィルターの入力側検知強度（AML・不正調査に関する正当な質問の誤遮断を避けるため既定は LOW。犯罪手口の指南は拒否トピックで遮断） ※入力値検証あり |
| `pii_anonymize_entity_types` | `list(string)` | `["NAME", "PHONE", "EMAIL", "ADDRESS"]` | 既定値 | 検知時にマスキング（ANONYMIZE）する PII エンティティ種別の一覧 ※入力値検証あり |
| `pii_block_entity_types` | `list(string)` | `["CREDIT_DEBIT_CARD_NUMBER", "CREDIT_DEBIT_CARD_CVV", "CREDIT_DEBIT_CARD_EXPIRY", "PIN", "PASSWORD", "AWS_ACCESS_KEY", "AWS_SECRET_KEY"]` | 既定値 | 検知時にリクエスト自体を遮断（BLOCK）する高機密 PII エンティティ種別の一覧 ※入力値検証あり |
| `blocked_input_message` | `string` | `"申し訳ございません。入力内容にセキュリティポリシー違反（機密情報の含有または不正な指示の疑い）が検知されたため、処理を中止しました。内容をご確認のうえ、再度お試しください。"` | 既定値 | 入力プロンプトが Guardrail により遮断された際に利用者へ返却する日本語メッセージ |
| `blocked_output_message` | `string` | `"申し訳ございません。生成された回答にコンプライアンス上の問題が検知されたため、表示を差し止めました。担当部署までお問い合わせください。"` | 既定値 | モデル応答が Guardrail により遮断された際に利用者へ返却する日本語メッセージ |
| `tags` | `map(string)` | `{}` | 既定値 | 全 Bedrock 関連リソースへ付与する追加共通タグ |
| `guardrail_profile_id` | `string` | `"apac.guardrail.v1:0"` | 既定値 | Standard 階層の Guardrail が利用するクロスリージョン Guardrail プロファイル ID（東京リージョンから利用可能なのは APAC プロファイルのみ） ※入力値検証あり |
| `guardrail_profile_destination_regions` | `list(string)` | `["ap-northeast-1", "ap-northeast-2", "ap-northeast-3", "ap-south-1", "ap-southeast-1", "ap-southeast-2"]` | 既定値 | Guardrail プロファイルのルーティング先リージョン一覧（AWS 公式ドキュメント記載の ap-northeast-1 ソース時の宛先。bedrock:ApplyGuardrail の許可対象 ARN 生成に使用） ※入力値検証あり |

### 2.5 analytics（Glue・Athena）

| 変数名 | 型 | 既定値 | dev 設定値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | （必須） | `"fin-bedrock-audit"`（`project_name`） | Glue・Athena リソースの命名および共通タグに使用するプロジェクト名 |
| `environment` | `string` | （必須） | `"dev"`（`environment`） | デプロイ先環境名（例: dev, stg, prod） |
| `processed_bucket_id` | `string` | （必須） | `module.storage.processed_bucket_id` | 検証済 Parquet が格納される processed S3 バケット名（storage モジュールの出力を指定） |
| `raw_bucket_id` | `string` | （必須） | `module.storage.raw_bucket_id` | 取込元 CSV が格納される raw S3 バケット名（件数突合用の Glue テーブルの参照先） |
| `quarantine_bucket_id` | `string` | （必須） | `module.storage.quarantine_bucket_id` | 隔離 CSV が格納される quarantine S3 バケット名 |
| `quarantine_prefix` | `string` | `"quarantine"` | 既定値 | quarantine バケット内の隔離 CSV 格納プレフィックス（検証 Lambda の出力キー quarantine/dt=YYYY-MM-DD/ に対応） |
| `transactions_prefix` | `string` | `"transactions"` | 既定値 | processed バケット内の取引 Parquet 格納プレフィックス（Phase 2 Lambda の出力キー transactions/dt=YYYY-MM-DD/ に対応） |
| `partition_projection_start_date` | `string` | `"2024-01-01"` | 既定値 | dt パーティション射影の開始日（yyyy-MM-dd 形式、終了日は UTC 基準の翌日） ※入力値検証あり |
| `bytes_scanned_cutoff_per_query` | `number` | `104857600` | 既定値 | Athena の 1 クエリあたりスキャン量上限（バイト、既定値 100 MiB・AWS 仕様上の下限は 10 MB） ※入力値検証あり |
| `query_results_expiration_days` | `number` | `7` | 既定値 | Athena クエリ結果を自動削除するまでの保持日数 ※入力値検証あり |
| `dbt_layer_names` | `list(string)` | `["staging", "marts", "audit_marts"]` | 既定値 | dbt-athena が出力先として使用する層名の一覧（層ごとに Glue データベース `<project>_<env>_<層名>` を作成） ※入力値検証あり |
| `dbt_data_expiration_days` | `number` | `30` | 既定値 | dbt-athena が作成するテーブルデータ（クエリ結果バケットの `dbt/` プレフィックス）を自動削除するまでの保持日数 ※入力値検証あり |
| `force_destroy` | `bool` | `false` | `true`（`force_destroy_buckets`） | terraform destroy 時にクエリ結果バケット内オブジェクトおよび Workgroup 内の保存済みクエリを強制削除するフラグ |
| `tags` | `map(string)` | `{}` | 既定値 | 全分析リソースへ付与する追加共通タグ |

### 2.6 chat_history（会話履歴 DynamoDB）

| 変数名 | 型 | 既定値 | dev 設定値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | （必須） | `"fin-bedrock-audit"`（`project_name`） | DynamoDB テーブルの命名および共通タグに使用するプロジェクト名 |
| `environment` | `string` | （必須） | `"dev"`（`environment`） | デプロイ先環境名（例: dev, stg, prod） |
| `ttl_attribute_name` | `string` | `"ttl"` | 既定値 | TTL 判定に使用する属性名（アプリケーション層が書き込み時に 30 日後の Unix エポック秒を設定） |
| `message_retention_days` | `number` | `30` | 既定値 | 会話履歴メッセージの保持日数（アプリケーション層の TTL 算出値、規約により 30 日固定） ※入力値検証あり |
| `enable_pitr` | `bool` | `false` | 既定値 | ポイントインタイムリカバリ（PITR）を有効化するフラグ（dev 環境ではコスト抑制のため既定値 false） |
| `enable_deletion_protection` | `bool` | `false` | 既定値 | テーブルの削除保護を有効化するフラグ（dev 環境では terraform destroy を妨げないよう既定値 false） |
| `tags` | `map(string)` | `{}` | 既定値 | 会話履歴テーブルへ付与する追加共通タグ |

### 2.7 auth（Cognito）

| 変数名 | 型 | 既定値 | dev 設定値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | （必須） | `"fin-bedrock-audit"`（`project_name`） | Cognito リソースの命名および共通タグに使用するプロジェクト名 |
| `environment` | `string` | （必須） | `"dev"`（`environment`） | デプロイ先環境名（例: dev, stg, prod） |
| `password_minimum_length` | `number` | `12` | 既定値 | パスワードの最小文字数（金融機関向けセキュリティ基準として 12 文字以上を強制） ※入力値検証あり |
| `enable_password_auth_flow` | `bool` | `false` | `true`（`enable_password_auth_flow`） | AWS CLI によるトークン取得検証用に USER_PASSWORD_AUTH フローを許可するフラグ（本番環境では false とし SRP 認証のみに限定） |
| `access_token_validity_minutes` | `number` | `60` | 既定値 | アクセストークン・ID トークンの有効期間（分） ※入力値検証あり |
| `refresh_token_validity_days` | `number` | `1` | 既定値 | リフレッシュトークンの有効期間（日） |
| `enable_deletion_protection` | `bool` | `false` | 既定値 | ユーザープールの削除保護を有効化するフラグ（dev 環境では terraform destroy を妨げないよう既定値 false） |
| `tags` | `map(string)` | `{}` | 既定値 | 全認証リソースへ付与する追加共通タグ |

### 2.8 compute（Lambda・IAM）

| 変数名 | 型 | 既定値 | dev 設定値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | （必須） | `"fin-bedrock-audit"`（`project_name`） | Lambda 関数・IAM ロールの命名および共通タグに使用するプロジェクト名 |
| `environment` | `string` | （必須） | `"dev"`（`environment`） | デプロイ先環境名（例: dev, stg, prod） |
| `source_dir` | `string` | （必須） | `"${path.root}/../../../src"` | Lambda デプロイパッケージとして ZIP 化する Python ソースディレクトリ（リポジトリの src/、tests/ は除外） |
| `runtime` | `string` | `"python3.12"` | 既定値 | Lambda の Python ランタイム |
| `architecture` | `string` | `"arm64"` | 既定値 | Lambda の CPU アーキテクチャ（x86_64 より単価の低い arm64 を既定値とする） ※入力値検証あり |
| `validator_layer_arns` | `list(string)` | `[]` | `[]`（`validator_layer_arns`） | 検証 Lambda に付与する Lambda レイヤー ARN 一覧（pyarrow を含む AWS SDK for pandas マネージドレイヤー等を architecture に合わせて指定） |
| `validator_memory_size` | `number` | `512` | 既定値 | 検証 Lambda のメモリサイズ（MB） |
| `validator_timeout` | `number` | `60` | 既定値 | 検証 Lambda のタイムアウト（秒） |
| `chat_memory_size` | `number` | `256` | 既定値 | 会話 API Lambda のメモリサイズ（MB） |
| `chat_timeout` | `number` | `29` | 既定値 | 会話 API Lambda のタイムアウト（秒、API Gateway HTTP API の統合タイムアウト上限 30 秒未満とする） ※入力値検証あり |
| `vpc_id` | `string` | （必須） | `module.network.vpc_id` | Lambda を配置する VPC の ID |
| `vpc_cidr_block` | `string` | （必須） | `module.network.vpc_cidr_block` | VPC の CIDR ブロック（Interface Endpoint 宛て HTTPS 通信の送信先限定用） |
| `subnet_ids` | `list(string)` | （必須） | `module.network.private_subnet_ids` | Lambda を配置するプライベートサブネット ID 一覧 |
| `gateway_prefix_list_ids` | `list(string)` | （必須） | `module.network.gateway_endpoint_prefix_list_ids` | S3・DynamoDB Gateway Endpoint のプレフィックスリスト ID 一覧（Lambda セキュリティグループの送信先限定用） |
| `raw_bucket_id` | `string` | （必須） | `module.storage.raw_bucket_id` | 取込元（raw）S3 バケット名（S3 イベント通知の設定対象） |
| `raw_bucket_arn` | `string` | （必須） | `module.storage.raw_bucket_arn` | 取込元（raw）S3 バケット ARN |
| `processed_bucket_id` | `string` | （必須） | `module.storage.processed_bucket_id` | 検証済 Parquet（processed）S3 バケット名 |
| `processed_bucket_arn` | `string` | （必須） | `module.storage.processed_bucket_arn` | 検証済 Parquet（processed）S3 バケット ARN |
| `quarantine_bucket_id` | `string` | （必須） | `module.storage.quarantine_bucket_id` | 異常隔離（quarantine）S3 バケット名 |
| `quarantine_bucket_arn` | `string` | （必須） | `module.storage.quarantine_bucket_arn` | 異常隔離（quarantine）S3 バケット ARN |
| `validator_trigger_prefix` | `string` | `"daily_transactions_"` | 既定値 | 検証 Lambda を起動する raw バケットのオブジェクトキー接頭辞（取引 CSV のみを対象とし監査メモ CSV は除外） |
| `chat_table_name` | `string` | （必須） | `module.chat_history.table_name` | マルチユーザー会話履歴 DynamoDB テーブル名 |
| `chat_table_arn` | `string` | （必須） | `module.chat_history.table_arn` | マルチユーザー会話履歴 DynamoDB テーブル ARN |
| `chat_ttl_attribute_name` | `string` | （必須） | `module.chat_history.ttl_attribute_name` | 会話履歴テーブルの TTL 属性名 |
| `chat_message_retention_days` | `number` | （必須） | `module.chat_history.message_retention_days` | 会話履歴メッセージの保持日数（TTL 算出用） |
| `bedrock_model_id` | `string` | （必須） | `module.bedrock.default_model_id` | 会話 API が呼び出す Bedrock 推論プロファイル ID（Converse API の modelId） |
| `bedrock_inference_profile_arn` | `string` | （必須） | `module.bedrock.inference_profile_arn` | 会話 API が呼び出す Bedrock 推論プロファイル ARN（bedrock:InvokeModel の対象限定） |
| `bedrock_foundation_model_arns` | `list(string)` | （必須） | `module.bedrock.foundation_model_arns` | 推論プロファイルのルーティング先基盤モデル ARN 一覧（プロファイル経由の呼び出しに限定して許可） ※入力値検証あり |
| `guardrail_id` | `string` | （必須） | `module.bedrock.guardrail_id` | 利用者入力の評価に適用する入力評価用 Bedrock Guardrail の ID |
| `guardrail_arn` | `string` | （必須） | `module.bedrock.guardrail_arn` | 推論時に適用する Bedrock Guardrail の ARN（bedrock:ApplyGuardrail の対象限定） |
| `guardrail_profile_arns` | `list(string)` | （必須） | `module.bedrock.guardrail_profile_arns` | Standard 階層 Guardrail のクロスリージョン評価で利用される Guardrail プロファイル ARN 一覧（bedrock:ApplyGuardrail の対象限定） ※入力値検証あり |
| `guardrail_version` | `string` | （必須） | `module.bedrock.guardrail_version` | 推論時に適用する Bedrock Guardrail の固定バージョン |
| `output_guardrail_id` | `string` | （必須） | `module.bedrock.output_guardrail_id` | モデル応答の評価に適用する出力評価用 Bedrock Guardrail の ID（拒否トピックを持たない構成） |
| `output_guardrail_arn` | `string` | （必須） | `module.bedrock.output_guardrail_arn` | 出力評価用 Bedrock Guardrail の ARN（bedrock:ApplyGuardrail の対象限定） |
| `output_guardrail_version` | `string` | （必須） | `module.bedrock.output_guardrail_version` | 出力評価用 Bedrock Guardrail の固定バージョン |
| `athena_workgroup_name` | `string` | （必須） | `module.analytics.athena_workgroup_name` | 会話 API の照会ツールがクエリを実行する Athena ワークグループ名（スキャン量上限付き） |
| `athena_workgroup_arn` | `string` | （必須） | `module.analytics.athena_workgroup_arn` | 会話 API の照会ツールが使用する Athena ワークグループ ARN（athena:* 操作の対象限定） |
| `athena_database_name` | `string` | （必須） | `module.analytics.dbt_database_names["marts"]` | 会話 API の照会ツールが参照する dbt marts 層の Glue データベース名 |
| `athena_table_names` | `list(string)` | `["mart_daily_compliance_summary", "mart_transaction_risk_flags", "mart_quarantine_reason_summary", "mart_account_risk_scores", "mart_daily_risk_forecast"]` | 既定値 | 会話 API の照会ツールが参照する marts 層のテーブル名一覧（glue:Get* の対象限定） ※入力値検証あり |
| `athena_results_bucket_arn` | `string` | （必須） | `module.analytics.athena_results_bucket_arn` | Athena クエリ結果・dbt テーブルデータを格納する S3 バケット ARN |
| `athena_dbt_data_prefix` | `string` | `"dbt/"` | 既定値 | Athena 結果バケット内の dbt テーブルデータのプレフィックス（読み取りのみ許可） |
| `audit_log_bucket_id` | `string` | （必須） | `module.audit_log.bucket_id` | 会話 API が監査イベントを記録する S3 バケット名（audit_log モジュールの出力を指定） |
| `audit_log_bucket_arn` | `string` | （必須） | `module.audit_log.bucket_arn` | 会話 API が監査イベントを記録する S3 バケット ARN（s3:PutObject の対象限定） |
| `audit_chat_events_prefix` | `string` | （必須） | `module.audit_log.chat_events_prefix` | 監査ログバケット内の監査イベントのプレフィックス（書き込みのみ許可） |
| `athena_query_results_prefix` | `string` | `"query-results/"` | 既定値 | Athena 結果バケット内のクエリ結果のプレフィックス（ワークグループの出力先と一致させる） |
| `alerts_topic_arn` | `string` | （必須） | `module.monitoring.sns_topic_arn` | コンプライアンス違反検知時の日本語アラート送信先 SNS トピック ARN |
| `validator_log_group_name` | `string` | （必須） | `module.monitoring.log_group_names[local.validator_log_group_name]` | 検証 Lambda の出力先 CloudWatch Log Group 名（monitoring モジュールで保持期間 3 日として作成済み） |
| `validator_log_group_arn` | `string` | （必須） | `module.monitoring.log_group_arns[local.validator_log_group_name]` | 検証 Lambda の出力先 CloudWatch Log Group ARN |
| `chat_log_group_name` | `string` | （必須） | `module.monitoring.log_group_names[local.chat_log_group_name]` | 会話 API Lambda の出力先 CloudWatch Log Group 名（monitoring モジュールで保持期間 3 日として作成済み） |
| `chat_log_group_arn` | `string` | （必須） | `module.monitoring.log_group_arns[local.chat_log_group_name]` | 会話 API Lambda の出力先 CloudWatch Log Group ARN |
| `tags` | `map(string)` | `{}` | 既定値 | 全コンピュートリソースへ付与する追加共通タグ |

### 2.9 api（API Gateway）

| 変数名 | 型 | 既定値 | dev 設定値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | （必須） | `"fin-bedrock-audit"`（`project_name`） | API Gateway リソースの命名および共通タグに使用するプロジェクト名 |
| `environment` | `string` | （必須） | `"dev"`（`environment`） | デプロイ先環境名（例: dev, stg, prod） |
| `chat_function_name` | `string` | （必須） | `module.compute.chat_function_name` | 統合先の会話 API Lambda 関数名（呼び出し許可の付与対象） |
| `chat_function_invoke_arn` | `string` | （必須） | `module.compute.chat_function_invoke_arn` | 統合先の会話 API Lambda の呼び出し ARN |
| `jwt_issuer_url` | `string` | （必須） | `module.auth.issuer_url` | JWT オーソライザーが検証する発行者（issuer）URL（Cognito ユーザープール） |
| `jwt_audiences` | `list(string)` | （必須） | `[module.auth.user_pool_client_id]` | JWT オーソライザーが許可する audience（Cognito アプリクライアント ID）一覧 |
| `access_log_group_arn` | `string` | （必須） | `module.monitoring.log_group_arns[local.api_access_log_group_name]` | API アクセスログの出力先 CloudWatch Log Group ARN（monitoring モジュールで保持期間 3 日として作成済み） |
| `throttling_burst_limit` | `number` | `10` | 既定値 | ルート単位のバーストリクエスト上限（不正利用による Bedrock 従量課金の急増を抑止） |
| `throttling_rate_limit` | `number` | `5` | 既定値 | ルート単位の定常リクエストレート上限（リクエスト / 秒） |
| `cors_allow_origins` | `list(string)` | `[]` | 既定値 | CORS で許可するオリジン一覧（未指定時は CORS 設定なし、ワイルドカード指定は禁止） ※入力値検証あり |
| `tags` | `map(string)` | `{}` | 既定値 | 全 API リソースへ付与する追加共通タグ |

### 2.10 audit_log（監査ログ・CloudTrail）

| 変数名 | 型 | 既定値 | dev 設定値 | 説明 |
| :--- | :--- | :--- | :--- | :--- |
| `project_name` | `string` | （必須） | `"fin-bedrock-audit"`（`project_name`） | 監査ログ用リソースの命名および共通タグに使用するプロジェクト名 |
| `environment` | `string` | （必須） | `"dev"`（`environment`） | デプロイ先環境名（例: dev, stg, prod） |
| `retention_days` | `number` | `30` | `30`（`audit_log_retention_days`） | 監査ログ（監査イベント・CloudTrail ログ）を自動削除するまでの保持日数（本番環境では社内規程に基づき年単位で設定する） ※入力値検証あり |
| `enable_versioning` | `bool` | `false` | 既定値 | 監査ログバケットの S3 バージョニングを有効化するフラグ（dev 環境のニアゼロコスト運用のため既定値は false） |
| `force_destroy` | `bool` | `false` | `true`（`force_destroy_buckets`） | バケット削除時に監査ログが残存していても強制削除を許可するフラグ（本番環境では false を推奨） |
| `enable_cloudtrail` | `bool` | `true` | `true`（`enable_cloudtrail`） | 機密データへの直接アクセスを記録する CloudTrail 証跡を作成するフラグ |
| `existing_management_trail_bucket` | `string` | `""` | `""`（`existing_management_trail_bucket`） | 管理イベントを記録する既存の CloudTrail 証跡の配信先バケット名（指定時は本証跡をデータイベントのみに限定する。空文字の場合は本証跡で管理イベントも記録する） |
| `sensitive_bucket_arns` | `list(string)` | （必須） | `[module.storage.raw_bucket_arn, module.storage.quarantine_bucket_arn]` | オブジェクト単位のアクセスを CloudTrail で記録する S3 バケット ARN 一覧（マスキング前の備考欄を含む raw・quarantine） ※入力値検証あり |
| `chat_table_arn` | `string` | （必須） | `module.chat_history.table_arn` | 項目単位のアクセスを CloudTrail で記録する会話履歴 DynamoDB テーブル ARN |
| `glue_database_name` | `string` | （必須） | `module.analytics.glue_database_name` | 監査イベント・CloudTrail ログの Glue テーブルを作成するデータベース名 |
| `bytes_scanned_cutoff_per_query` | `number` | `104857600` | `module.analytics.bytes_scanned_cutoff_per_query` | 監査用 Athena ワークグループの 1 クエリあたりスキャン量上限（バイト） ※入力値検証あり |
| `partition_projection_start_date` | `string` | `"2026-12-01"` | 既定値 | 日付パーティション射影の開始日（yyyy-MM-dd 形式、終了日は UTC 基準の翌日） ※入力値検証あり |
| `tags` | `map(string)` | `{}` | 既定値 | 全監査ログリソースへ付与する追加共通タグ |

---

## 3. 主要リソース名（dev 環境）

命名規則は `<project_name>-<environment>-<用途>` とする（`name_prefix = fin-bedrock-audit-dev`）。

| リソース | 名称 |
| :--- | :--- |
| S3 バケット（取込元） | `fin-bedrock-audit-dev-raw-<AWS_ACCOUNT_ID>` |
| S3 バケット（検証済み） | `fin-bedrock-audit-dev-processed-<AWS_ACCOUNT_ID>` |
| S3 バケット（隔離） | `fin-bedrock-audit-dev-quarantine-<AWS_ACCOUNT_ID>` |
| S3 バケット（監査ログ）※ | `fin-bedrock-audit-dev-audit-logs-<AWS_ACCOUNT_ID>` |
| CloudTrail 証跡 ※ | `fin-bedrock-audit-dev-audit-trail` |
| Athena Workgroup（監査専用）※ | `fin-bedrock-audit-dev-audit-workgroup` |
| Glue テーブル（監査ログ）※ | `chat_audit_events`、`cloudtrail_data_events`、`cloudtrail_management_events` |
| Glue データベース（監査用 mart）※ | `fin_bedrock_audit_dev_audit_marts` |
| S3 バケット（Athena クエリ結果） | `fin-bedrock-audit-dev-athena-results-<AWS_ACCOUNT_ID>` |
| Glue データベース | `fin_bedrock_audit_dev_lakehouse`（ハイフンをアンダースコアに置換） |
| Glue テーブル | `transactions`、`quarantine_transactions`、`raw_transactions` |
| Glue データベース（dbt 出力） | `fin_bedrock_audit_dev_staging`、`fin_bedrock_audit_dev_marts` |
| Athena Workgroup | `fin-bedrock-audit-dev-workgroup` |
| DynamoDB テーブル | `fin-bedrock-audit-dev-chat-history` |
| Lambda（検証） | `fin-bedrock-audit-dev-validator` |
| Lambda（会話 API） | `fin-bedrock-audit-dev-chat-api` |
| HTTP API | `fin-bedrock-audit-dev-chat-api`（ステージ `$default`） |
| JWT オーソライザー | `fin-bedrock-audit-dev-cognito-jwt` |
| Guardrail（入力評価用） | `fin-bedrock-audit-dev-audit-guardrail` |
| Guardrail（出力評価用） | `fin-bedrock-audit-dev-audit-output-guardrail` |
| SNS トピック | `fin-bedrock-audit-dev-alerts` |
| AWS Budgets | `fin-bedrock-audit-dev-monthly-budget` |
| CloudWatch Log Group | `/aws/lambda/fin-bedrock-audit-dev-validator`、`/aws/lambda/fin-bedrock-audit-dev-chat-api`、`/aws/apigateway/fin-bedrock-audit-dev-chat-api` |

※ Phase 10 で追加したリソース。

全リソースにはプロバイダーの `default_tags` により `Project`・`Environment`・`ManagedBy = Terraform` タグを付与する。

---

## 4. Lambda 環境変数

Terraform（compute モジュール）が設定する。値は他モジュールの出力から自動的に決定されるため、手動で設定しない。

### 4.1 検証 Lambda

| 環境変数 | 設定元 | 内容 |
| :--- | :--- | :--- |
| `PROCESSED_BUCKET` | `processed_bucket_id` | 検証済み Parquet の出力先バケット |
| `QUARANTINE_BUCKET` | `quarantine_bucket_id` | 隔離 CSV の出力先バケット |

### 4.2 会話 API Lambda

| 環境変数 | 設定元 | 内容 |
| :--- | :--- | :--- |
| `CHAT_TABLE_NAME` | `chat_table_name` | 会話履歴テーブル名 |
| `TTL_ATTRIBUTE_NAME` | `chat_ttl_attribute_name` | TTL 属性名（`ttl`） |
| `MESSAGE_RETENTION_DAYS` | `chat_message_retention_days` | 会話履歴の保持日数（`30`） |
| `BEDROCK_MODEL_ID` | `bedrock_model_id` | Converse API の modelId（推論プロファイル ID） |
| `GUARDRAIL_ID` | `guardrail_id` | 入力評価用 Guardrail の ID |
| `GUARDRAIL_VERSION` | `guardrail_version` | 入力評価用 Guardrail の固定バージョン |
| `OUTPUT_GUARDRAIL_ID` | `output_guardrail_id` | 出力評価用 Guardrail の ID |
| `OUTPUT_GUARDRAIL_VERSION` | `output_guardrail_version` | 出力評価用 Guardrail の固定バージョン |
| `ALERT_TOPIC_ARN` | `alerts_topic_arn` | 遮断アラートの送信先 SNS トピック ARN |
| `ATHENA_WORKGROUP` | `athena_workgroup_name` | 照会ツールの実行先 Athena ワークグループ（`fin-bedrock-audit-dev-workgroup`） |
| `ATHENA_DATABASE` | `athena_database_name` | 照会ツールの参照先 Glue データベース（`fin_bedrock_audit_dev_marts`） |
| `AUDIT_LOG_BUCKET` | `audit_log_bucket_id` | 監査イベントの記録先バケット（Phase 10） |

`ATHENA_WORKGROUP`・`ATHENA_DATABASE` 以外は必須であり、未設定の場合は起動時に例外を送出する。`ATHENA_WORKGROUP`・`ATHENA_DATABASE` はいずれかが未設定の場合、照会ツールを提供せず従来どおりの応答のみを行う。

---

## 5. アプリケーション固定値（`src/chat_api/handler.py`）

| 項目 | 値 | 内容 |
| :--- | :--- | :--- |
| 会話文脈の件数 | `10` | Converse に渡す同一セッションの直近履歴件数 |
| 入力メッセージ上限 | `2000` 文字 | 超過時は `400` |
| `session_id` 形式 | 英数字・ハイフン 8〜64 文字 | 不一致時は `400` |
| 履歴取得件数（`limit`） | 1〜100 | 範囲外は `400` |
| AWS SDK 接続タイムアウト | 2 秒（再試行なし） | Interface Endpoint 無効時に即座に `503` を返却するため |
| リクエスト処理期限（`REQUEST_BUDGET_SECONDS`） | 27 秒 | Lambda の残り時間 − 2 秒の方が短い場合はそちらを採用（Lambda タイムアウト 29 秒、HTTP API 統合上限 30 秒） |
| ApplyGuardrail の最悪所要時間 | 5 秒（接続 2 秒＋読取 3 秒、再試行なし） | 入力・出力の 2 回 |
| Converse の最悪所要時間（`CONVERSE_WORST_CASE_SECONDS`） | 12 秒（接続 2 秒＋読取 10 秒、再試行なし） | 各呼び出しの前に本値＋最終処理の確保時間が残っていることを確認する |
| 最終処理の確保時間（`FINALIZE_RESERVE_SECONDS`） | 6 秒 | 出力 Guardrail と会話履歴の保存 |

### 5.1 照会ツールの固定値（`src/chat_api/assistant.py`・`src/chat_api/tools.py`）

| 項目 | 値 | 内容 |
| :--- | :--- | :--- |
| tool use の往復上限（`MAX_TOOL_ROUNDS`） | 3 回 | 超過時は案内文を回答とする |
| 1 応答あたりのツール実行上限（`MAX_TOOL_CALLS_PER_ROUND`） | 3 件 | 超過分はエラー結果を返す |
| 要確認取引の取得件数（`limit`） | 1〜20（既定 10） | 範囲外はエラー結果 |
| 口座リスクスコアの取得件数（`MAX_RISK_RANKING_LIMIT` / `DEFAULT_RISK_RANKING_LIMIT`） | 1〜20（既定 10） | 範囲外はエラー結果 |
| 口座リスクスコアの最低区分（`min_level`） | `high` / `medium` / `low`（既定 `medium`） | `RISK_LEVEL_FILTERS` の固定値のみを照会条件に埋め込む |
| 要確認件数予測の返却日数（`FORECAST_WINDOW_DAYS`） | 7 取込日 | 指定日を最終日とする直近の取込日を昇順で返却 |
| 結果取得の最大行数（`MAX_RESULT_ROWS`） | 50 行 | 超過時は `truncated: true` |
| 照会 1 回の最大待機時間（`MAX_QUERY_SECONDS`） | 8 秒 | 残り時間がより短い場合は短縮 |
| Athena API の最悪所要時間（`ATHENA_CALL_WORST_CASE_SECONDS`） | 2 秒（接続 1 秒＋読取 1 秒、再試行なし） | 期限内に収まる場合のみ各呼び出しを開始する |
| ポーリング間隔（`POLL_INTERVAL_SECONDS`） | 0.3 秒 | クエリ状態の確認間隔 |

### 5.2 監査相談画面（`frontend/`）

| 環境変数 | 既定値 | 内容 |
| :--- | :--- | :--- |
| `FIN_AUDIT_CHAT_API_URL` | `terraform output chat_api_endpoint` | 会話 API の URL（`https://` のみ許可） |
| `FIN_AUDIT_COGNITO_CLIENT_ID` | `terraform output cognito_user_pool_client_id` | Cognito アプリクライアント ID |
| `AWS_REGION` | `ap-northeast-1` | Cognito ユーザープールのリージョン |

HTTP の待機時間は 35 秒（会話 API の Lambda タイムアウト 29 秒と HTTP API 統合上限 30 秒を上回る値）とし、ID トークンは有効期限の 60 秒前から使用しない。

---

## 6. dbt 変数（`dbt_project/dbt_project.yml`）

| 変数名 | 値 | 内容 |
| :--- | :--- | :--- |
| `lake_root` | `"../data/lake"` | ローカルデータレイクのルート（`dbt_project/` からの相対パス） |
| `mock_root` | `"../data/mock"` | 模擬 CSV のルート（件数突合の取込元） |
| `high_value_threshold_jpy` | `300000` | 高額取引の判定閾値（円、以上）。模擬データの金額分布（1,000〜500,000 円）に合わせた検証用の値 |
| `late_night_start_hour_jst` | `0` | 深夜帯の開始時刻（JST、以上） |
| `late_night_end_hour_jst` | `5` | 深夜帯の終了時刻（JST、未満）。開始 > 終了の場合は日付をまたぐ範囲として扱う |
| `frequent_tx_threshold_per_day` | `3` | 同一口座の 1 日あたり取引件数がこの値以上で頻回取引とする |
| `risk_points_high_value` | `20` | 口座リスクスコア：当日に高額取引が 1 件以上ある場合の配点 |
| `risk_points_late_night` | `15` | 口座リスクスコア：当日に深夜帯取引が 1 件以上ある場合の配点 |
| `risk_points_frequent_account` | `20` | 口座リスクスコア：当日に頻回取引に該当する場合の配点 |
| `risk_points_pii_suspected` | `15` | 口座リスクスコア：当日に個人情報混入疑いの取引が 1 件以上ある場合の配点 |
| `risk_points_amount_deviation_max` | `30` | 口座リスクスコア：金額乖離（z スコア）の最大配点 |
| `risk_zscore_cap` | `3` | 金額乖離の最大配点とする z スコア（0〜本値を線形換算） |
| `risk_history_window` | `7` | z スコア・要確認件数予測で参照する直前の取込日数 |
| `risk_history_min_days` | `3` | z スコア・異常日判定に必要な最小履歴日数 |
| `risk_level_high_min` | `60` | リスク区分 high の下限点数 |
| `risk_level_medium_min` | `30` | リスク区分 medium の下限点数（未満は low） |
| `audit_resource_prefix` | `"fin-bedrock-audit-dev"` | 監査ログの分析対象とするリソース名の接頭辞（`<project_name>-<environment>`）。dev 以外の環境では `--vars` で指定し、`DBT_ATHENA_SCHEMA`・`DBT_ATHENA_AUDIT_WORKGROUP`・`DBT_ATHENA_AUDIT_BUCKET` も対象環境の値に設定する。`athena_audit` では、監査ログバケット名と一致しない場合に構築が失敗する |
| `cloudtrail_lookback_days` | `30` | Athena で参照する CloudTrail ログの日数（監査ログバケットの保持期間に合わせる） |

### 6.1 dbt 接続・実行設定

| 項目 | 値 | 内容 |
| :--- | :--- | :--- |
| プロファイル | `fin_bedrock_audit`（既定ターゲット `local`、ほかに `athena`・`athena_audit`） | `dbt_project/profiles.yml`。認証情報を含まない |
| アダプター | `local`：`duckdb`（`threads: 4`）、`athena`：`athena`（`threads: 4`、`num_retries: 1`） | ローカル検証用／AWS 実行用 |
| Athena 接続（環境変数） | `DBT_ATHENA_RESULTS_BUCKET`（必須、`terraform output -raw athena_results_bucket_id`）、`DBT_ATHENA_SCHEMA`（既定 `fin_bedrock_audit_dev`）、`DBT_ATHENA_WORKGROUP`（既定 `fin-bedrock-audit-dev-workgroup`）、`AWS_REGION`（既定 `ap-northeast-1`） | バケット名に AWS アカウント ID を含むため、リポジトリには記載せず環境変数で渡す |
| Athena 出力先 | クエリ結果 `s3://<結果バケット>/query-results/`、テーブルデータ `s3://<結果バケット>/dbt/`（`s3_data_naming: schema_table`） | 出力スキーマは `<DBT_ATHENA_SCHEMA>_staging` / `_marts`（`generate_schema_name` マクロで付与） |
| 監査ログ用ターゲット `athena_audit` | `DBT_ATHENA_AUDIT_BUCKET`（必須、`terraform output -raw audit_log_bucket_id`）、`DBT_ATHENA_AUDIT_WORKGROUP`（既定 `fin-bedrock-audit-dev-audit-workgroup`）。出力先は `s3://<監査ログバケット>/athena-results/`、スキーマは `_staging` / `_audit_marts` | 監査ログのモデル（`models/audit/`）のみを構築する。`athena` では同モデルを無効とし、会話 API が読み取れる場所への出力を防ぐ |
| Athena 用依存関係 | 依存グループ `athena`（`dbt-athena>=1.11,<1.12`）、Python 3.12 の仮想環境 `.venv-athena` | 依存ライブラリ mmh3 が Python 3.14 用ホイールを提供しないため分離。CI では導入しない |
| DuckDB ファイル | 環境変数 `DBT_DUCKDB_PATH`、未設定時は `target/fin_bedrock_audit.duckdb` | Git 管理対象外 |
| マテリアライズ | staging：`view`（スキーマ `staging`）、marts：`table`（スキーマ `marts`、監査用は `audit_marts`） | Athena ではスキーマ名の先頭に `DBT_ATHENA_SCHEMA` を付与する |
| 匿名利用統計 | `send_anonymous_usage_stats: false` | 外部送信を行わない |
| 文字コード | `PYTHONUTF8=1`（`scripts/run_dbt.py` が子プロセスに設定） | Windows で dbt を直接実行する場合は事前に設定する |

### 6.2 模擬データ生成（`scripts/generate_mock_data.py`）

| 引数 | 既定値 | 内容 |
| :--- | :--- | :--- |
| `--date` | 本日（JST） | 生成対象日付（`YYYYMMDD`）。`--days` が 2 以上の場合は最終日。ローカルゲートは不足している取引 CSV のみ、`20261208`（1 日分）と `20261109`〜`20261207`（`--date 20261207 --days 29`）を生成する |
| `--days` | `1` | 生成する連続日数（1 以上）。2 以上では正常取引の約 3 割を継続口座 20 口座から割り当て、継続口座のうち 2 口座に最終日と 15 日目の高額取引 4 件（450,000〜500,000 円）を追加する。`1` の出力は従来と同一 |
| `--output-dir` | `data/mock` | 出力先 |
| `--num-transactions` | `100` | 取引レコード件数 |
| `--num-notes` | `30` | 監査メモ件数 |
| `--seed` | `42` | 乱数シード（再現性確保） |

---

## 7. CI 設定

### 7.1 必須ステータスチェック（`.github/workflows/ci-gate.yml`）

| 項目 | 値 |
| :--- | :--- |
| 起動条件 | `main` 向け Pull Request、手動実行（`workflow_dispatch`）。`paths` フィルタなし |
| 権限 | `contents: read` |
| 同時実行制御 | 同一 ref の古い実行をキャンセル |
| ジョブ `quality-gate` | タイムアウト 20 分。uv（Python 3.12）・Terraform `1.17.2` をセットアップし、`uv sync --group dbt --locked` → ローカルゲート → `terraform init -backend=false` / `terraform validate` |
| ジョブ `iac-scan` | タイムアウト 15 分。TFLint `v0.66.0`（`--recursive`）、Trivy `v0.77.0`（`scan-type: config`、重大度 `MEDIUM,HIGH,CRITICAL` で失敗） |
| Action の固定 | すべてコミット SHA で固定 |

### 7.2 ブランチ保護（`main`）

| 項目 | 設定 |
| :--- | :--- |
| 必須ステータスチェック | `quality-gate`、`iac-scan` |
| Pull Request | 必須（承認者数 0） |
| 管理者への適用 | 有効 |
| 自動マージ | 許可（利用者が PR ごとに手動で有効化） |
| マージ後のブランチ削除 | 有効 |

### 7.3 AI 品質レビュー（`.github/workflows/ai-pr-review.yml`、必須チェック外）

| 名称 | 種別 | 値 | 内容 |
| :--- | :--- | :--- | :--- |
| `LLM_API_KEY` | リポジトリシークレット | （非公開） | OpenAI 互換 API のキー |
| `LLM_API_URL` | リポジトリ変数（任意） | 未設定時は DashScope の互換エンドポイント | 呼び出し先 URL |
| `LLM_MODEL` | リポジトリ変数（任意） | 未設定時は `qwen4-max` | 使用モデル |
| `LLM_MAX_TOKENS` | リポジトリ変数（任意） | 未設定時は `8192`（上限 `16384`） | 最大出力トークン数 |
| `LLM_ENABLE_THINKING` | リポジトリ変数 | **`false`**（設定済み） | 推論モードで出力トークンを使い切り本文が空になる事象への対策 |
| `LLM_TIMEOUT_SECONDS` | リポジトリ変数（任意） | 未設定時は `300`（上限 `600`） | LLM 呼び出しのタイムアウト（秒） |

ドラフト PR および外部フォークからの PR では実行しない。差分を外部 LLM へ送信するため、機密情報を含む変更では無効化を検討すること。
