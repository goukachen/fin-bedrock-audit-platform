# Phase 10 設計：生成 AI 監査ログ（利用証跡と直接アクセスの検知）

| 項目 | 内容 |
| :--- | :--- |
| 対象ブランチ | `feat/phase10-ai-audit-log` |
| 作成日 | 2026-12-22 |
| 状態 | 承認済み（10A〜10D 完了。dev 環境へ反映済み。検証結果は 7.1 節） |

## 1. 目的

会話 API は監査担当者に取引データの照会結果を回答するため、API 自体の利用状況も監査対象となる。本設計では、次の問いに後から答えられる証跡を残す。

| No | 監査上の問い | 主な証跡 |
| :--- | :--- | :--- |
| Q1 | 誰が、いつ、どの監査データを生成 AI 経由で照会したか | アプリケーション監査イベント |
| Q2 | Guardrail は何を理由に、誰の要求を遮断したか | アプリケーション監査イベント |
| Q3 | 回答はどのモデル・Guardrail バージョンで生成されたか | アプリケーション監査イベント |
| Q4 | 会話 API を経由せずに、モデルや機密データへ直接アクセスした者はいないか | CloudTrail |
| Q5 | 証跡そのものに欠落や改ざんはないか | 受信・完了イベントの突合、CloudTrail のログファイル検証 |

### 1.1 現状の不足

| 既存の記録 | 不足している点 |
| :--- | :--- |
| API Gateway アクセスログ | `sub`・ルート・ステータスは記録するが、照会ツールや遮断理由は分からない。保持期間は 3 日 |
| 会話 API の Lambda ログ | 遮断時の警告とエラーのみで、正常応答・ツール実行の記録がない。保持期間は 3 日 |
| SNS 遮断アラート | 通知であり、集計・検索できる形で残らない |
| DynamoDB 会話履歴 | マスキング済みの本文のみ。遮断された要求とツールの実行内容は保存しない |

## 2. 目標・非目標・アンチゴール

| 区分 | 内容 |
| :--- | :--- |
| 目標 | Q1〜Q5 に Athena の SQL で回答できる。証跡に会話本文・個人情報を含めない。Interface Endpoint が無効でも証跡を記録できる |
| 非目標 | リアルタイム検知、SIEM 連携、特定の法令・ガイドラインへの準拠の証明、会話 API から監査ログを照会する機能 |
| アンチゴール | マスキング前の本文を証跡として永続化すること、常時課金の高コストリソースの追加、証跡を残せないまま回答を返すこと |

## 3. 前提とする AWS の仕様

2026-12-22 に AWS 公式ドキュメントで確認した。方式選定の根拠となる点を示す。

| 仕様 | 本システムへの影響 |
| :--- | :--- |
| Bedrock のモデル呼び出しログの対象は `Converse`・`InvokeModel` 系のみ | 入力 Guardrail（`ApplyGuardrail`）で遮断した要求は Converse に到達しないため、**遮断の証跡が残らない** |
| 同ログの `identity.arn` は呼び出し元の IAM プリンシパル | 全利用者が会話 API Lambda のロールとして記録される。利用者を識別するには `requestMetadata` の付与が必要 |
| 同ログは要求・応答の本文を記録する | 本システムの出力 Guardrail は Converse の後に別途適用するため、**マスキング前のモデル応答が保存される** |
| 同ログの設定はアカウント・リージョン単位 | 同一アカウントの他のワークロードの呼び出しも記録対象となる |
| CloudTrail では `Converse` は管理イベント、`ApplyGuardrail` はデータイベント（`AWS::Bedrock::Guardrail`） | 管理イベントの証跡だけで、会話 API 以外からのモデル呼び出しを検知できる |
| CloudTrail は Athena の `queryString` を `***OMITTED***` として記録する | 照会内容は CloudTrail では分からないため、アプリケーション側で記録する |

## 4. 検討した方式

