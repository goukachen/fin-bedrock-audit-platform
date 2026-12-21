---
trigger: always_on
description: AWS のセキュリティ、FinOps による低コスト化、マルチユーザーの会話分離に関する必須規約
---

# AWS セキュリティ・FinOps・マルチユーザー分離の必須規約

本規約は、`fin-bedrock-audit-platform` リポジトリ内のすべてのインフラコード（Terraform）、アプリケーションコード（Python / Lambda）、データ変換（dbt）、CI/CD 構成に適用する。

---

## 1. セキュリティのレッドライン（Security Guardrails）

1. **認証情報・機密情報のハードコード禁止**：
   - コード・設定・テスト・ドキュメントのいずれにも、AWS アカウント ID（12 桁の数字）、AWS アクセスキー（`AKIA...`）、シークレットアクセスキー、セッショントークン、実在の個人情報（PII）をハードコードしてはならない。
   - アカウント・リージョン・リソース ARN は、Terraform の変数、データソース（`data.aws_caller_identity`）、または環境変数で注入する。
2. **CI/CD のキーレス認証**：
   - GitHub Actions から AWS への接続は **OIDC（OpenID Connect）** による一時認証情報のみを許可し、IAM ユーザーの長期アクセスキーの設定を禁止する。
3. **S3 の既定のセキュリティ強化**：
   - すべての S3 バケットでサーバー側暗号化を必須とし、`aws_s3_bucket_public_access_block`（4 項目すべて `true`）を必ず設定してパブリックアクセスを完全に禁止する。
4. **IAM の最小権限の原則**：
   - すべての IAM ロールとポリシーは最小権限の原則に従い、`Action` と対象 `Resource` の ARN を正確に限定する。`"Action": "*"` や `"Resource": "*"` の使用は禁止する（AWS の公式ドキュメントで `*` の指定が必須とされ、リソースレベルの権限を持たない参照系・ステートレスな API は例外とし、その理由を日本語のコメントで記載する）。

---

## 2. マルチユーザーの同時実行と会話履歴の分離（Multi-Tenant Isolation）

1. **コンピューティング層の厳格なステートレス化**：
   - Lambda 関数のモジュールレベルのグローバル変数・クラス属性・ローカルキャッシュに、ユーザーの会話履歴・認証コンテキスト・リクエスト状態を保持してはならない。Lambda のウォームスタートによるコンテナ再利用で、ユーザー間の会話が混在することを防ぐ。
2. **サーバー側の認証による権限昇格の防止（IDOR 対策）**：
   - `user_id` は、サーバー側で信頼できる認証コンテキスト（JWT クレーム / Amazon Cognito オーソライザー）から取得する。
   - フロントエンドのリクエスト本文（Request Body）やクエリパラメーター（Query String）で渡された `user_id` を直接信頼してはならない。
3. **DynamoDB の複合キーによる分離と TTL**：
   - 会話履歴テーブルは複合主キーとする。
     - パーティションキー：`pk = USER#{user_id}#SESSION#{session_id}`
     - ソートキー：`sk = MSG#{ISO8601_timestamp}`
   - すべての読み書き操作（`PutItem` / `Query` / `GetItem` / `DeleteItem`）で、サーバー側の認証から取得した `user_id` を必ず組み込み、`session_id` のみでの照会を禁止する。
   - DynamoDB テーブルでは `ttl` 属性を有効化し、アプリケーション層でメッセージを書き込む際は **30 日後に失効する** Unix タイムスタンプを必ず書き込む。

---

## 3. FinOps による低コスト化のレッドライン（Near-Zero Cost Architecture）

1. **アイドル課金を発生させないデータレイク・会話ストレージ**：
   - `aws_db_instance`（RDS）と `aws_nat_gateway`（NAT Gateway）の作成を禁止する。
   - 分析基盤は **S3（Parquet）+ AWS Glue Data Catalog + Amazon Athena + `dbt-athena`**（ローカル開発と単体テストでは DuckDB を併用）とし、Athena ワークグループに 1 クエリあたりのスキャン量上限（`bytes_scanned_cutoff_per_query`）を設定する。
   - 会話履歴の保存には **Amazon DynamoDB** を使用し、`billing_mode = "PAY_PER_REQUEST"` を必須とする。`dev` 環境では PITR を明示的に無効化する（`enable_pitr = false`）。
2. **無料の暗号化方式**：
   - S3 バケットの既定の暗号化は無料の **SSE-S3（`AES256`）** とする。
   - DynamoDB は AWS 管理の既定の暗号化（SSE）を使用し、**`kms_key_arn` を指定しない**。
   - カスタマー管理の `aws_kms_key`（CMK、月額 $1 の固定費が発生）の作成を禁止する。
3. **VPC エンドポイントの切り替え制御**：
   - ネットワーク層では、既定で無料の **S3 Gateway VPC Endpoint** のみを作成する。
   - 有料の Bedrock Interface Endpoint（AWS PrivateLink）はブール変数 `enable_private_endpoints` で制御し、`dev` 環境の既定値を `false` とする。
4. **ログ・予算・モデルのコスト統制**：
   - `aws_budgets_budget` で月次の予算アラートを設定し、閾値を **$1.00** とする（実績または予測が 80% を超えた時点で通知）。
   - すべての `aws_cloudwatch_log_group` に `retention_in_days = 3` を設定する。
   - AWS Bedrock の推論では、既定で低単価の軽量モデル（推論プロファイル ID）を使用する：`jp.anthropic.claude-haiku-4-5-20251001-v1:0`（現在の既定値）、`jp.anthropic.claude-haiku-5-5`、`apac.amazon.nova-lite-v1:0`。許可リストは `infra/modules/bedrock/variables.tf` の validation を正とし、変更時は本項と `.agents/agents/reviewer.md` を同時に更新する。上記はいずれも推論プロファイル ID の原文であり（モデルによって ID の形式が異なり、例えば Claude Haiku 5.5 には日付やバージョンの接尾辞がない）、照合時は validation と 1 文字ずつ一致させる。`anthropic.claude-3-haiku-20240307-v1:0` は東京リージョンでの提供が終了している。各モデルの当該アカウントでの利用可否は変化する（2026-12-21 時点の調査記録は `docs/handover.md` の Phase 9A を参照）ため、実際の Converse 呼び出しの結果を正とする。
   - ローカルの `pytest` による単体テストでは、`moto` または `unittest.mock` で AWS・Bedrock・DynamoDB へのネットワーク呼び出しをすべて分離し、単体テストの**クラウド費用をゼロ**にする。
