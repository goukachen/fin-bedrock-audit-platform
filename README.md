# fin-bedrock-audit-platform

**金融取引データ統合・AWS Bedrock コンプライアンス監査基盤**

[![CI Quality Gate](https://github.com/goukachen/fin-bedrock-audit-platform/actions/workflows/ci-gate.yml/badge.svg)](https://github.com/goukachen/fin-bedrock-audit-platform/actions/workflows/ci-gate.yml)

金融機関における「日次取引データの取込・品質検証」「監査向け集計」「生成 AI を用いた監査担当者向け問い合わせ」の 3 業務を、AWS のサーバーレスサービスのみで構成したポートフォリオです。
Terraform による IaC で再現可能に構築し、常時課金リソースを排除した **月額 $1.00 以内（ニアゼロコスト）** の運用を前提としています。

> 本リポジトリで扱うデータはすべて `Faker("ja_JP")` で生成した架空データです。実在の個人・口座・取引は含みません。

![アーキテクチャ概要図（取込・品質検証／dbt による監査向け集計／生成 AI による監査問い合わせ API）](docs/images/architecture.svg)

> 図は 2026-12-21 時点の構成です。モジュール数・テスト件数などの数値は本文の記載を正とします。

---

## 目次

1. [背景と目的](#1-背景と目的)
2. [アーキテクチャ](#2-アーキテクチャ)
3. [主要機能](#3-主要機能)
4. [FinOps（ニアゼロコスト設計）](#4-finopsニアゼロコスト設計)
5. [セキュリティ・マルチユーザー分離](#5-セキュリティマルチユーザー分離)
6. [ローカル実行手順](#6-ローカル実行手順)
7. [CI 品質ゲート](#7-ci-品質ゲート)
8. [AWS へのデプロイと削除](#8-aws-へのデプロイと削除)
9. [既知の制約](#9-既知の制約)
10. [ドキュメント一覧](#10-ドキュメント一覧)

---

## 1. 背景と目的

金融機関のデータ基盤では、次の要件を同時に満たすことが求められます。

- 取込データの品質検証と異常データの隔離、および件数の突合による証跡確保
- 個人情報（氏名・電話番号・カード番号等）の保護と、生成 AI へのプロンプトインジェクション対策
- 複数の監査担当者が同一基盤を利用する際の、会話履歴の厳格な分離（IDOR 対策）
- 最小権限の IAM、暗号化、ログ保持期間の統制
- クラウド費用の予測可能性（検証環境の放置による課金事故の防止）

本プロジェクトは、これらを **実務水準の設計判断とトレードオフの記録を含めて** 再現することを目的としています。設計判断の経緯や実機検証の結果は [`docs/handover.md`](docs/handover.md) に時系列で記録しています。

### 技術スタック

| 分類 | 採用技術 |
| :--- | :--- |
| IaC | Terraform（AWS プロバイダー 6.x）、TFLint、Trivy |
| データ取込・検証 | AWS Lambda（Python 3.12・arm64）、Amazon S3、pyarrow |
| 分析 | AWS Glue Data Catalog、Amazon Athena、dbt（ローカルは dbt-duckdb、AWS は dbt-athena） |
| 生成 AI | Amazon Bedrock（Converse API）、Bedrock Guardrails（Standard 階層） |
| API・認証 | Amazon API Gateway（HTTP API）、Amazon Cognito、Amazon DynamoDB |
| 監視・通知 | AWS Budgets、Amazon CloudWatch Logs、Amazon SNS |
| 開発環境 | uv、ruff、pytest、moto、GitHub Actions |

---

## 2. アーキテクチャ

```mermaid
flowchart LR
    subgraph Ingest["データ取込・検証"]
        CSV["日次取引 CSV"] --> RAW[("S3 raw")]
        RAW -- "S3 イベント通知" --> VAL["検証 Lambda<br/>（VPC 内）"]
        VAL -- "正常データ（Parquet）" --> PROC[("S3 processed")]
        VAL -- "異常データ（理由付き CSV）" --> QUA[("S3 quarantine")]
    end

    subgraph Analytics["分析"]
        PROC --> GLUE["Glue Data Catalog<br/>（パーティション射影）"]
        GLUE --> ATH["Athena Workgroup<br/>（スキャン上限 100 MiB）"]
        PROC -. "ローカル再現" .-> DBT["dbt-duckdb<br/>staging → marts"]
        QUA -. "ローカル再現" .-> DBT
        ATH --> DBTA["dbt-athena<br/>同一モデルを Athena で実行"]
    end

    subgraph Chat["監査問い合わせ API"]
        USER["監査担当者"] --> UI["Streamlit 画面<br/>（ローカル実行）"]
        UI -- "ID トークン" --> APIGW["API Gateway HTTP API<br/>JWT オーソライザー"]
        UI -- "USER_PASSWORD_AUTH" --> COG["Cognito<br/>ユーザープール"]
        COG -. "発行・検証" .-> APIGW
        APIGW --> CHAT["会話 API Lambda<br/>（VPC 内・ステートレス）"]
        CHAT -- "ApplyGuardrail（入力）<br/>Converse<br/>ApplyGuardrail（出力）" --> BR["Amazon Bedrock<br/>Guardrails"]
        CHAT -- "pk = USER#sub#SESSION#id" --> DDB[("DynamoDB<br/>会話履歴・30 日 TTL")]
        CHAT -- "遮断時アラート" --> SNS["SNS"]
        CHAT -- "固定 5 ツール<br/>（パラメーター化クエリ）" --> ATH
    end

    BUD["AWS Budgets<br/>月額 $1.00"] --> SNS
```

### ネットワーク構成

- Lambda はすべて VPC のプライベートサブネットに配置し、インターネットへの経路（Internet Gateway・NAT Gateway）を持ちません。
- S3・DynamoDB へは無料の **Gateway VPC Endpoint** 経由で接続します。
- Bedrock Runtime・SNS・Athena へは有料の **Interface VPC Endpoint** が必要なため、変数 `enable_private_endpoints` で作成を切り替えます（既定値 `false`、1 AZ のみに配置）。無効時、会話 API は接続タイムアウト 2 秒で `503` を返却します。

### ディレクトリ構成

```text
fin-bedrock-audit-platform/
├── .github/workflows/   # CI 品質ゲート（quality-gate / iac-scan）・日本語 AI 品質レビュー
├── infra/
│   ├── modules/         # network / storage / analytics / chat_history / audit_log / compute / auth / api / bedrock / monitoring
│   └── envs/dev/        # 開発環境ルートモジュール（低コスト既定値）
├── src/
│   ├── lambda_validator/  # 取引 CSV の検証・隔離・Parquet 変換
│   ├── chat_api/          # 会話 API（Guardrail 二段検査・監査データ照会ツール・会話履歴・SNS 通知）
│   └── tests/             # moto / unittest.mock による完全オフライン単体テスト
├── frontend/            # 監査相談 UI（Streamlit・Cognito サインイン・会話履歴の表示）
├── dbt_project/         # staging → marts 日次コンプライアンス集計（DuckDB でローカル検証・Athena で実行）
├── scripts/             # ローカル品質ゲート・模擬データ生成・ローカルデータレイク構築・dbt 実行ラッパー
└── docs/                # 引き継ぎ書・基本設計書・パラメータシート
```

---

## 3. 主要機能

### 3.1 取引データの取込・品質検証（検証 Lambda）

raw バケットに `daily_transactions_YYYYMMDD.csv` が配置されると S3 イベント通知で検証 Lambda が起動し、行単位で次の検証を行います。

| 検証項目 | 異常時の扱い |
| :--- | :--- |
| 文字コード異常（置換文字・制御文字） | quarantine へ隔離 |
| 必須項目の欠損 | quarantine へ隔離 |
| 日時フォーマット（ISO 8601 のみ許可） | quarantine へ隔離 |
| 金額フォーマット（正の整数のみ許可） | quarantine へ隔離 |
| 通貨コード（JPY のみ許可） | quarantine へ隔離 |
| 取引 ID の重複（冪等性確保） | quarantine へ隔離 |
| カラム数のスキーマ超過 | quarantine へ隔離 |

正常データは Snappy 圧縮の Parquet として `processed/transactions/dt=YYYY-MM-DD/` へ、異常データは隔離理由（`quarantine_reason`）を付与した CSV として `quarantine/dt=YYYY-MM-DD/` へ出力します。

### 3.2 監査向け集計（dbt）

| レイヤー | モデル | 内容 |
| :--- | :--- | :--- |
| staging | `stg_raw_transactions` | 取込元 CSV の件数把握用（突合の起点） |
| staging | `stg_transactions` | 検証済み Parquet の型整形・JST 変換 |
| staging | `stg_quarantined_transactions` | 隔離 CSV と隔離理由 |
| marts | `mart_transaction_risk_flags` | 取引単位のリスクフラグ（高額・深夜帯・頻回・個人情報混入疑い） |
| marts | `mart_daily_compliance_summary` | 取込日単位の取込件数・正常件数・隔離件数・隔離率・フラグ件数 |
| marts | `mart_quarantine_reason_summary` | 取込日 × 隔離理由の件数（複数理由は「 / 」区切りを分解して計上） |
| marts | `mart_account_risk_scores` | 取込日 × 口座の 0〜100 点リスクスコア（フラグ該当による加点＋金額乖離の z スコアによる加点、配点の内訳付き） |
| marts | `mart_daily_risk_forecast` | 取込日単位の要確認件数の実績・移動平均による予測値・偏差・異常日判定・翌取込日の予測値 |

モデルの依存関係（dbt リネージ）は次のとおりです。

```mermaid
flowchart LR
    src_raw[("raw<br/>取込元 CSV")] --> stg_raw["stg_raw_transactions"]
    src_tx[("processed<br/>Parquet")] --> stg_tx["stg_transactions"]
    src_q[("quarantine<br/>隔離 CSV")] --> stg_q["stg_quarantined_transactions"]
    stg_tx --> flags["mart_transaction_risk_flags"]
    flags --> summary["mart_daily_compliance_summary"]
    stg_raw --> summary
    stg_q --> summary
    stg_q --> reason["mart_quarantine_reason_summary"]
    flags --> score["mart_account_risk_scores"]
    score --> forecast["mart_daily_risk_forecast"]
    summary --> forecast
    src_audit[("監査ログ<br/>chat_events")] --> stg_audit["stg_chat_audit_events"]
    src_trail[("監査ログ<br/>CloudTrail")] --> stg_trail["stg_cloudtrail_events"]
    stg_audit --> requests["mart_ai_audit_requests"]
    requests --> usage["mart_ai_usage_daily"]
    stg_trail --> direct["mart_direct_access_events"]
```

生成 AI の利用証跡（`mart_ai_audit_requests`・`mart_ai_usage_daily`）と、会話 API を経由しない直接アクセスの一覧（`mart_direct_access_events`）は、dev 環境の CloudTrail・Athena でも動作を確認済みです（検証結果は [Phase 10 設計](docs/design/specs/2026-12-22-phase10-ai-audit-log-design.md) の 7.1 節）。

取引系のデータテスト 43 件（`not_null` / `unique` / `accepted_values`、独自の正値テスト、件数突合テスト `assert_daily_row_count_reconciliation`、JST 変換の回帰テスト `assert_jst_wall_clock_preserved`、隔離理由別集計の一意性・整合性テスト、リスクスコア・予測値の再計算による整合性テスト）により、「取込件数 = 正常件数 + 隔離件数」が取込日ごとに成立することを検査します。監査ログ系はデータテスト 25 件（受信・完了イベントの突合、ツール照会回数の突合など）と dbt の単体テスト 3 件（直接アクセスの除外条件、Athena 経由の操作の区別、遮断・未完了の判定）で検証します。

同一のモデル・テストを 2 つの実行先で動かします。

| target | アダプター | 入力 | 出力 |
| :--- | :--- | :--- | :--- |
| `local`（既定） | dbt-duckdb | `data/lake/` のローカルデータレイク | ローカル DuckDB ファイル |
| `athena` | dbt-athena | Glue Data Catalog の `<prefix>_lakehouse` データベース（processed / quarantine / raw の各テーブル） | Glue データベース `<prefix>_staging` / `<prefix>_marts`（テーブルデータは Athena 結果バケットの `dbt/` 配下） |

#### 口座リスクスコアと要確認件数の予測（Phase 8）

機械学習基盤を常時稼働させずに、根拠を説明できるリスク評価と予測を dbt 上で算出します（追加の AWS リソース・常時課金なし）。

| 指標 | 算出方法 |
| :--- | :--- |
| 口座リスクスコア（0〜100 点） | 当日に高額（20 点）・深夜帯（15 点）・頻回（20 点）・個人情報混入疑い（15 点）の取引が 1 件以上あれば加点し、当日の合計金額が同一口座の直前の取込日（最大 7 日）の平均からどれだけ乖離しているか（z スコア 0〜3）を最大 30 点に換算して加算。60 点以上を high、30 点以上を medium とする |
| 要確認件数の予測 | 直前 7 取込日の要確認取引件数の平均を予測値、標本標準偏差を通常の変動幅とし、偏差が標準偏差の 2 倍を超えた日を異常日とする。当日を含む直近 7 取込日の平均を翌取込日の予測値とする |

- 配点・閾値は `dbt_project.yml` の vars で管理し、各配点の内訳を列として保持するため、スコアの根拠を説明できます。
- スコアは要確認口座の優先順位付けのための指標であり、不正の確定を意味しません。予測は単純な移動平均で、季節性・傾向は考慮しません。
- 検証用に、模擬データ生成スクリプトの `--days` オプションで継続口座と金額の急増を含む複数日分のデータを生成できます。

次の図と表は、`--days 29` で生成した模擬データ（30 取込日）に対するローカル dbt の実行結果です。金額の急増を仕込んだ 11 月 23 日と 12 月 7 日を異常日として検知し（11 月 18 日は件数の減少側の異常）、12 月 7 日に急増させた 2 口座がスコア上位となっています。

![要確認取引件数と移動平均ベースラインによる異常日検知](docs/images/risk_forecast.svg)

同じ結果は、模擬データを既定のシード（42）で生成してローカルの dbt を実行すると再現できます。

```powershell
uv run python scripts/generate_mock_data.py --date 20261208
uv run python scripts/generate_mock_data.py --date 20261207 --days 29
uv run --group dbt python scripts/run_dbt.py
```

| 口座 ID（伏字） | 取引件数 | 高額 | 深夜帯 | 頻回 | 個人情報 | 金額乖離（z スコア） | スコア | 区分 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `ACC-***-****226` | 6 | 20 | 15 | 20 | 0 | 30.0（12.22） | 85.0 | high |
| `ACC-***-****825` | 6 | 20 | 15 | 20 | 0 | 30.0（8.54） | 85.0 | high |
| `ACC-***-****583` | 3 | 20 | 15 | 20 | 0 | 6.2（0.62） | 61.2 | high |

フラグ該当による加点が同じ 3 口座でも、直前 7 取込日の平均からの金額乖離によって順位が分かれ、スコアの根拠を列単位で説明できます（2026-12-07 分の上位 3 口座。口座 ID は会話 API の照会ツールと同じ規則で伏字にしています）。

DuckDB と Athena（Trino）で関数名・型の扱いが異なる箇所は `dbt_project/macros/cross_db.sql` のディスパッチマクロで吸収しています（取込元ファイルパス、日付文字列の解析、タイムゾーン変換、正規表現一致など）。2026-12-21 の実機検証では、同一の模擬データに対して両者の集計結果（取込 100 件・正常 90 件・隔離 10 件・フラグ付き 50 件）が完全に一致しました。

### 3.3 監査問い合わせ API（会話 API Lambda）

| ルート | 内容 |
| :--- | :--- |
| `POST /chat` | 入力 Guardrail → 直近 10 件の履歴取得 → Converse → 出力 Guardrail → マスキング済みテキストのみ保存 |
| `GET /sessions/{session_id}/messages` | 本人の会話履歴のみを返却 |

- 入力評価用・出力評価用の **2 つの Guardrail** を使い分け、資金洗浄・金融詐欺の手口を尋ねる質問は入力側の拒否トピックで遮断し、正当な AML 解説を含むモデル応答の誤遮断を避けています。
- 氏名・電話番号・メールアドレス・住所はマスキング（ANONYMIZE）、カード番号・暗証番号・AWS 認証情報・マイナンバー形式はリクエスト自体を遮断（BLOCK）します。
- 遮断時は会話履歴へ保存せず、入力内容を含まない日本語アラートを SNS へ通知します。
- Guardrail が介入したにもかかわらずマスキング後テキストが欠落した場合は、原文で処理を継続せず `500` を返却します（フェイルクローズ）。

#### 監査データ照会ツール（Bedrock Converse の tool use）

モデルが集計済みの監査データに基づいて回答できるよう、次の **固定 5 ツール** を提供します。モデルに SQL を生成させることはなく、引数（日付・リスク種別・リスク区分・件数）のみを受け取ります。

| ツール | 参照先（marts） | 引数 |
| :--- | :--- | :--- |
| `get_daily_compliance_summary` | `mart_daily_compliance_summary` | `date`（YYYY-MM-DD） |
| `list_flagged_transactions` | `mart_transaction_risk_flags` | `date`、`flag_type`（any / high_value / late_night / frequent_account / pii_suspected）、`limit`（1〜20） |
| `get_quarantine_reason_summary` | `mart_quarantine_reason_summary` | `date` |
| `get_account_risk_ranking` | `mart_account_risk_scores` | `date`、`min_level`（high / medium / low、既定 medium）、`limit`（1〜20） |
| `get_risk_forecast` | `mart_daily_risk_forecast` | `date`（指定日を最終日とする直近 7 取込日と翌取込日の予測値を返却） |

- 引数はサーバー側で厳格に検証（日付形式と実在日、列挙値、件数の上下限、未定義の引数の拒否）し、日付は Athena のパラメーター化クエリ（`ExecutionParameters`）で渡します。
- 要確認取引の一覧は備考欄（`memo`）を照会せず、口座 ID は末尾 3 桁以外の数字を伏字にして返却します。口座リスクスコア・予測のツールは集計値のみを返し、取引単位の明細（取引 ID・取引先名・取引日時）を含めません。
- tool use は最大 3 回とし、最終回答には従来どおり出力 Guardrail を適用します。会話履歴にはマスキング済みの質問と最終回答のみを保存し、ツールの照会結果は保存しません。
- Lambda のタイムアウト（29 秒）内に応答できるよう、処理期限（27 秒）から各呼び出しの最悪所要時間を差し引いて照会を打ち切り、時間不足時は日本語の案内文を返却します。

### 3.4 監査相談画面（Streamlit）

`frontend/` は、監査担当者がローカルで起動するチャット画面です。

- Cognito へのサインイン（USER_PASSWORD_AUTH）と会話 API の呼び出しは Streamlit のサーバー側で実行し、ID トークンはセッション状態にのみ保持します（ブラウザから API を直接呼び出さないため CORS 設定は不要）。
- 管理者が作成した利用者の初回サインイン時は、画面上で利用者本人が新しいパスワードを設定します。
- 質問例（日次集計・要確認取引・隔離理由・口座リスクスコア・要確認件数の予測）、セッション ID を指定した会話履歴の表示（`GET /sessions/{session_id}/messages`）、Guardrail による遮断・マスキングの表示に対応します。
- 接続先（API の URL・Cognito アプリクライアント ID）は環境変数 `FIN_AUDIT_CHAT_API_URL` / `FIN_AUDIT_COGNITO_CLIENT_ID`、未設定時は `terraform output` から取得し、リポジトリには記載しません。

---

## 4. FinOps（ニアゼロコスト設計）

| 方針 | 実装 |
| :--- | :--- |
| 常時課金リソースの禁止 | RDS・NAT Gateway・カスタマー管理 KMS キー（CMK）は作成禁止。ローカルゲートが Terraform 定義を静的に検出して失敗させる |
| 有料エンドポイントの切替 | Interface Endpoint は `enable_private_endpoints = false` が既定値。デモ時のみ有効化し、終了後に無効化する |
| 従量課金の上限制御 | Athena は 1 クエリあたりスキャン量 100 MiB で打ち切り、API Gateway はルート単位でスロットリング（バースト 10・定常 5 リクエスト／秒） |
| 無料の暗号化 | S3 は SSE-S3（AES256）、DynamoDB は AWS 所有キーによる既定暗号化 |
| 保持期間の短縮 | CloudWatch Logs 3 日、S3 オブジェクト 30 日、Athena クエリ結果 7 日、dbt-athena の出力データ 30 日、会話履歴 30 日（TTL） |
| 低単価の構成 | Lambda は arm64、DynamoDB はオンデマンド、dev 環境は S3 バージョニング・PITR を無効化 |
| 費用監視 | AWS Budgets 月額 $1.00（実績・予測が 80% を超過した時点で SNS 通知） |

> Interface Endpoint を有効化したまま放置すると、エンドポイント数 × AZ 数の時間課金が発生し月額上限を超過します（3 サービス × 1 AZ で約 $0.042／時、約 $31／月）。有効化は検証時間内に限定してください。

---

## 5. セキュリティ・マルチユーザー分離

- **認証**：Cognito ユーザープールは自己サインアップを禁止し、管理者が作成した監査担当者のみ利用可能です（パスワード最小 12 文字）。API Gateway の JWT オーソライザーが署名・発行者・audience を検証します。
- **会話履歴の分離（IDOR 対策）**：DynamoDB のパーティションキーを `USER#{user_id}#SESSION#{session_id}` とし、`user_id` には検証済み JWT クレーム `sub` のみを使用します。リクエスト本文やパスパラメーターで他人の `user_id` を指定する手段はありません。
- **ステートレス設計**：Lambda のグローバル変数・クラス属性に会話履歴を保持せず、ウォームスタート時のユーザー間データ混在を防止しています。
- **最小権限 IAM**：Lambda の IAM ポリシーは対象リソースの ARN を明示し、ワイルドカード `*` による権限付与を行いません。Bedrock は推論プロファイル ARN と、そのプロファイル経由に限定した基盤モデル ARN のみを許可します。照会ツール用の Athena 権限はスキャン量上限付きワークグループのみ、Glue は marts 層の参照対象 5 テーブルのみ、S3 は Athena 結果バケットの `dbt/`（読み取り）と `query-results/`（読み書き）のみに限定します。
- **ネットワーク**：Lambda のセキュリティグループは送信先を Gateway Endpoint のプレフィックスリストと VPC CIDR（Interface Endpoint 宛て HTTPS）に限定しています。
- **S3**：パブリックアクセスを 4 項目すべて遮断し、バケットポリシーで TLS 以外の通信を拒否します。
- **機密情報のコミット防止**：ローカルゲートが AWS アクセスキー形式および 12 桁の AWS アカウント ID 形式の文字列を検出します。`terraform.tfvars` と state ファイルは Git 管理対象外です。

---

## 6. ローカル実行手順

AWS アカウントを使用せず、テスト・dbt を含むすべての検証をローカルで実行できます。

### 前提条件

- [uv](https://docs.astral.sh/uv/)（Python 3.11 以上を自動で用意）
- Terraform 1.6 以上（`terraform fmt` の検査に使用）

### セットアップと品質ゲート

```powershell
# 依存関係（開発用・dbt・フロントエンド）をインストール
uv sync --group dbt --group frontend

# ローカル事前レビューゲート（7 項目）を実行
uv run python scripts/pre_review_check.py
```

ローカルゲートの検査項目は次のとおりです。

1. 認証情報・12 桁 AWS アカウント ID のスキャン
2. FinOps 禁止リソース（RDS / NAT Gateway / KMS CMK）の静的ブロック
3. `terraform fmt -check`
4. ruff による静的解析
5. pytest による単体テスト（AWS は moto / unittest.mock で模擬し、外部通信なし）
6. `dbt build`（モデル構築とデータテスト）
7. 中国語（簡体字）混入チェック（日本語の標準漢字集合に含まれない漢字を README・docs・コード・IaC・dbt・CI 定義・開発運用規約、および SVG 図版内の文字から検出）

### 模擬データの生成と dbt の実行

```powershell
# 模擬取引 CSV・監査メモ CSV を data/mock/ に生成（日付・件数・シードを指定可能）
uv run python scripts/generate_mock_data.py --date 20261208

# 口座リスクスコア・予測の検証用に、20261207 を最終日とする 29 日分（継続口座・金額急増を含む）を生成
uv run python scripts/generate_mock_data.py --date 20261207 --days 29

# ローカルデータレイクを再構築し dbt build を実行（任意のサブコマンドを指定可能）
uv run --group dbt python scripts/run_dbt.py
```

### 監査相談画面の起動

AWS 環境（会話 API・Cognito）が apply 済みで、会話 API を利用する場合は Interface Endpoint を有効化している必要があります。

```powershell
# 接続先は terraform output から自動取得（環境変数 FIN_AUDIT_CHAT_API_URL / FIN_AUDIT_COGNITO_CLIENT_ID で上書き可能）
uv run --group frontend streamlit run frontend/app.py
```

> Windows では dbt が設定ファイルを OS 既定の文字コードで読み込むため、`scripts/run_dbt.py` が子プロセスに `PYTHONUTF8=1` を設定します。dbt を直接実行する場合は事前に `$env:PYTHONUTF8 = "1"` を設定してください。日本語を出力するスクリプトでは `$env:PYTHONIOENCODING = "utf-8"` の設定を推奨します。

---

## 7. CI 品質ゲート

`main` 向けの Pull Request では `.github/workflows/ci-gate.yml` が次の 2 ジョブを実行し、いずれもブランチ保護の **必須ステータスチェック** に指定しています。

| ジョブ名 | 検査内容 |
| :--- | :--- |
| `quality-gate` | ローカルゲート 7 項目（Streamlit 画面の AppTest を含む）＋ `terraform validate`（バックエンド初期化なし） |
| `iac-scan` | TFLint（Terraform 推奨ルール・AWS ルールセット）＋ Trivy の IaC 設定ミス検査（重大度 MEDIUM 以上で失敗） |

- `main` は直接プッシュを禁止し、Pull Request と両必須チェックの通過をマージ条件としています（管理者にも適用）。
- サードパーティ Action はコミット SHA で固定し、ワークフロー権限は読み取り専用です。
- Trivy の除外は、該当リソース直前のインラインコメント（`#trivy:ignore:<チェック ID>`）に理由を併記して行います。除外方針の詳細は [基本設計書](docs/basic_design.md#7-iac-検査と-trivy-除外方針) を参照してください。
- 参考情報として、差分を外部 LLM へ送信して日本語の品質レビューを PR コメントに投稿するワークフロー（`ai-pr-review.yml`）があります。マージ判定には使用しません。

### AI コーディングエージェントとの共同開発の運用

本プロジェクトは AI コーディングエージェントと共同で開発しており、エージェントの行動をリポジトリ内の規約で統制しています。

| 規約 | 内容 |
| :--- | :--- |
| [`AGENTS.md`](AGENTS.md) | 最上位の不変ルール（成果物の日本語化、FinOps 禁止リソース、`git push`・`terraform apply` 前の人手承認、`main` への直接コミット禁止、独立レビューとサーキットブレーカー） |
| [`.agents/agents/coder.md`](.agents/agents/coder.md) | 実装担当のセルフチェックリストと、ゲート出力全文を添付する「証拠先行」の提出形式 |
| [`.agents/agents/reviewer.md`](.agents/agents/reviewer.md) | 独立レビュー担当の判定基準（ゲート未実行・テストの無断緩和は既定で差し戻し、IDOR・ステートレス・FinOps・日本語の 4 防衛線） |
| [`.agents/rules/`](.agents/rules/) | 変更範囲に応じたワークフロー（ドキュメントのみの軽量パス／コード変更時の 4 フェーズフロー）と、AWS セキュリティ・コストの必須規約 |

- 実装担当とレビュー担当を分離し、レビュー担当は実装担当の説明ではなく `git diff` とゲートの実行結果のみを根拠に判定します。
- 同一ステップが 2 回を超えて差し戻された場合は自動修正を停止し、人手の判断に切り替えます。
- 実 AWS リソースの変更と `main` へのマージは、変更内容と費用見積もりを確認したうえで人手が承認します。
- 設計判断はフェーズごとに設計書・実装計画（[`docs/design/`](docs/design/)）と引き継ぎ書（[`docs/handover.md`](docs/handover.md)）に記録しています。

---

## 8. AWS へのデプロイと削除

> 実リソースの作成・変更・削除（`terraform apply` / `terraform destroy`）は、変更内容と費用見積もりを確認したうえで実施してください。

```powershell
cd infra/envs/dev
Copy-Item terraform.tfvars.example terraform.tfvars   # 必要に応じて値を編集（メールアドレス等はコミットしない）
terraform init
terraform plan
terraform apply
```

- Terraform state はローカル管理です（リモートバックエンド・GitHub OIDC は未導入）。
- 検証 Lambda は pyarrow を Lambda レイヤーから読み込むため、`validator_layer_arns` に arm64 版 AWS SDK for pandas マネージドレイヤーの ARN を指定するまで raw バケットの S3 イベント通知は作成されません。
- 会話 API を実機で検証する場合のみ `enable_private_endpoints = true` で apply し、検証後は `false` に戻して再度 apply します。作成直後の 1〜2 分は接続がタイムアウトする場合があります。

### Athena 上での dbt 実行

dbt-athena は依存ライブラリの都合で Python 3.12 環境を使用するため、メインの仮想環境とは別に `.venv-athena` を作成します（Git 管理対象外）。AWS 認証情報はあらかじめ AWS CLI で設定しておきます。

```powershell
# Athena 用の仮想環境を作成（初回のみ）
$env:UV_PROJECT_ENVIRONMENT = "$PWD/.venv-athena"
uv sync --python 3.12 --group dbt --group athena

# 模擬 CSV を raw バケットへ配置（検証 Lambda が自動起動し processed / quarantine へ出力）
aws s3 cp data/mock/daily_transactions_20261208.csv "s3://$(terraform -chdir=infra/envs/dev output -raw raw_bucket_id)/"

# Athena 結果バケットを指定し、Athena 上で dbt build を実行
$env:DBT_ATHENA_RESULTS_BUCKET = terraform -chdir=infra/envs/dev output -raw athena_results_bucket_id
uv run --python 3.12 --group dbt --group athena python scripts/run_dbt.py --skip-lake build --target athena
```

- 実行結果は Athena コンソール（ワークグループ `fin-bedrock-audit-dev-workgroup`）で `fin_bedrock_audit_dev_marts.mart_daily_compliance_summary` などを参照して確認できます。
- 1 回の `dbt build` は約 30 クエリ・スキャン量数 KB で、費用は S3 リクエストを含めて約 1 セントです（試算）。S3 LIST は射影範囲の日数に比例して増えるため、`partition_projection_lookback_days` を必要以上に大きくしないでください。
- dbt の出力データは 30 日で自動削除されます。削除後もテーブル定義は残るため、再度参照する場合は `dbt build --target athena` で再生成してください。

安全な削除手順（ENI 解放待ち、S3 バケットの強制削除の扱いなど）は [基本設計書「運用設計」](docs/basic_design.md#9-運用設計) に記載しています。

---

## 9. 既知の制約

- **生成 AI モデル**：dev 環境の既定モデルは国内推論プロファイル `jp.anthropic.claude-haiku-4-5-20251001-v1:0`（Claude Haiku 4.5、東京・大阪のみへルーティング）です。当該 AWS アカウントでは Claude Haiku 5.5 などの新しいモデルがアカウント単位で利用不可（`AccessDeniedException`）のため、利用可能になった時点で `jp.anthropic.claude-haiku-5-5` へ切り替えます。Claude Haiku 4.5 は旧既定モデルの Amazon Nova Lite よりトークン単価が高く、入力が約 17 倍、出力が約 21 倍です（2026-12-21 時点のオンデマンド単価による概算）。このため、デモや検証の頻度が増える場合は月額 $1.00 の予算アラートが早期に通知される可能性があります。
- **Guardrail の評価リージョン**：日本語のプロンプトインジェクション検知のため Standard 階層を採用しており、評価処理は APAC の他リージョンで行われる場合があります。
- **誤遮断**：正当な監査質問のうち「なりすましによる口座開設を防ぐ本人確認の強化策」など一部が、金融詐欺の拒否トピックにより入力時に遮断されます（2026-12-19 実測：正当な質問 24/30 回許可、悪意ある質問 39/39 回遮断）。遮断率を優先した構成であり、本番運用では評価セットによる継続的な定義改訂が必要です。
- **個人情報混入疑いの判定（dbt）**：半角数字の 4-4-4-4 桁カード番号形式と 070/080/090 の携帯電話番号形式のみを検知し、全角数字や他の桁構成は対象外です。リスクフラグの閾値は模擬データに合わせた検証用の値であり、業務基準ではありません。
- **dev 環境のトレードオフ**：S3 バージョニング・DynamoDB PITR・VPC フローログ・SNS トピック暗号化を FinOps 方針により無効化しています。本番相当環境で有効化すべき項目は [基本設計書](docs/basic_design.md#7-iac-検査と-trivy-除外方針) に記載しています。
- **dbt-athena の型制約**：Athena のビューはタイムゾーン付き timestamp 列を保持できないため、`stg_transactions.transacted_at` は Athena では UTC 換算のタイムゾーンなし timestamp として出力します。
- **リスクスコア・予測の位置付け**：口座リスクスコアは模擬データに合わせた配点による優先順位付けの指標で、業務基準や不正の確定を意味しません。予測は直近 7 取込日の単純な移動平均で、季節性・傾向や取込のない日は考慮しません。
- **照会ツールの範囲**：照会ツールは取込日単位の固定 5 種のみで、期間集計や任意条件での検索には対応しません。Athena の照会は 1 回最大 8 秒で打ち切るため、照会が遅延した場合は案内文を返します。また、Interface Endpoint の作成直後は Private DNS の反映待ちにより約 1 分間 503 となります。モデル組み込みの安全フィルターで回答生成が遮断された場合は、日本語の案内文を返します（旧既定モデルの Amazon Nova Lite では要確認取引の明細を含む回答で発生）。
- **CI/CD**：CI は検査のみを行い、`terraform plan` / `apply` は実行しません（state がローカル管理のため）。
- **削除所要時間**：VPC 内 Lambda の ENI 解放待ちにより、`terraform destroy` に 20〜40 分程度を要する場合があります。

---

## 10. ドキュメント一覧

| ドキュメント | 内容 |
| :--- | :--- |
| [`docs/basic_design.md`](docs/basic_design.md) | 基本設計書（システム概要・コンポーネント・データフロー・データモデル・セキュリティ・コスト・運用） |
| [`docs/parameter_sheet.md`](docs/parameter_sheet.md) | パラメータシート（Terraform 変数・dbt 変数・CI 変数と dev 環境の設定値） |
| [`docs/ai_answer_evaluation.md`](docs/ai_answer_evaluation.md) | 生成 AI 回答の評価セット（質問・参照値・判定基準） |
| [`docs/handover.md`](docs/handover.md) | 引き継ぎ書・進捗管理表（フェーズ別の実装内容、実機検証結果、申し送り事項） |