| 方式 | 概要 | 評価 |
| :--- | :--- | :--- |
| **A. アプリケーション監査イベント＋CloudTrail（推奨）** | 会話 API が本文を含まない構造化イベントを S3 へ直接書き込む。AWS API の操作は CloudTrail で補完する | 遮断・ツール実行・利用者を 1 件のイベントで追跡でき、個人情報を保存しない。会話 API の改修が必要 |
| B. Bedrock モデル呼び出しログ＋CloudTrail | AWS の設定のみで本文を含むログを取得する | 改修は少ないが、3 章のとおり遮断の証跡が残らず、マスキング前の応答が保存される。主証跡には不適 |
| C. CloudWatch Logs から Firehose 経由で S3 へ配信 | Lambda の構造化ログをサブスクリプションフィルターで転送する | 会話 API の改修は A と同程度で、配信用リソースと取込費用が増える。書き込みの失敗を会話 API 側で検知できない |

方式 B のモデル呼び出しログは、本文の保存が業務要件となる場合の追加手段とし、本フェーズでは有効化しない。有効化する場合は、専用バケット・閲覧権限の分離・`requestMetadata` による `request_id` の付与を条件とする。

## 5. 設計

### 5.1 全体構成

```mermaid
flowchart LR
    USER["監査担当者"] --> APIGW["API Gateway"] --> CHAT["会話 API Lambda"]
    CHAT -- "監査イベント<br/>（S3 Gateway Endpoint 経由）" --> AUD[("S3 監査ログ<br/>chat_events/")]
    ADMIN["運用担当者など<br/>会話 API 以外の経路"] --> AWSAPI["Bedrock / S3 / DynamoDB"]
    CHAT --> AWSAPI
    AWSAPI -. "API 操作の記録" .-> CT["CloudTrail"]
    CT --> AUD2[("S3 監査ログ<br/>cloudtrail/")]
    AUD --> GLUE["Glue テーブル"]
    AUD2 --> GLUE
    GLUE --> DBT["dbt（Athena）<br/>監査用 mart"]
```

S3 への書き込みは既存の無料の Gateway Endpoint を経由するため、Interface Endpoint が無効で `503` となる要求も記録できる。

### 5.2 監査イベントの記録タイミング

1 リクエストにつき、受信時と完了時の 2 件を記録する。

```mermaid
sequenceDiagram
    participant API as API Gateway
    participant L as 会話 API Lambda
    participant S3 as S3 監査ログ
    participant X as Guardrail・Bedrock・Athena・DynamoDB

    API->>L: 検証済みクレーム（sub）付きの要求
    L->>S3: request_received を記録
    alt 記録に失敗
        L-->>API: 500（以降の処理を行わない）
    else 記録に成功
        L->>X: 既存の処理
        L->>S3: request_completed を記録（結果・ツール・トークン数）
        alt 記録に失敗
            L-->>API: 500（回答を返さない）
        else 記録に成功
            L-->>API: 応答
        end
    end
```

- 受信イベントを先に記録することで、Lambda のタイムアウトや異常終了も「受信のみで完了がない要求」として検知できる。
- 証跡を残せない場合は回答を返さない（フェイルクローズ）。可用性より証跡の完全性を優先する判断であり、記録失敗時は Lambda ログへ `ERROR` を出力する。
- 完了イベントは会話履歴の保存後に記録する。このため完了イベントの記録に失敗した回答は会話履歴に残る場合があるが、その履歴の取得（`GET /sessions/{session_id}/messages`）も監査対象であり、元の要求は未完了として検知される。
- 対象は `POST /chat` と `GET /sessions/{session_id}/messages`。オーソライザーが拒否した要求（`401`）は Lambda に到達しないため、従来どおり API Gateway アクセスログのみに残る。

**タイムアウト予算**：監査用 S3 クライアントは接続 0.5 秒＋読取 1 秒、再試行なしとする。完了イベントの記録には Lambda タイムアウト（29 秒）と処理期限（27 秒）の差の 2 秒を充て、照会ツールに与える時間を減らさない。受信イベントの所要時間は処理期限に含める。この値で不要な `500` が発生しないことを dev 環境で実測して確定する。

### 5.3 監査イベントの項目

