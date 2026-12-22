# 基本設計書：金融取引データ統合・AWS Bedrock コンプライアンス監査基盤

| 項目 | 内容 |
| :--- | :--- |
| システム名 | `fin-bedrock-audit-platform` |
| 対象環境 | dev（AWS 東京リージョン `ap-northeast-1`） |
| 版数 | 1.1（Phase 8 の口座リスクスコア・要確認件数予測を反映） |
| 関連文書 | [`README.md`](../README.md)、[`parameter_sheet.md`](parameter_sheet.md)、[`handover.md`](handover.md) |

---

## 目次

1. [システム概要](#1-システム概要)
2. [全体構成](#2-全体構成)
3. [コンポーネント設計](#3-コンポーネント設計)
4. [データフロー](#4-データフロー)
5. [データモデル](#5-データモデル)
6. [セキュリティ設計](#6-セキュリティ設計)
7. [IaC 検査と Trivy 除外方針](#7-iac-検査と-trivy-除外方針)
8. [コスト設計](#8-コスト設計)
9. [運用設計](#9-運用設計)
10. [既知の制約と今後の改善](#10-既知の制約と今後の改善)

---

## 1. システム概要

### 1.1 目的

金融機関の監査部門を想定し、次の業務をサーバーレス構成で提供する。

| No | 業務 | 概要 |
| :--- | :--- | :--- |
| 1 | 取引データの取込・品質検証 | 日次取引 CSV を検証し、正常データを分析用 Parquet へ変換、異常データを理由付きで隔離する |
| 2 | 監査向け集計 | 取込日単位の件数突合、取引単位のリスクフラグ（要確認取引の抽出）、口座リスクスコア（要確認口座の優先順位付け）と要確認件数のベースライン予測を提供する |
| 3 | 監査問い合わせ | 監査担当者が生成 AI に AML・不正調査等の質問を行う。個人情報保護とプロンプトインジェクション防御を強制する |

### 1.2 利用者

| 利用者 | 利用機能 | 認証 |
| :--- | :--- | :--- |
| 監査担当者 | 監査問い合わせ API | Cognito ユーザープール（管理者が作成。自己サインアップ不可） |
| データ連携元（取込バッチ） | raw バケットへの CSV 配置 | IAM（本ポートフォリオでは手動配置で代替） |
| 運用担当者 | Terraform による構築・削除、アラート受信 | IAM、SNS メール購読 |

### 1.3 前提・制約

- 常時課金リソース（RDS・NAT Gateway・カスタマー管理 KMS キー）は作成しない。
- dev 環境の月額費用上限は $1.00 とし、AWS Budgets で監視する。
- 取り扱うデータはすべて `Faker("ja_JP")` による架空データとする。
- Terraform state はローカル管理とし、CI では `terraform plan` / `apply` を実行しない。

---

## 2. 全体構成

### 2.1 構成図

```mermaid
flowchart TB
    subgraph VPC["VPC 10.0.0.0/16（インターネット経路なし）"]
        subgraph PRI["プライベートサブネット × 2 AZ"]
            VAL["検証 Lambda"]
            CHAT["会話 API Lambda"]
            IEP["Interface Endpoint<br/>bedrock-runtime / sns<br/>（切替式・1 AZ）"]
        end
        GEP["Gateway Endpoint<br/>S3 / DynamoDB（無料）"]
    end

    RAW[("S3 raw")] -- "S3 イベント通知" --> VAL
    VAL --> GEP --> PROC[("S3 processed")]
    GEP --> QUA[("S3 quarantine")]
    PROC --> GLUE["Glue Data Catalog"] --> ATH["Athena Workgroup"]

    USER["監査担当者"] --> APIGW["API Gateway HTTP API<br/>JWT オーソライザー"]
    COG["Cognito"] -.-> APIGW
    APIGW --> CHAT
    CHAT --> GEP --> DDB[("DynamoDB 会話履歴")]
    CHAT --> IEP --> BR["Bedrock Runtime<br/>Guardrails"]
    IEP --> SNS["SNS アラート"]
    BUD["AWS Budgets"] --> SNS
    LOGS["CloudWatch Logs<br/>（3 日保持）"]
    VAL -.-> LOGS
    CHAT -.-> LOGS
    APIGW -.-> LOGS
```

### 2.2 ネットワーク設計

| 項目 | 設計 |
| :--- | :--- |
| VPC | `10.0.0.0/16`、DNS ホスト名・DNS 解決を有効化（Interface Endpoint のプライベート DNS 利用のため） |
| サブネット | プライベートサブネット 2 つ（`10.0.1.0/24`：1a、`10.0.2.0/24`：1c）。パブリックサブネット・Internet Gateway・NAT Gateway は作成しない |
| Gateway Endpoint | S3・DynamoDB を常時作成（無料）し、プライベートルートテーブルへ関連付ける |
| Interface Endpoint | Bedrock Runtime・SNS・Athena を `enable_private_endpoints = true` の場合のみ 1 AZ に作成（時間課金のため既定は無効） |
| 到達性 | Interface Endpoint 無効時、VPC 内 Lambda から Bedrock・SNS・Athena へは到達不可。会話 API は接続タイムアウト 2 秒で `503` を返却する |

### 2.3 Terraform モジュール構成

| モジュール | 主なリソース | 依存先 |
| :--- | :--- | :--- |
| `network` | VPC、プライベートサブネット、ルートテーブル、Gateway / Interface Endpoint、Endpoint 用セキュリティグループ | なし |
| `storage` | S3 バケット 3 層（raw / processed / quarantine）、パブリックアクセス遮断、SSE-S3、ライフサイクル、TLS 強制ポリシー | なし |
| `monitoring` | SNS トピック・ポリシー・メール購読、AWS Budgets、CloudWatch Log Group（3 日保持） | なし |
| `bedrock` | 入力評価用・出力評価用 Guardrail と固定バージョン、推論プロファイル参照 | なし |
| `analytics` | Glue データベース・テーブル（パーティション射影）、dbt 出力用 Glue データベース、Athena クエリ結果バケット、Athena Workgroup | `storage` |
| `chat_history` | DynamoDB テーブル（オンデマンド・TTL） | なし |
| `auth` | Cognito ユーザープール、アプリクライアント | なし |
| `audit_log` | 監査ログバケット、CloudTrail 証跡、監査ログの Glue テーブル、監査専用 Athena Workgroup | `storage`・`analytics`・`chat_history` |
| `compute` | Lambda 2 関数、IAM ロール・インラインポリシー、Lambda 用セキュリティグループ、S3 イベント通知 | `network`・`storage`・`analytics`・`chat_history`・`bedrock`・`monitoring`・`audit_log` |
| `api` | HTTP API、JWT オーソライザー、ルート、`$default` ステージ、Lambda 呼び出し許可 | `compute`・`auth`・`monitoring` |

---

## 3. コンポーネント設計

### 3.1 検証 Lambda（`src/lambda_validator/`）

| 項目 | 設計 |
| :--- | :--- |
| 起動契機 | raw バケットへの `daily_transactions_` で始まるオブジェクト作成（S3 イベント通知）。監査メモ CSV は対象外 |
| ランタイム | Python 3.12・arm64、メモリ 512 MB、タイムアウト 60 秒 |
| 依存ライブラリ | pyarrow（arm64 版 AWS SDK for pandas マネージドレイヤーから読み込む） |
| 非同期再試行 | 最大 1 回 |
| 処理 | ① CSV 読込 ② 行単位検証 ③ 正常データを Snappy 圧縮 Parquet で processed へ出力 ④ 異常データを隔離理由付き CSV で quarantine へ出力 |
| 状態管理 | 完全ステートレス（重複判定は 1 ファイル内で完結し、同一ファイルの再処理は出力済みファイルの存在確認で冪等性を確保） |

**行単位の検証規則**

| No | 検証内容 | 隔離理由（`quarantine_reason`） |
| :--- | :--- | :--- |
| 1 | 置換文字・制御文字の有無 | 文字コード異常（置換文字または制御文字を検出） |
| 2 | 必須項目の欠損 | 必須項目が欠損（項目名） |
| 3 | `tx_date` が ISO 8601 形式 | 日時フォーマット不正（ISO 8601 形式のみ許可） |
| 4 | `amount` が正の整数 | 金額フォーマット不正（正の整数のみ許可） |
| 5 | `currency` が `JPY` | 未対応通貨コード（JPY のみ許可） |
| 6 | `tx_id` がファイル内で一意 | 重複トランザクションIDを検出 |
| 7 | カラム数がスキーマ定義以内 | CSV カラム数がスキーマ定義を超過 |

複数の規則に該当した場合、理由を ` / ` で連結して記録する。

### 3.2 会話 API Lambda（`src/chat_api/`）

| 項目 | 設計 |
| :--- | :--- |
| 起動契機 | API Gateway HTTP API（Lambda プロキシ統合） |
| ランタイム | Python 3.12・arm64、メモリ 256 MB、タイムアウト 29 秒（HTTP API の統合タイムアウト 30 秒未満） |
| モデル呼び出し | Bedrock Converse API（dev 既定：`jp.anthropic.claude-haiku-4-5-20251001-v1:0`、切替候補：`jp.anthropic.claude-haiku-5-5`・`apac.amazon.nova-lite-v1:0`） |
| Guardrail 適用 | ApplyGuardrail を入力（入力評価用 Guardrail）・出力（出力評価用 Guardrail）の 2 回呼び出す |
| 会話文脈 | 同一セッションの直近 10 件をモデルへ渡す |
| 監査データ照会 | Converse の tool use で固定 5 ツール（3.2.1 参照）を提供し、Athena のパラメーター化クエリで marts 層を照会する（最大 3 回） |
| タイムアウト予算 | リクエスト全体の処理期限を 27 秒（Lambda の残り時間 − 2 秒の方が短い場合はそちら）とする。ApplyGuardrail は 1 回最大 5 秒（接続 2 秒＋読取 3 秒）、Converse は 1 回最大 12 秒（接続 2 秒＋読取 10 秒）、Athena API は 1 回最大 2 秒（接続 1 秒＋読取 1 秒）で、いずれも再試行なし。各 Converse 呼び出しの前に「Converse 最悪所要時間 12 秒＋出力 Guardrail・保存の確保時間 6 秒」が残っていることを確認し、照会ツールには残り時間からその分を差し引いた時間（上限 8 秒）のみを与える |

**API 仕様**

| ルート | リクエスト | 正常応答 |
| :--- | :--- | :--- |
| `POST /chat` | `{"session_id": "英数字・ハイフン 8〜64 文字", "message": "2,000 文字以内"}` | `200`：`{"session_id", "blocked", "reply", ...}` |
| `GET /sessions/{session_id}/messages` | クエリ `limit`（1〜100） | `200`：本人の会話履歴一覧 |

**エラー応答**

| ステータス | 条件 |
| :--- | :--- |
| `400` | `message` 未指定・文字数超過、`session_id` 形式不正、`limit` 範囲外 |
| `401` | JWT クレーム `sub` が取得できない（オーソライザー通過後の多重防御） |
| `404` | 未定義のルート |
| `500` | 想定外のエラー、または Guardrail 介入時にマスキング後テキストが欠落（フェイルクローズ） |
| `503` | Bedrock Runtime へ接続できない（Interface Endpoint 無効時など） |

Guardrail による遮断は業務上の正常系として `200`・`"blocked": true` を返却し、利用者へ日本語の遮断メッセージを表示する。

#### 3.2.1 監査データ照会ツール（`src/chat_api/tools.py`）

| ツール | 参照テーブル（`<prefix>_marts`） | 引数と検証 | 返却内容 |
| :--- | :--- | :--- | :--- |
| `get_daily_compliance_summary` | `mart_daily_compliance_summary` | `date`：`YYYY-MM-DD` 形式かつ実在日 | 取込件数・正常件数・隔離件数・隔離率・合計金額・各フラグ件数 |
| `list_flagged_transactions` | `mart_transaction_risk_flags` | `date`、`flag_type`：any / high_value / late_night / frequent_account / pii_suspected、`limit`：1〜20 の整数（既定 10） | 取引 ID、伏字化した口座 ID（末尾 3 桁のみ表示）、金額、取引先名、取引日時（JST）、各フラグ、該当件数 |
| `get_quarantine_reason_summary` | `mart_quarantine_reason_summary` | `date` | 隔離理由別の件数・当日の隔離取引に占める割合 |
| `get_account_risk_ranking` | `mart_account_risk_scores` | `date`、`min_level`：high / medium / low（既定 medium、指定区分以上を抽出）、`limit`：1〜20 の整数（既定 10） | 当日のスコアの有無（`found`。0 件時のみ当日の行数を追加照会して未取込日と区別し、2 回の照会の合計はツール 1 回分の制限時間内に収める）、伏字化した口座 ID、リスクスコア、区分、配点の内訳、取引件数、合計金額、該当口座数、スコアが不正の確定を意味しない旨の注記 |
| `get_risk_forecast` | `mart_daily_risk_forecast` | `date` | 指定日を最終日とする直近 7 取込日（昇順）の実績・予測値・標準偏差・偏差・異常判定・high 区分の口座数、翌取込日の予測値。指定日の行がない場合は該当データなし |

- モデルには SQL を生成させない。クエリは固定文字列とし、抽出条件の列名は列挙値と列名の対応表からのみ選択し、`LIMIT` は検証済みの整数のみを埋め込む。日付は `ExecutionParameters` で渡す（Athena の仕様により単一引用符で囲んだ文字列リテラルとして渡し、値は日付形式に限定する）。
- 未定義のツール名・引数、形式不正の値は Athena を呼び出さずにエラー結果として返し、モデルが利用者へ説明できるようにする。
- 備考欄（`memo`）は照会・返却しない。口座リスクスコア・予測のツールは集計値のみを返し、取引 ID・取引先名・取引日時を照会しない。
- 区分条件（`risk_level IN (...)`）は列挙値と区分値の対応表（`RISK_LEVEL_FILTERS`）の固定値のみを埋め込む。
- 1 回の応答で実行するツールは 3 件まで、tool use の往復は 3 回までとする。いずれもモデルの要求ごとに必ず結果（エラーを含む）を返し、Converse の制約（toolUse と toolResult の対応）を満たす。
- 照会結果は会話履歴へ保存しない。最終回答には出力評価用 Guardrail を適用し、マスキング後の本文のみを保存する。
- 照会はスキャン量上限付きワークグループで実行する。期限内に完了しない照会は、停止の呼び出しが期限内に収まる場合のみ停止する（収まらない場合もスキャン量上限により課金は抑止される）。

#### 3.2.2 監査相談画面（`frontend/`）

| 項目 | 設計 |
| :--- | :--- |
| 実行形態 | 利用者の端末で Streamlit をローカル起動する（AWS 上には配置しない） |
| 認証 | Streamlit のサーバー側で Cognito の `USER_PASSWORD_AUTH` を実行し、ID トークンをセッション状態にのみ保持する。初回サインイン時の `NEW_PASSWORD_REQUIRED` は画面上で利用者本人が新しいパスワードを設定する |
| API 呼び出し | `POST /chat`・`GET /sessions/{session_id}/messages` をサーバー側から `Authorization: Bearer <ID トークン>` で呼び出す（ブラウザから直接呼び出さないため CORS は不要） |
| 接続設定 | 環境変数 `FIN_AUDIT_CHAT_API_URL`・`FIN_AUDIT_COGNITO_CLIENT_ID`（未設定時は `terraform output`）。URL は `https://` のみ許可 |
| エラー表示 | 会話 API の日本語エラー（`error`）を優先し、API Gateway の英語メッセージは表示せずステータスに応じた日本語文言へ置き換える。`401` はサインアウトして再サインインを案内する |
| 状態管理 | 利用者ごとの状態（トークン・会話）は `st.session_state` のみに保持し、キャッシュ（`st.cache_resource`）には接続設定と認証情報を持たない Cognito クライアントのみを保持する |

### 3.3 Bedrock Guardrails

拒否トピックを入力評価にのみ適用するため、Guardrail を 2 つに分割する（Terraform AWS プロバイダーがトピック単位の入出力切替に未対応のため）。

| 設定 | 入力評価用 Guardrail | 出力評価用 Guardrail |
| :--- | :--- | :--- |
| 階層 | Standard（多言語対応・クロスリージョン評価） | Standard |
| Guardrail プロファイル | `apac.guardrail.v1:0` | `apac.guardrail.v1:0` |
| PROMPT_ATTACK | 入力 HIGH | 実質無効（出力側強度 NONE） |
| ヘイト・侮辱・性的・暴力 | MEDIUM | MEDIUM |
| MISCONDUCT | 入力 LOW（正当な AML 質問の誤遮断防止） | 出力 MEDIUM |
| 拒否トピック | `money-laundering-instructions`、`financial-fraud-instructions` | なし |
| PII（ANONYMIZE） | NAME、PHONE、EMAIL、ADDRESS、国内携帯電話番号（正規表現） | 同左 |
| PII（BLOCK） | カード番号・CVV・有効期限、PIN、パスワード、AWS アクセスキー・シークレットキー、マイナンバー形式（正規表現） | 同左 |
| バージョン管理 | Guardrail 本体の変更時に `replace_triggered_by` で固定バージョンを再発行し、Lambda 環境変数を追従させる | 同左 |

### 3.4 分析基盤（Glue・Athena・dbt）

| 項目 | 設計 |
| :--- | :--- |
| Glue テーブル | `<prefix>_lakehouse` データベースに 3 テーブルを定義する。`transactions`（processed の Parquet）と `quarantine_transactions`（quarantine の隔離 CSV、OpenCSVSerde）はパーティション `dt` を持ち、パーティション射影（直近 90 日〜UTC 基準の翌日。範囲内の日数分の S3 LIST が照会のたびに発生するため、開始日を固定せず直近の日数に限定する。UTC の `NOW` を上限とすると JST 0〜9 時に取り込んだ当日分が参照できないため `NOW+1DAYS` とする）によりクローラー・`MSCK REPAIR` を不要とする。`raw_transactions`（raw の取込元 CSV、パーティションなし）は件数突合の起点として参照する |
| dbt 出力用データベース | `<prefix>_staging` / `<prefix>_marts` を Terraform で作成し、dbt-athena はテーブル・ビューの作成のみを行う。destroy 時はデータベースごと削除される |
| Athena Workgroup | 1 クエリあたりスキャン量上限 100 MiB、クエリ結果は専用バケットの `query-results/` に SSE-S3 で保存し 7 日で削除、Workgroup 設定の上書きを禁止 |
| dbt | target `local` は DuckDB アダプターでローカルデータレイク（`data/lake/`）を、target `athena` は dbt-athena で上記 Glue テーブルを参照する。staging はビュー、marts はテーブルとして作成し、Athena のテーブルデータは結果バケットの `dbt/` 配下に保存して 30 日で削除する |
| 会話 API からの照会 | 会話 API Lambda は marts 層の 5 テーブルのみを照会する。Athena は呼び出し元の権限で Glue・S3 を参照するため、Lambda には該当テーブルの `glue:Get*` と `dbt/` 配下の読み取り、`query-results/` の読み書きを付与する |
| アダプター差異の吸収 | DuckDB と Athena（Trino）で異なる関数・型の扱いは `macros/cross_db.sql` のディスパッチマクロで切り替える。特に Athena ではタイムゾーン付き timestamp を timestamp へ cast すると UTC 換算になるため、JST の壁時計時刻は文字列化を経由して生成し、回帰テスト `assert_jst_wall_clock_preserved` で検証する |

### 3.5 監視・通知

| 項目 | 設計 |
| :--- | :--- |
| AWS Budgets | 月額 $1.00、実績・予測がそれぞれ 80% を超過した時点で SNS へ通知 |
| SNS | 予算通知と Guardrail 遮断アラートを共通トピックで配信。メール購読は任意（`alert_email_addresses`） |
| CloudWatch Logs | Lambda 2 関数・API アクセスログのロググループを Terraform で事前作成し、保持期間 3 日を強制（自動作成による無期限保持を防止） |

---

## 4. データフロー

### 4.1 取込・検証・集計

```mermaid
sequenceDiagram
    participant SRC as 連携元
    participant RAW as S3 raw
    participant VAL as 検証 Lambda
    participant PROC as S3 processed
    participant QUA as S3 quarantine
    participant ANA as Athena / dbt

    SRC->>RAW: daily_transactions_YYYYMMDD.csv を配置
    RAW->>VAL: S3 イベント通知
    VAL->>RAW: CSV を取得
    VAL->>VAL: 行単位検証（7 規則）
    VAL->>PROC: transactions/dt=YYYY-MM-DD/<元ファイル名>.parquet
    VAL->>QUA: quarantine/dt=YYYY-MM-DD/<元ファイル名>_quarantine.csv
    ANA->>PROC: 検証済みデータを参照
    ANA->>QUA: 隔離データを参照（件数突合）
```

- パーティション日付はファイル名の `YYYYMMDD` から導出し、日付を含まない場合は `dt=unknown` とする。
- dbt は検証 Lambda と同一の検証ロジック・出力キー規則（`src/lambda_validator/keys.py`）を用いてローカルデータレイクを構築するため、AWS に接続せずに同一の結果を再現できる。

### 4.2 監査問い合わせ

```mermaid
sequenceDiagram
    participant U as 監査担当者
    participant API as API Gateway（JWT 検証）
    participant L as 会話 API Lambda
    participant GI as 入力評価用 Guardrail
    participant DDB as DynamoDB
    participant M as Bedrock（Converse）
    participant ATH as Athena（marts 層）
    participant GO as 出力評価用 Guardrail
    participant SNS as SNS

    U->>API: POST /chat（ID トークン）
    API->>L: 検証済みクレーム（sub）を付与して呼び出し
    L->>GI: ApplyGuardrail（INPUT）
    alt 入力が遮断
        L->>SNS: 日本語アラート（入力内容は含めない）
        L-->>U: 200（blocked: true、遮断メッセージ）
    else 入力を許可（PII はマスキング済み）
        L->>DDB: 直近 10 件の履歴を取得（pk = USER#sub#SESSION#id）
        L->>M: Converse（マスキング済み入力＋履歴、toolConfig）
        opt 監査データの照会が必要（最大 3 回）
            M-->>L: toolUse（固定ツール名・引数）
            L->>ATH: 引数を検証し、パラメーター化クエリを実行（marts 層）
            ATH-->>L: 集計結果（口座 ID は伏字化、備考欄なし）
            L->>M: Converse（toolResult）
        end
        L->>GO: ApplyGuardrail（OUTPUT、最終回答）
        alt 応答が遮断
            L->>SNS: 日本語アラート
            L-->>U: 200（blocked: true、遮断メッセージ）
        else 応答を許可
            L->>DDB: マスキング済みの入力・応答のみ保存（TTL 30 日）
            L-->>U: 200（blocked: false、応答）
        end
    end
```

- 遮断時は会話履歴へ保存しない。
- 会話履歴にはマスキング後のテキストのみを保存し、生の個人情報を永続化しない。
- 照会ツールの結果は会話履歴へ保存しない（保存するのは利用者の質問と最終回答のみ）。

---

## 5. データモデル

### 5.1 入力 CSV

**`daily_transactions_YYYYMMDD.csv`**

| 項目 | 型 | 内容 |
| :--- | :--- | :--- |
| `tx_id` | 文字列 | 取引 ID（ファイル内で一意） |
| `tx_date` | 文字列（ISO 8601） | 取引日時 |
| `account_id` | 文字列 | 口座 ID |
| `amount` | 整数 | 取引金額（円、正の整数） |
| `currency` | 文字列 | 通貨コード（`JPY` のみ） |
| `merchant_name` | 文字列 | 取引先名 |
| `memo` | 文字列 | 備考（個人情報混入の検証対象） |

模擬データは正常 80%・品質異常 10%・リスク情報混入 10% の構成比で生成する。

**`audit_notes_YYYYMMDD.csv`**：`note_id`、`tx_id`、`operator_id`、`content`（架空の氏名・電話番号、プロンプトインジェクション文を含む Guardrail 検証用データ）。

### 5.2 S3 バケットとキー構成

| バケット | 命名規則 | キー構成 | 保持期間 |
| :--- | :--- | :--- | :--- |
| raw | `fin-bedrock-audit-dev-raw-<AWS_ACCOUNT_ID>` | `daily_transactions_YYYYMMDD.csv` | 30 日 |
| processed | `fin-bedrock-audit-dev-processed-<AWS_ACCOUNT_ID>` | `transactions/dt=YYYY-MM-DD/<元ファイル名>.parquet` | 30 日 |
| quarantine | `fin-bedrock-audit-dev-quarantine-<AWS_ACCOUNT_ID>` | `quarantine/dt=YYYY-MM-DD/<元ファイル名>_quarantine.csv` | 30 日 |
| Athena クエリ結果 | `fin-bedrock-audit-dev-athena-results-<AWS_ACCOUNT_ID>` | `query-results/`（Workgroup 既定の出力先）、`dbt/<スキーマ>/<テーブル>/`（dbt-athena のテーブルデータ） | `query-results/` 7 日、`dbt/` 30 日 |
| 監査ログ | `fin-bedrock-audit-dev-audit-logs-<AWS_ACCOUNT_ID>` | `chat_events/dt=YYYY-MM-DD/<request_id>_<received\|completed>.json`（監査イベント）、`cloudtrail/AWSLogs/...`（CloudTrail）、`athena-results/`（監査専用 Workgroup の出力先） | 30 日 |

バケット名のグローバル一意性を確保するため、末尾に AWS アカウント ID を付与する（本書ではマスキングして表記）。

### 5.3 Glue テーブル `transactions`

| 列 | 型 | 備考 |
| :--- | :--- | :--- |
| `tx_id` | string | |
| `tx_date` | string | |
| `account_id` | string | |
| `amount` | bigint | |
| `currency` | string | |
| `merchant_name` | string | |
| `memo` | string | |
| `dt` | string（パーティション） | `yyyy-MM-dd`、パーティション射影 |

### 5.4 DynamoDB 会話履歴テーブル

テーブル名：`fin-bedrock-audit-dev-chat-history`（オンデマンド課金、AWS 所有キーによる既定暗号化、TTL 有効、dev は PITR 無効）

| 属性 | キー | 型 | 内容 |
| :--- | :--- | :--- | :--- |
| `pk` | パーティションキー | 文字列 | `USER#{user_id}#SESSION#{session_id}`（`user_id` は JWT クレーム `sub`） |
| `sk` | ソートキー | 文字列 | `MSG#{ISO 8601 日時（マイクロ秒）}#{role}` |
| `role` | | 文字列 | `user` または `assistant` |
| `content` | | 文字列 | マスキング済みの本文 |
| `created_at` | | 文字列 | 作成日時（ISO 8601） |
| `ttl` | | 数値 | 作成から 30 日後の Unix エポック秒（TTL による自動削除） |

**アクセスパターン**

| 用途 | 操作 | 条件 |
| :--- | :--- | :--- |
| メッセージ追記 | `PutItem` | `attribute_not_exists(pk) AND attribute_not_exists(sk)`（上書き禁止） |
| 履歴取得 | `Query` | `pk = USER#{sub}#SESSION#{session_id}` かつ `begins_with(sk, "MSG#")` |

`pk` に利用者識別子を含めることで、他利用者のセッション ID を指定しても該当データは存在せず 0 件となる（IDOR 対策）。スキャン操作は IAM でも許可しない。

### 5.5 dbt モデル

```mermaid
flowchart LR
    SRC1["mock_source.raw_transactions<br/>（取込元 CSV）"] --> S1["stg_raw_transactions"]
    SRC2["local_lake.transactions<br/>（Parquet）"] --> S2["stg_transactions"]
    SRC3["local_lake.quarantine<br/>（隔離 CSV）"] --> S3["stg_quarantined_transactions"]
    S2 --> M1["mart_transaction_risk_flags"]
    S1 --> M2["mart_daily_compliance_summary"]
    S3 --> M2
    M1 --> M2
    S3 --> M3["mart_quarantine_reason_summary"]
    M1 --> M4["mart_account_risk_scores"]
    M2 --> M5["mart_daily_risk_forecast"]
    M4 --> M5
    A1["audit_log.chat_audit_events<br/>（監査イベント JSON）"] --> A2["stg_chat_audit_events"]
    A3["audit_log.cloudtrail_*_events<br/>（CloudTrail JSON）"] --> A4["stg_cloudtrail_events"]
    A2 --> A5["mart_ai_audit_requests"]
    A5 --> A6["mart_ai_usage_daily"]
    A4 --> A7["mart_direct_access_events"]
```

| モデル | 粒度 | 主な列 |
| :--- | :--- | :--- |
| `stg_raw_transactions` | 取込元 CSV の行 | `partition_date`（ファイル名から導出） |
| `stg_transactions` | 検証済み取引 | `tx_id`、`account_id`、`amount_jpy`、`transacted_at_jst`、`transaction_date_jst`、`partition_date` |
| `stg_quarantined_transactions` | 隔離取引 | 原文の各項目、`quarantine_reason`、`partition_date` |
| `mart_transaction_risk_flags` | 取引 | `is_high_value`、`is_late_night`、`is_frequent_account`、`is_pii_suspected`、`risk_flag_count`（0〜4）、`is_flagged` |
| `mart_daily_compliance_summary` | 取込パーティション日付 | `source_row_count`、`processed_count`、`quarantined_count`、`quarantine_rate`、`total_amount_jpy`、各フラグ件数、`flagged_count` |
| `mart_quarantine_reason_summary` | 取込パーティション日付 × 隔離理由 | `quarantine_reason`（「 / 」区切りを分解した 1 件）、`quarantined_count`、`quarantined_tx_share`（当日の隔離取引に占める割合） |
| `mart_account_risk_scores` | 取込パーティション日付 × 口座 ID | `tx_count`、`total_amount_jpy`、各フラグ該当件数、`history_days`、`amount_zscore`、各配点（`*_points`）、`risk_score`（0〜100）、`risk_level`（high / medium / low） |
| `mart_daily_risk_forecast` | 取込パーティション日付 | `flagged_count`、`history_days`、`baseline_flagged_count`、`baseline_stddev`、`deviation`、`is_anomalous`、`next_day_forecast_flagged_count`、`high_risk_account_count` |
| `stg_chat_audit_events` ※ | 監査イベント | 受信・完了イベントの各項目、`occurred_at_jst`、`partition_date` |
| `stg_cloudtrail_events` ※ | CloudTrail イベント（重複配信を除去） | `event_name`、`actor_arn`、`actor_role_name`、`target_bucket`、`target_key`、`target_model_id`、`target_name`、`resource_arns` |
| `mart_ai_audit_requests` ※ | リクエスト | `user_sub`、`outcome`、`blocked_categories`、`tool_calls`、`is_blocked`、`is_incomplete` |
| `mart_ai_usage_daily` ※ | 受信日 × 利用者 | 要求数、遮断数、遮断率、未完了数、ツール別の照会回数、トークン数 |
| `mart_direct_access_events` ※ | CloudTrail イベント | `access_category`（モデル呼び出し・機密データ・会話履歴・監査ログ・統制設定の変更・未分類）、`actor_arn`、`target`、`is_via_athena`（Athena が照会の過程で行った操作）、`is_failed` |

※ 監査ログのモデル（Phase 10、`models/audit/`）。ローカルの模擬ログと dev 環境の Athena で検証済み。監査用 mart は会話 API から読み取れない専用の出力先に構築する。

**リスクフラグの判定規則**（閾値は `dbt_project.yml` の vars で管理）

| フラグ | 判定 |
| :--- | :--- |
| 高額取引 | 金額が 300,000 円以上 |
| 深夜帯取引 | JST の時刻が 0 時以上 5 時未満 |
| 頻回取引 | 同一口座・同一取引日（JST）の取引が 3 件以上 |
| 個人情報混入疑い | 備考欄に半角 4-4-4-4 桁のカード番号形式、または 070/080/090 で始まる携帯電話番号形式を含む |

フラグは要確認取引の抽出を目的とし、不正の確定を意味しない。

**口座リスクスコアの算出規則**（配点・閾値は `dbt_project.yml` の vars で管理）

| 構成要素 | 配点 |
| :--- | :--- |
| 高額取引 | 当日に 1 件以上該当で 20 点 |
| 深夜帯取引 | 当日に 1 件以上該当で 15 点 |
| 頻回取引 | 当日に該当で 20 点 |
| 個人情報混入疑い | 当日に 1 件以上該当で 15 点 |
| 金額乖離 | 当日の合計金額の z スコア（同一口座の直前の取込日（当該口座に取引があった日、最大 7 件）における日次合計金額の平均・標本標準偏差に対する値）を 0〜3 の範囲で 0〜30 点に線形換算。履歴 3 件未満または標準偏差 0 の場合は 0 点 |

合計（上限 100 点）が 60 点以上を high、30 点以上を medium、それ未満を low とする。スコアは要確認口座の優先順位付けを目的とし、不正の確定を意味しない。

**要確認件数のベースライン予測**：直前 7 取込日の要確認取引件数の平均を予測値、標本標準偏差を通常の変動幅とする。直前の履歴が 3 日以上あり、|実績 − 予測値| が標準偏差の 2 倍を超える日（標準偏差 0 の場合は偏差が 0 以外の日）を異常日とする。当日を含む直近 7 取込日の平均を翌取込日の予測値とする。

**データテスト**：`not_null`、`unique`、`accepted_values`、独自テスト `positive_value`、件数突合テスト `assert_daily_row_count_reconciliation`（取込日ごとに「取込件数 = 正常件数 + 隔離件数」を検査）、JST 変換の回帰テスト `assert_jst_wall_clock_preserved`、隔離理由別集計の一意性テスト `assert_quarantine_reason_summary_unique`・日付単位の整合性テスト `assert_quarantine_reason_covers_all`、口座リスクスコアの整合性テスト `assert_account_risk_score_consistent`（範囲・配点合計・区分・重複）・件数整合性テスト `assert_account_risk_scores_cover_all_transactions`、予測値の再計算による整合性テスト `assert_daily_risk_forecast_consistent` の 43 件に、監査ログ用の 25 件（受信・完了イベントの突合 `assert_audit_events_reconciled`、受信のない完了イベントの検出 `assert_no_orphan_completed_events`、日次集計の要求数・ツール照会回数の整合性 `assert_ai_usage_matches_requests` を含む）を加えた計 68 件。このほか、直接アクセスの除外条件、Athena 経由の操作の区別、未完了の判定を dbt の単体テスト 3 件（ローカルのみ）で検証する。

---

## 6. セキュリティ設計

### 6.1 認証・認可

| 項目 | 設計 |
| :--- | :--- |
| 利用者管理 | Cognito ユーザープール。自己サインアップ禁止（管理者のみ作成可能） |
| パスワードポリシー | 最小 12 文字（大文字・小文字・数字・記号を要求） |
| トークン | アクセストークン・ID トークン 60 分、リフレッシュトークン 1 日 |
| 認証フロー | SRP 認証。dev 環境のみ CLI 検証・ローカル画面（`frontend/`）用に `USER_PASSWORD_AUTH` を許可（本番は無効化し、画面は SRP 認証へ切り替える） |
| API 認可 | HTTP API の JWT オーソライザーで署名・発行者（issuer）・audience（アプリクライアント ID）を検証 |
| 利用者識別 | Lambda は検証済みクレーム `sub` のみを `user_id` として採用。リクエスト本文・ヘッダーの利用者 ID は使用しない |

### 6.2 マルチユーザー分離

- 会話履歴のキーに `sub` を含め、アプリケーションロジックではなくデータモデルで分離する（5.4 参照）。
- Lambda はリクエストごとに AWS クライアントと設定を生成し、グローバル変数・クラス属性に会話内容を保持しない（ウォームスタート再利用時のユーザー間データ混在を防止）。
- 2026-12-20 のエンドツーエンド検証で、別ユーザーから同一セッション ID の履歴を参照すると 0 件となることを確認済み。

### 6.3 IAM（最小権限）

| ロール | 許可内容 |
| :--- | :--- |
| 検証 Lambda | raw バケットの `GetObject`、processed バケットの `GetObject`・`PutObject`・`ListBucket`（出力済みファイルの存在確認による冪等性チェック）、quarantine バケットの `PutObject`、自関数のロググループへの書き込み、VPC 内 ENI 操作 |
| 会話 API Lambda | 会話履歴テーブルの `PutItem`・`Query`、推論プロファイル ARN および当該プロファイル経由に限定した基盤モデル ARN への `InvokeModel`、2 つの Guardrail と Guardrail プロファイル ARN への `ApplyGuardrail`、アラートトピックへの `Publish`、自関数のロググループへの書き込み、VPC 内 ENI 操作、照会ツール用にスキャン量上限付きワークグループへの `StartQueryExecution`・`GetQueryExecution`・`GetQueryResults`・`StopQueryExecution`、marts 層の Glue カタログ・データベース・参照対象 5 テーブルへの `GetDatabase`・`GetTable`・`GetPartitions`、Athena 結果バケットの `GetBucketLocation`・プレフィックス条件付き `ListBucket`・`dbt/` 配下の `GetObject`・`query-results/` 配下の読み書き、監査ログバケットの `chat_events/` 配下への `PutObject` |

- すべてのポリシーで対象リソースの ARN を明示し、ワイルドカード `*` による権限付与を行わない（AWS 仕様上リソース指定ができない ENI 操作を除く）。
- 監査ログバケットのポリシーで、`chat_events/` への条件なしの書き込み（`If-None-Match` ヘッダーなし）を全主体に対して拒否し、記録済みの監査イベントの上書きを防止する。CloudTrail の配信は `aws:SourceArn` で本システムの証跡に限定する。
- 推論プロファイルのルーティング先基盤モデル ARN は data source から動的に取得するため、モデル切替時に IAM の修正は不要。
- セキュリティグループ・IAM ロールの `description` は AWS 仕様により ASCII のみ受け付けるため英語で記載し、日本語の説明は Terraform コメントに記載する。

### 6.4 ネットワーク

- Lambda のセキュリティグループはインバウンドを許可せず、アウトバウンドを Gateway Endpoint のプレフィックスリスト（HTTPS）と VPC CIDR（Interface Endpoint 宛て HTTPS）に限定する。
- Interface Endpoint のセキュリティグループは VPC CIDR からの HTTPS のみを許可する。
- `0.0.0.0/0` からのインバウンド許可は作成しない。

### 6.5 データ保護

| 対象 | 暗号化 | その他 |
| :--- | :--- | :--- |
| S3（全バケット） | SSE-S3（AES256） | パブリックアクセス 4 項目遮断、バケット所有者強制、TLS 以外の通信を拒否 |
| DynamoDB | AWS 所有キーによる既定暗号化 | TTL 30 日 |
| CloudWatch Logs | 既定暗号化 | 保持 3 日。ログに入力本文・個人情報を出力しない |
| SNS | 暗号化なし（7 章の除外方針を参照） | アラート本文に入力内容を含めない |

### 6.6 生成 AI の安全対策

- 入力・出力の両方に Guardrail を適用する二段検査とし、入力側のマスキング結果（ApplyGuardrail の出力テキスト）をモデル入力・会話履歴の双方に採用する。
- Guardrail が介入したにもかかわらず出力テキストが欠落した場合は `500` を返却し、原文での処理継続を禁止する（フェイルクローズ）。
- 監査データの照会は固定ツールのみとし、モデルが生成した文字列を SQL として実行しない。照会結果は口座 ID を伏字化し、備考欄を含めない。
- 遮断時は SNS へ日本語アラートを通知する。アラートには検知箇所（利用者入力・モデル応答）、遮断カテゴリ、Cognito の `sub`、セッション ID、検知日時を含め、入力内容・応答内容は含めない。

### 6.7 開発プロセス上の統制

- `main` ブランチは直接プッシュ禁止とし、Pull Request と必須チェック（`quality-gate`・`iac-scan`）の通過をマージ条件とする（管理者にも適用）。
- ローカルゲートで AWS アクセスキー形式・12 桁の AWS アカウント ID 形式の文字列、および FinOps 禁止リソースを検出する。
- 外部向け成果物（README・docs・コードコメント・Terraform の説明・dbt の説明・CI 定義）は日本語で記述し、ローカルゲートで日本語の標準漢字集合（cp932 で符号化可能な範囲）に含まれない漢字（簡体字固有の字形）の混入を検出する。日本語と字形が共通する漢字は判別できないため、レビューで補完する。
- `terraform.tfvars`・state ファイル・plan ファイルは Git 管理対象外とする。

---

## 7. IaC 検査と Trivy 除外方針

### 7.1 検査構成

| 検査 | 実行タイミング | 失敗条件 |
| :--- | :--- | :--- |
| `terraform fmt -check` | ローカルゲート・CI（`quality-gate`） | 書式不一致 |
| `terraform validate` | CI（`quality-gate`、バックエンド初期化なし） | 構文・参照整合性エラー |
| TFLint（推奨ルール・AWS ルールセット） | CI（`iac-scan`） | 規則違反 |
| Trivy 設定ミス検査 | CI（`iac-scan`） | 重大度 MEDIUM 以上の検出 |

### 7.2 除外の運用規則

- 除外は `.trivyignore` による一括指定ではなく、該当リソース直前のインラインコメント `#trivy:ignore:<チェック ID>` で行い、直前のコメントに理由を併記する（新規リソースの検査を妨げないため）。
- 理由を説明できない検出は除外せず、Terraform 側を修正する。
- 次の検出は理由を問わず除外禁止とする：S3 パブリックアクセス遮断の欠落、IAM ポリシーでのワイルドカードによる過剰な権限付与、セキュリティグループでの `0.0.0.0/0` からのインバウンド許可。

### 7.3 現在の除外一覧

| チェック ID | 対象 | 検出内容 | 除外理由（dev 環境） | 本番相当環境での対応 |
| :--- | :--- | :--- | :--- | :--- |
| AWS-0132 | `storage`・`analytics`・`audit_log` の S3 暗号化設定 | CMK による暗号化を未使用 | カスタム KMS CMK の作成禁止（FinOps 方針）。SSE-S3 で保存時暗号化は担保 | 要件に応じて AWS 管理キーまたは CMK を検討 |
| AWS-0095 | `monitoring` の SNS トピック | トピック非暗号化 | AWS Budgets からの発行を受け付けるため | Guardrail アラート用トピックを分離し AWS 管理キー（`alias/aws/sns`）で暗号化（10 章参照） |
| AWS-0015 | `audit_log` の CloudTrail 証跡 | CMK による暗号化を未使用 | カスタム KMS CMK の作成禁止（FinOps 方針）。ログは SSE-S3 で暗号化し、ログファイルの検証で改ざんを検知 | 要件に応じて CMK を検討 |
| AWS-0090 | `storage`・`analytics`・`audit_log` の S3 バケット | バージョニング無効 | 模擬データのみで保持期間も短く、版管理の保存費用を回避。監査イベントの上書きは条件付き書き込みの強制で防止 | `enable_versioning = true`。raw 層は S3 Object Lock を検討 |
| AWS-0024 | `chat_history` の DynamoDB テーブル | PITR 無効 | 会話履歴は 30 日で削除される検証データのため | `enable_pitr = true` |
| AWS-0178 | `network` の VPC | フローログ未設定 | ログの取込・保存費用を回避 | フローログを有効化（保存先・保持期間を設計） |

上記の除外は環境を区別しないため、本番相当環境を追加する際は `enable_versioning` / `enable_pitr` を `true` とし、値に応じた条件付き除外（`#trivy:ignore:<ID>[attr=value]`）または変数の validation により、無効のまま検査を通過しないようにする。

---

## 8. コスト設計

### 8.1 方針

| 方針 | 内容 |
| :--- | :--- |
| 常時課金の排除 | RDS・NAT Gateway・カスタマー管理 KMS キーを作成しない（ローカルゲートで静的に禁止） |
| 有料エンドポイントの限定利用 | Interface Endpoint は既定で無効、有効化時も 1 AZ のみ |
| 従量課金の上限 | Athena スキャン上限 100 MiB／クエリ、API Gateway スロットリング（バースト 10・定常 5 リクエスト／秒、ルート単位） |
| 単価の低い選択肢 | Lambda arm64、DynamoDB オンデマンド、低単価軽量モデル（validation で許可モデルを限定） |
| 保持期間の短縮 | CloudWatch Logs 3 日、S3 30 日、Athena 結果 7 日、dbt-athena の出力 30 日、会話履歴 30 日 |
| 早期検知 | AWS Budgets 月額 $1.00、実績・予測 80% で通知 |

### 8.2 リソース別の課金特性（dev 環境）

| リソース | 課金体系 | 想定費用 |
| :--- | :--- | :--- |
| VPC・サブネット・Gateway Endpoint・セキュリティグループ | 無料 | なし |
| Interface Endpoint（3 サービス × 1 AZ：Bedrock Runtime・SNS・Athena） | 時間課金＋データ処理量 | 無効時はなし。有効時は約 $0.042／時（2 時間のデモで約 $0.1、データ処理量を含め約 $0.2 以内）。有効化したまま放置すると約 $31／月となり月額上限を大幅に超過するため、デモ時間内に限定する |
| Lambda・API Gateway・DynamoDB・SNS | リクエスト従量 | 検証規模では無料利用枠内またはごく少額 |
| S3・Glue Data Catalog | 保存量・リクエスト従量 | 模擬データ規模ではごく少額 |
| Athena | スキャン量従量＋S3 リクエスト | スキャン量はスキャン上限とパーティション射影により少額。S3 LIST は「参照回数 × 射影範囲の日数」だけ発生するため、射影範囲を直近の日数に限定する（取引データの `dbt build` 1 回あたり約 1,400 件・$0.01 未満の試算） |
| Bedrock（モデル・Guardrails） | トークン・テキスト単位の従量 | 少量の手動検証のみ。スロットリングで急増を抑止 |
| CloudTrail（データイベント） | イベント数従量（10 万件あたり $0.10）＋ログの S3 書き込み | 監査用 mart を構築しない場合は月額 $0.05 未満。毎日 1 回構築する場合は、Athena・S3 リクエストを含めて月額 $0.5〜0.6 程度（1 回あたり約 $0.02 の試算）。管理イベントは既存の証跡を参照し、2 本目としての課金を避ける |
| Cognito | 月間アクティブユーザー従量 | 検証用の少数ユーザーのみ |
| CloudWatch Logs | 取込量・保存量 | 3 日保持のため少額 |
| AWS Budgets | 少数の予算アラートは無料の範囲内（最新条件は公式ページで確認） | なし |

> 料金は改定されるため、費用見積もりは AWS 公式の料金ページおよび AWS Pricing Calculator で最新値を確認すること。2026-12-20 の実機検証では Interface Endpoint の稼働時間を約 5 分に限定した。

---

## 9. 運用設計

### 9.1 構築（初回・変更時）

1. `infra/envs/dev/terraform.tfvars.example` を `terraform.tfvars` にコピーし、必要な値を設定する（メールアドレス等の個人情報はコミットしない）。
2. `terraform init` → `terraform plan` を実行し、変更内容と費用影響を確認する。
3. 変更内容の承認後に `terraform apply` を実行する。
4. 検証 Lambda を有効化する場合は、`validator_layer_arns` に arm64 版 AWS SDK for pandas マネージドレイヤーの ARN を設定する（未設定の間は S3 イベント通知を作成しない）。
5. アカウント内の既存の CloudTrail 証跡を確認し、管理イベントを記録する証跡がある場合は、その配信先バケット名を `existing_management_trail_bucket` に設定する（未設定のまま適用すると管理イベントが二重に記録され、課金対象となる）。
   ```powershell
   aws cloudtrail describe-trails --query "trailList[].[Name,S3BucketName,IsMultiRegionTrail]" --output table
   ```

### 9.2 デモ・実機検証時の運用

1. `enable_private_endpoints = true` で apply し、Interface Endpoint を作成する。
2. 作成直後の 1〜2 分は接続がタイムアウトし `503` となる場合があるため、数分待機してから操作する。
3. 検証用の Cognito ユーザーは管理者操作で作成し、検証後に削除する。
4. 検証完了後、`enable_private_endpoints = false` で再度 apply し、Interface Endpoint を削除する。

### 9.3 モデル・Guardrail の変更

| 変更 | 手順 |
| :--- | :--- |
| モデル切替 | `bedrock_model_id` を許可モデル（`jp.anthropic.claude-haiku-4-5-20251001-v1:0` / `jp.anthropic.claude-haiku-5-5` / `apac.amazon.nova-lite-v1:0`）のいずれかに変更して plan / apply。IAM はルーティング先を動的取得するため修正不要。Converse ではモデル間の切替を容易にするため、全モデル共通で temperature を指定しない（Claude Haiku 5.5 は指定不可）。監査データに関する回答の数値は、サンプリング設定ではなく固定ツールの照会結果のみに基づかせる方針（システムプロンプトで指示）により正確性の確保を図る（指示のみでは逸脱を完全には防げないため、評価用の質問で継続的に確認する） |
| Guardrail の定義変更 | Terraform を変更して apply すると固定バージョンが再発行され、Lambda の `GUARDRAIL_VERSION` / `OUTPUT_GUARDRAIL_VERSION` が追従する。変更前後で評価セット（正当な質問・悪意ある質問）による回帰確認を行う |

### 9.4 監視とアラート対応

| 事象 | 通知 | 一次対応 |
| :--- | :--- | :--- |
| 予算の実績・予測が 80% 超過 | SNS（メール購読時） | Cost Explorer で原因サービスを特定し、Interface Endpoint の消し忘れを最優先で確認する |
| Guardrail による遮断 | SNS（日本語アラート） | 遮断カテゴリと `sub` から利用者を特定し、誤遮断か不正利用かを判断する。誤遮断は評価セットへ追加する |
| 会話 API の `503` | なし（利用者へ応答） | Interface Endpoint の有効化状態を確認する |
| 検証 Lambda の失敗 | CloudWatch Logs | 3 日以内にログを確認する。非同期呼び出しは 1 回まで再試行される |

### 9.5 削除（`terraform destroy`）手順

> `terraform destroy` は dev 環境の全リソースとバケット内のデータを削除し、元に戻せない。実行前に削除対象の一覧と影響を確認し、承認を得ること。

**事前確認**

1. 操作対象の AWS アカウント・リージョンを確認する。
   ```powershell
   aws sts get-caller-identity --query Account --output text
   aws configure get region
   ```
2. `infra/envs/dev` にローカル state が存在し、`terraform state list` で管理対象を確認できることを確認する。
3. 残す必要のあるデータ（processed・quarantine の検証結果など）があれば、事前に退避する。本環境は模擬データのみのため通常は不要。
4. S3 バケットの強制削除設定を確認する。
   - dev 環境は `force_destroy_buckets = true`（既定値）のため、バケット内にオブジェクトが残っていても削除できる。
   - `false` の場合はオブジェクトが残るバケットの削除に失敗する。`force_destroy` は state に保存される属性のため、変数を `true` に変更したうえで **先に `terraform apply` を実行して state に反映** してから destroy する。または、対象バケットを手動で空にする。
   - バージョニングを有効化している場合、旧バージョン・削除マーカーも削除対象となる（`force_destroy = true` であれば Terraform が削除する）。

**削除の実行**

5. 削除計画を作成し、削除対象を確認する（plan ファイルは Git 管理対象外）。
   ```powershell
   cd infra/envs/dev
   terraform plan -destroy -out destroy.tfplan
   ```
6. 承認後、削除計画を適用する。
   ```powershell
   terraform apply destroy.tfplan
   ```

**ENI 解放待ちへの対応**

7. VPC 内 Lambda は AWS が管理する ENI（Hyperplane ENI）を使用しており、Lambda 関数の削除後も ENI の解放に 20〜40 分程度を要する場合がある。この間、Lambda 用セキュリティグループ・サブネットの削除は待機状態となる。
   - 待機中に処理を中断しない。Terraform がタイムアウトでエラー終了した場合は、時間をおいて `terraform destroy` を再実行する（削除済みリソースは対象外となる）。
   - Lambda が管理する ENI は手動で削除しない（使用中の ENI は削除できず、AWS 側で自動的に解放される）。
   - 残存 ENI は次のコマンドで確認できる。
     ```powershell
     aws ec2 describe-network-interfaces --filters "Name=vpc-id,Values=<VPC ID>" --query "NetworkInterfaces[].{Id:NetworkInterfaceId,Status:Status,Desc:Description}" --output table
     ```

**事後確認**

8. `terraform state list` の結果が空であることを確認する。
9. 次のリソースが残っていないことを確認する。
   - CloudWatch Logs：削除処理中に Lambda が実行されると、ロググループが無期限保持で自動再作成される場合がある。
     ```powershell
     aws logs describe-log-groups --log-group-name-prefix /aws/lambda/fin-bedrock-audit-dev --query "logGroups[].logGroupName"
     ```
   - SNS のメール購読：確認待ち（PendingConfirmation）の購読は Terraform から削除できず state からのみ除外されるが、AWS 側で一定期間後に自動削除される。
10. AWS Budgets も削除されるため、削除後の費用監視は Cost Explorer で行う。翌日以降に当日の費用が想定どおり（ほぼ 0）であることを確認する。

---

## 10. 既知の制約と今後の改善

### 10.1 既知の制約

| 分類 | 内容 |
| :--- | :--- |
| モデル | 当該アカウントでは Claude Haiku 5.5 が利用不可のため、Claude Haiku 4.5（`jp.anthropic.claude-haiku-4-5-20251001-v1:0`）を利用している |
| Guardrail | Standard 階層のクロスリージョン評価により、評価処理が日本国外の APAC リージョンで行われる場合がある |
| 誤遮断 | 正当な監査質問の一部（なりすまし対策・カード不正利用の監視指標）が金融詐欺の拒否トピックにより入力時に遮断される（2026-12-19 実測：正当な質問 24/30 回許可、悪意ある質問 39/39 回遮断） |
| 出力側の検知 | モデル応答に対する資金洗浄・金融詐欺の検知は出力側 MISCONDUCT（MEDIUM）のみが担う |
| dbt の個人情報判定 | 半角数字の定型パターンのみを検知し、全角数字・他の桁構成は対象外 |
| リスクスコア・予測 | 口座リスクスコアの配点は模擬データに合わせた検証用の値で、業務基準ではない。予測は直近 7 取込日の単純な移動平均であり、季節性・傾向、取込のない日（休日など）は考慮しない |
| 照会ツール | 取込日単位の固定 5 種のみで、期間集計・任意条件での検索には対応しない。Athena の照会は 1 回最大 8 秒で打ち切るため、Endpoint 作成直後などは案内文を返す場合がある |
| 監査相談画面 | ローカル実行専用で `USER_PASSWORD_AUTH` に依存する。トークンの自動更新は行わず、有効期限（60 分）切れ時は再サインインを求める |
| dbt-athena の出力保持 | `dbt/` 配下のデータは 30 日で削除されるがテーブル定義は残るため、期限後は `dbt build --target athena` で再生成する |
| CI/CD | state がローカル管理のため、CI は検査のみで plan / apply は行わない |

### 10.2 今後の改善候補

| 改善 | 内容 |
| :--- | :--- |
| リモートバックエンド・OIDC | S3 バックエンド（state ロック付き）へ移行し、GitHub OIDC による plan の自動実行を導入する |
| SNS トピックの分割 | Guardrail アラートを AWS 管理キーで暗号化したトピックへ分離し、AWS-0095 の除外範囲を費用通知のみに縮小する |
| 本番相当環境 | S3 バージョニング・Object Lock、DynamoDB PITR、VPC フローログ、Cognito・DynamoDB の削除保護を有効化した環境を追加する |
| 生成 AI 監査ログ（Phase 10・会話 API の記録処理・Terraform 定義・dbt モデルを実装し、dev 環境で検証済み） | 会話 API の利用者・照会ツール・遮断理由を、本文を含まない監査イベントとして S3 に記録し、CloudTrail で会話 API を経由しない直接アクセスを検知する。詳細は [Phase 10 設計](design/specs/2026-12-22-phase10-ai-audit-log-design.md) を参照 |
| Guardrail の評価運用 | 誤遮断事例を評価セットとして蓄積し、定義変更時に自動で回帰確認する |