| 項目 | 型 | 受信 | 完了 | 内容 |
| :--- | :--- | :---: | :---: | :--- |
| `schema_version` | string | ○ | ○ | `1.0` |
| `event_type` | string | ○ | ○ | `request_received` / `request_completed` |
| `request_id` | string | ○ | ○ | API Gateway の `requestContext.requestId`（アクセスログの `requestId` と一致）。値がない直接呼び出しでは `direct-<UUID>` を採番する |
| `occurred_at` | string | ○ | ○ | 記録日時（UTC、ISO 8601） |
| `user_sub` | string | ○ | ○ | 検証済み JWT クレーム `sub` |
| `route` | string | ○ | ○ | `POST /chat` など、定義済みのルートキー（未定義のルートは `unknown`） |
| `session_id` | string | | ○ | 形式検証を通過したセッション ID（不正な場合は null） |
| `outcome` | string | | ○ | 下表の結果区分 |
| `http_status` | int | | ○ | 応答ステータス |
| `latency_ms` | bigint | | ○ | 受信から完了までの処理時間 |
| `message_length` | int | | ○ | 入力の文字数（本文は記録しない） |
| `input_masked` / `output_masked` | boolean | | ○ | Guardrail によるマスキングの有無 |
| `blocked_categories` | array&lt;string&gt; | | ○ | 遮断の検知種別（検知した値は記録しない） |
| `input_guardrail` / `output_guardrail` | string | | ○ | 適用した Guardrail の `ID:バージョン`（未適用時は null） |
| `model_id` | string | | ○ | 推論プロファイル ID（モデル未呼び出し時は null） |
| `converse_request_ids` | array&lt;string&gt; | | ○ | Converse の AWS リクエスト ID（CloudTrail との突合用） |
| `input_tokens` / `output_tokens` | bigint | | ○ | 1 リクエスト内の Converse の合計 |
| `tool_calls` | array&lt;struct&gt; | | ○ | `name`、`arguments`、`status`（succeeded / rejected / failed / timed_out）、`row_count`、`query_execution_ids` |

**結果区分（`outcome`）**

| 値 | 条件 |
| :--- | :--- |
| `answered` | 回答を生成した（処理時間・往復回数の上限、モデルの安全フィルターによる案内文を含む） |
| `blocked_input` / `blocked_output` | 入力・出力の Guardrail で遮断した |
| `history_returned` | 会話履歴を返却した |
| `invalid_request` | 入力検証エラー（`400`・`404`） |
| `unavailable` | Bedrock へ接続できない（`503`） |
| `error` | 想定外のエラー（`500`） |

**記録しない情報**：利用者の入力、モデルの応答、ツールの照会結果、Guardrail が検知した値、トークン本体、例外メッセージ。

`tool_calls.arguments` には、`tools.py` の検証を通過した引数（`date`・`flag_type`・`min_level`・`limit`）のみを記録する。検証で拒否した引数はモデルが生成した任意の文字列を含み得るため記録せず、未定義のツール名は `unknown` に置き換える。

### 5.4 監査ログバケット

| 項目 | 設計 |
| :--- | :--- |
| 名称 | `fin-bedrock-audit-dev-audit-logs-<AWS_ACCOUNT_ID>` |
| キー | `chat_events/dt=YYYY-MM-DD/<request_id>_<received\|completed>.json`（`dt` は受信日時の JST 日付。完了イベントも受信時と同じ `dt` を使用。`request_id` は URL エンコードし、区切り文字の混入を防ぐ）、`cloudtrail/AWSLogs/...`、`athena-results/`（監査専用ワークグループの出力） |
| 共通設定 | 既存バケットと同じ（パブリックアクセス 4 項目遮断、SSE-S3、バケット所有者強制、TLS 強制） |
| 保持期間 | dev は 30 日（変数 `audit_log_retention_days`）。本番は社内規程に基づき年単位で設定する |
| 会話 API の権限 | `chat_events/*` への `s3:PutObject` のみ。読み取り・削除は付与しない |
| 上書き防止 | 条件付き書き込み（`If-None-Match: *`）を使用し、バケットポリシーで `chat_events/` への条件なしの書き込みを拒否する |
| CloudTrail の権限 | サービスプリンシパルに限定し、`aws:SourceArn` で対象の証跡を指定する |

dev 環境では管理者による削除を技術的には防止できない。本番相当環境では S3 Object Lock とログ専用アカウントへの分離により対応する。

### 5.5 CloudTrail

| 対象 | 種別 | 検知したい事象 |
| :--- | :--- | :--- |
| 全 API の管理操作 | 管理イベント（読み取り・書き込み） | 会話 API のロール以外からの `Converse`・`InvokeModel`、Guardrail・IAM・バケットポリシーの変更、証跡の停止 |
| raw・quarantine バケットのオブジェクト | データイベント | マスキング前の備考欄を含むデータの直接参照 |
| 会話履歴テーブル | データイベント | 会話 API を経由しない履歴の参照 |
| 監査ログバケットの `chat_events/`・`athena-results/` | データイベント | 監査イベントの参照・削除、監査用 mart と照会結果の直接参照 |

- 本システムで作成する証跡は 1 本とし、ログファイルの検証を有効化する。管理イベントを記録する場合は全リージョンを対象にする（IAM などグローバルサービスの変更を記録するため）。データイベントのみの場合は、対象リソースが東京リージョンにのみ存在するため単一リージョンとする。
- `cloudtrail/` プレフィックスはデータイベントの対象外とし、証跡の配信自体が新たなイベントを生む循環を避ける。
- 管理イベントは最初の 1 本目の証跡のみ無料のため、apply 前に既存の証跡の有無を確認する。既存の証跡がある場合は、本証跡をデータイベントのみに限定し、管理イベントは既存の証跡を参照する（変数 `existing_management_trail_bucket` に配信先バケット名を指定する）。
- **確認結果（2026-12-22）**：対象アカウントには、全リージョンの管理イベントを記録する証跡が既に存在した。このため dev 環境では本証跡をデータイベントのみとする。既存の証跡は Terraform の管理対象外で、ログファイルの検証は無効である。
- 配信はリアルタイムではない。本設計は日次の事後確認を目的とする。

### 5.6 分析（Glue・dbt）

| 種別 | 名称 | 粒度・内容 |
| :--- | :--- | :--- |
| Glue テーブル | `chat_audit_events` | JSON、パーティション `dt`（パーティション射影。範囲は保持日数＋2 日） |
| Glue テーブル | `cloudtrail_data_events` | CloudTrail の JSON（本システムの証跡）、リージョン・日付のパーティション射影（日付の範囲は保持日数＋2 日） |
| Glue テーブル | `cloudtrail_management_events` | 同上。管理イベントの配信先（既存の証跡がある場合はそのバケット）を参照する。両テーブルの参照先が同じ場合があるため、利用側で `eventcategory` を条件に指定する |
| staging | `stg_chat_audit_events`、`stg_cloudtrail_events` | 型変換、日時の JST 変換、必要な列の抽出 |
| mart | `mart_ai_audit_requests` | リクエスト単位。受信・完了を結合し、完了がなければ `is_incomplete` を真とする（Q1〜Q3・Q5） |
| mart | `mart_ai_usage_daily` | 日付 × 利用者。要求数、遮断数、遮断率、ツール別の照会回数、トークン数 |
| mart | `mart_direct_access_events` | モデル・機密データ・会話履歴・監査ログへの操作と、統制設定（証跡・Guardrail・IAM・バケットポリシーなど）の変更（Q4）。会話 API・検証 Lambda のロールは正規の処理に該当する操作のみを除外し、想定外の操作は残す。対象を特定できないデータイベントは未分類（`unclassified_data_access`）として残す |

- 監査用 mart は既存の `<prefix>_marts` と分離した `<prefix>_audit_marts` に作成する。会話 API のロールには権限を付与しない。
- 監査ログの照会と監査用 mart の構築には、専用の Athena ワークグループ（`<prefix>-audit-workgroup`）を使用し、出力先を監査ログバケットの `athena-results/` とする。既存ワークグループは出力先を強制しており、照会結果と dbt のテーブルデータがいずれも `query-results/` に保存される。会話 API のロールは同プレフィックスを読み取れるため、共用すると Glue の権限を分けても S3 上のデータを参照できてしまう。
- dbt による Athena の照会結果の書き込みや `terraform` の操作など、正当な管理操作も `mart_direct_access_events` に現れる。不正の確定ではなく確認対象の一覧と位置付け、説明文に明記する。Athena が照会の過程で行う S3 への操作は大量に発生するため、`is_via_athena` 列で区別する。Athena を使った監査ログの閲覧も確認対象であることから、行自体は除外しない。
- ローカル（DuckDB）では模擬イベントを生成して同じモデルを検証する。模擬データには遮断、未完了、直接アクセスの事例を含める。
- `stg_cloudtrail_events` は `event_id` 単位で重複配信を除去し、Athena では直近 30 日の配信日のみを参照する（変数 `cloudtrail_lookback_days`）。
- Athena では専用ターゲット `athena_audit` で構築する。監査用モデルは `athena`、取引系モデルは `athena_audit` ではそれぞれ無効となり、出力先の取り違えを防ぐ。
- データテスト：`request_id` の一意性、`outcome`・`event_type` の `accepted_values`、「受信件数 = 完了件数 + 未完了件数」の突合、受信のない完了イベントが 0 件であること。

**照会例（Q1：高リスク口座を照会した利用者）**

```sql
select r.user_sub, r.received_at_jst, t.arguments."date" as target_date, t.row_count
from mart_ai_audit_requests as r
cross join unnest(r.tool_calls) as x (t)
where r.partition_date = date '2026-12-21'
  and t.name = 'get_account_risk_ranking'
  and t.status = 'succeeded';
```

`user_sub` と氏名の対応は証跡へ複製せず、必要時に権限を持つ担当者が Cognito で確認する。

### 5.7 会話 API の変更（`src/chat_api/`）

| ファイル | 変更 |
| :--- | :--- |
| `audit.py`（新規） | イベントの組み立てと S3 への書き込み。リクエストごとに生成し、グローバル変数に状態を持たない |
| `handler.py` | 受信・完了の記録、結果区分の判定、記録失敗時の `500` 応答 |
| `assistant.py` | Converse のトークン数・リクエスト ID を、リクエスト単位の記録オブジェクトへ逐次追記する（後続の処理が失敗しても照会の事実を失わないよう、戻り値では返さない） |
| `tools.py` | 検証済み引数、件数、Athena の実行 ID を同じ記録オブジェクトへ追記する |

会話 API の外部仕様（リクエスト・レスポンスの形式）は変更しない。

### 5.8 閲覧権限の分離

監査ログを会話 API の照会ツールへ追加しない。現在の認可は全利用者が同一権限であり、追加すると監査担当者が互いの利用状況を閲覧できてしまうためである。提供する場合は、Cognito グループによる管理者権限の導入を前提とする。

## 6. 費用見積もり（dev 環境）

| 項目 | 見積もり（月額） |
| :--- | :--- |
| 監査イベント（1 リクエスト 2 件の PUT、数 KB） | $0.01 未満 |
| CloudTrail 管理イベント（既存の証跡を参照し、重複して記録しない） | 追加費用なし |
| CloudTrail データイベント（10 万件あたり $0.10） | 監査用 mart を毎日 1 回構築する場合は約 $0.03（1 回あたり最大約 1,100 件の実測に基づく）。構築しない場合は $0.01 未満 |
| CloudTrail のログ・ダイジェストの S3 書き込みと保存 | $0.05 未満（単一リージョン・データイベントのみの概算。利用がない時間もダイジェストが配信される）。本証跡で全リージョンの管理イベントも記録する場合は $0.1〜0.2 程度 |
| Athena（監査用 mart の構築・照会） | 毎日 1 回構築する場合は約 $0.04（1 回あたり課金対象 約 250 MB の実測に基づく） |
| 監査用 mart の構築に伴う S3 リクエスト（監査ログバケット・結果バケットの LIST・PUT） | 毎日 1 回構築する場合は約 $0.07（1 回あたり約 500 件の実測に基づく） |
| 監査用 mart の構築に伴うパーティションの S3 LIST | 毎日 1 回構築する場合は約 $0.4（1 回あたり約 2,600 件の試算。CloudTrail は 18（データイベント 1 リージョン＋管理イベント 17 リージョン）× 32 日 × 4 照会、監査イベントは 34 日 × 約 9 照会）。リージョン数・保持日数に比例するため、いずれかを変更する場合は再試算する。本番環境で保持日数を年単位とする場合は、射影の範囲を保持日数と分けて設定するか、照会時に日付条件を必須とする |

監査用 mart を毎日 1 回構築する場合で合計 $0.5〜0.6 程度、構築しない場合で $0.05 程度であり、月額上限 $1.00 の範囲内を見込む。構築に伴う費用は 1 回あたり約 $0.02 であり、毎日の構築は必須としない。当初の見積もり（1 回あたり約 $0.005、月額 $0.2 程度）は、既存の証跡のバケットに対する LIST を含んでいなかったため訂正した。CloudTrail は変数 `enable_cloudtrail` で無効化できるようにする。単価は 2026-12-22 に AWS の料金 API（東京リージョン）で確認した。

## 7. 受け入れ条件

| No | 条件 |
| :--- | :--- |
| 1 | 正常応答・入力遮断・出力遮断・入力検証エラー・`503`・履歴取得のそれぞれで、受信・完了イベントが各 1 件記録される |
| 2 | 模擬の氏名・電話番号・カード番号を含む入力を行っても、監査イベントに本文および検知値が含まれない |
| 3 | 受信・完了いずれの記録に失敗した場合も、回答を返さず `500` を返す。受信の記録に失敗した場合は Bedrock・Athena を呼び出さない |
| 4 | 会話 API のロールで監査イベントの読み取り・上書き・削除ができない |
| 5 | 会話 API 以外のロールによる Converse の呼び出しが `mart_direct_access_events` に現れる |
| 6 | DuckDB と Athena の双方で dbt のモデル・テストが成功する |
| 7 | 照会ツールを使用する既存の質問例が、従来どおり処理期限内に応答する |

### 7.1 検証結果（2026-12-22、dev 環境）

| No | 結果 | 確認方法と残る制約 |
| :--- | :--- | :--- |
| 1 | 出力遮断を除き確認 | 正常応答・入力遮断・入力検証エラー・`503`・履歴取得の 24 要求で、受信・完了イベントが各 1 件記録された。出力遮断は単体テストのみで確認 |
| 2 | 確認 | 模擬の氏名・電話番号・メールアドレスを含む入力で、監査イベントに本文・検知値が含まれないことを確認。カード番号は単体テストのみで確認 |
| 3 | 受信の記録失敗のみ実機で確認 | 同じリクエスト ID を再使用し、受信イベントの書き込みが拒否されて `500` となることを確認。完了の記録失敗と、Bedrock・Athena を呼び出さないことは単体テストで確認 |
| 4 | 上書きは実機、読み取り・削除はシミュレーターで確認 | 上書きは実機で拒否された（会話 API のロールは `PreconditionFailed`、条件なしの書き込みは管理者でも `AccessDenied`）。読み取り・削除の拒否は IAM ポリシーシミュレーターで確認 |
| 5 | 確認 | IAM ユーザーによる Converse の直接呼び出しが `model_invocation` として現れた。原本の読み取り・複製、会話履歴の読み取りも検知した |
| 6 | 確認 | 監査用モデル・テストは Athena で 30 件、ローカルは全体で 84 件が成功。Athena の集計値（要求数・トークン数・ツール照会回数）は S3 上の監査イベントと一致 |
| 7 | 5 種類中 3 種類のツールで確認 | `get_daily_compliance_summary`・`list_flagged_transactions`・`get_account_risk_ranking` を使用する 2 問が 5.0 秒と 8.4 秒で応答し、記録された実行 ID は Athena の照会履歴と一致した。`get_quarantine_reason_summary`・`get_risk_forecast` は本フェーズでは実機未確認。Interface Endpoint の作成直後に行った同じ 2 問では、Athena への接続タイムアウトにより 3 回の照会がすべて失敗し、`failed` として記録された（時間をおいた再実行で成功） |

- **走査量**：監査用 Workgroup の照会は最大約 7.7 MiB で、上限 100 MiB に対して余裕がある。
- **データイベント数**：監査用モデルの構築・テスト 1 回につき約 600〜1,100 件（約 $0.001）が発生する。ログの蓄積に伴い増加する。検証時の一覧 3,251 件のうち 3,087 件が Athena 経由であったため、`is_via_athena` を追加した。
- **記録形式**：`CopyObject` は複製元・複製先の双方の ARN が記録され、`sensitive_object_access` に分類される。拒否された操作には `AccessDenied` などのエラーコードが記録される。

## 8. 実装手順

| ステップ | 内容 | AWS への変更 |
| :--- | :--- | :--- |
| 10A | 監査イベントの実装と単体テスト（`src/chat_api/`） | なし |
| 10B | 監査ログバケット、CloudTrail、Glue テーブル、IAM の Terraform 定義 | なし（`plan` まで） |
| 10C | 模擬イベントの生成、dbt モデル・テスト | なし |
| 10D | dev 環境への apply と受け入れ条件の検証、関連文書の更新 | あり（事前に変更内容と費用を提示し、承認を得る） |

10A のコードは環境変数 `AUDIT_LOG_BUCKET` を必須とし、10B のバケットに依存するため、dev 環境へは 10D で同時に反映する。

## 9. 既知の制約

- オーソライザーが拒否した要求は監査イベントに含まれず、アクセスログの保持期間（3 日）を過ぎると確認できない。
- 会話本文は会話履歴（30 日）にのみ存在する。監査ログの保持期間を延長しても、期限後に本文は確認できない。
- `session_id` は形式のみを検証するため、利用者が番号などを指定した場合はその値が記録される。監査相談画面は UUID を採番するため通常は発生しない。
- S3 への書き込みが読取タイムアウトとなった場合、完了イベントが実際には保存され、利用者には `500` が返っていても `answered` と記録されることがある。
- Athena の照会開始がタイムアウトした場合、実行 ID のない `failed` として記録されるが、照会が開始されている可能性がある。CloudTrail の `StartQueryExecution` で補完して確認する。
- 往復回数の上限到達後にモデルが要求したツールは、実行も記録もしない（データの照会は発生しない）。
- 遮断後のアラート通知で想定外の例外が発生した要求は `error` となる。遮断の集計では `blocked_categories` も併用する。
- 遮断された要求は、本文を復元できない（個人情報保護を優先した意図的な制約）。
- 1 リクエスト 2 オブジェクトのため、要求数が大幅に増えると小さなファイルが増加する。その場合は Firehose による集約、または日次の Parquet 変換を検討する。
- 管理イベントを既存の証跡で記録する場合、そのログの改ざん検知（ログファイルの検証）と保持期間は既存の証跡の設定に依存する。本システムの保証範囲は、本証跡が記録するデータイベントに限る。
- `mart_direct_access_events` の対象は列挙した操作に限る。IAM ユーザーの作成など、一覧にない管理操作は `stg_cloudtrail_events` を直接照会して確認する。監査用 mart の構築・テスト自体も、`chat_events/` と `athena-results/` への操作として記録される。
- アクセスポイント経由の操作が CloudTrail にどのように記録されるかは未確認である。対象リソースの ARN でも判定し、特定できない場合は未分類として残す。
- 証跡の作成直後（約 3 分間）に行った操作の一部は、データイベントとして記録されなかった。約 1 時間後に再確認しても配信されておらず、配信の遅延ではないと判断した（原因は未確定。同じ操作を数分後に再実行した際は記録された）。証跡を作成・再作成した直後は、検知できない時間帯があるものとして扱う。
- 管理イベントの配信先に既存の証跡を使用する場合、他のワークロードのログも走査対象となる。走査量がワークグループの上限（100 MiB）を超えると構築が失敗する（2026-12-22 時点の走査量は最大約 7.7 MiB）。
- Trivy で検出される CloudTrail の CMK 暗号化は、基本設計書 7.2 節の規則に従い理由を併記して除外する。

## 10. 参考資料

- [Monitor model invocation using CloudWatch Logs and Amazon S3](https://docs.aws.amazon.com/bedrock/latest/userguide/model-invocation-logging.html)
- [Monitor Amazon Bedrock API calls using CloudTrail](https://docs.aws.amazon.com/bedrock/latest/userguide/logging-using-cloudtrail.html)
- [Log Amazon Athena API calls with AWS CloudTrail](https://docs.aws.amazon.com/athena/latest/ug/monitor-with-cloudtrail.html)
- [Validating CloudTrail log file integrity](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-log-file-validation-intro.html)
- [AWS CloudTrail pricing](https://aws.amazon.com/cloudtrail/pricing/)
