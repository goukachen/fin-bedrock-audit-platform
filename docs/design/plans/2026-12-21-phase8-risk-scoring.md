# Phase 8 口座リスクスコアリング・ベースライン予測 実装計画

> 本計画は設計書（`docs/design/specs/2026-12-21-phase8-risk-scoring-design.md`）に基づく実装手順書です。各タスクはチェックボックス（`- [ ]`）で進捗を管理します。

**目標：** 口座 × 取込日の 0〜100 点リスクスコアと、日次要確認件数の移動平均ベースライン予測を dbt で算出し、会話 API の固定ツールと監査相談画面から照会できるようにする。

**構成：** 模擬データを複数日・継続口座付きで生成し、dbt に mart 2 本（`mart_account_risk_scores`・`mart_daily_risk_forecast`）を追加する。会話 API に固定 SQL のツール 2 本を追加し、compute モジュールの Glue 権限対象テーブルへ 2 本を加える。

**技術スタック：** Python 3.12+ / uv、dbt（DuckDB・dbt-athena）、Terraform（AWS プロバイダー 6.x）、Streamlit、pytest / moto。

**設計書：** `docs/design/specs/2026-12-21-phase8-risk-scoring-design.md`

## 全体の制約

- リポジトリ内の成果物（コメント・Docstring・dbt yml・Terraform description・UI 文言・文書）はすべて日本語。簡体字の混入禁止（ローカルゲート 7 項目目で検出）。
- コミットメッセージは英語 Conventional Commits、末尾に `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。1 タスク = 1 コミット。
- `infra/`・`src/`・`dbt_project/`・`scripts/`・`frontend/` を含むコミットの前に `PYTHONIOENCODING=utf-8 uv run python scripts/pre_review_check.py` 全項目 PASS と独立レビュー `APPROVE`。同一タスクで REJECT が 2 回を超えたら停止して利用者に報告。
- RDS・NAT Gateway・カスタム KMS キーを作らない。新規 AWS リソースを作らない。
- 12 桁 AWS アカウント ID は文書・出力で `<AWS_ACCOUNT_ID>` に伏字化。利用者のメールアドレスを書かない。
- `--days 1`（既定）の模擬データ出力は従来とバイト単位で同一。
- 配点：高額 20、深夜帯 15、頻回 20、個人情報混入疑い 15、金額乖離 最大 30（z 0〜3 を線形換算、3 以上は 30）、合計上限 100。区分：60 以上 high、30 以上 medium、それ未満 low。
- z スコア：同一口座の直前 7 件の取込日（当該口座に取引があった日、当日を除く）の日次合計金額の平均・標本標準偏差に対する値。履歴 3 件未満または標準偏差 0 で NULL（乖離点 0）。
- 予測：直前 7 取込日の `flagged_count` 平均を `baseline_flagged_count`、標本標準偏差を `baseline_stddev`。`is_anomalous` は直前履歴 3 日以上かつ |偏差| > 2 × 標準偏差（標準偏差 0 の場合は偏差 ≠ 0）。`next_day_forecast_flagged_count` は当日を含む直近 7 取込日の平均。
- 新ツールは取引明細（取引先名・取引日時・取引 ID）を返さない。口座 ID は既存 `mask_account_id` で伏字化。スコアは不正の確定ではない旨をツール説明に明記。
- Windows の Git Bash では inline python heredoc 不可。一時スクリプトは作業用ディレクトリにファイルとして作成して実行する。

## レビューの重点

1. 口座の履歴が 0〜2 件・標準偏差 0（同額取引のみ）の口座：z スコア NULL・乖離点 0 で、0 除算エラーや NULL スコアにならない → タスク 2 の `assert_account_risk_score_consistent`（`risk_score` not_null・範囲）と小規模フィクスチャ検証。
2. 取込日が 1 日しかない環境（CI・既存 dev 状態）：forecast の baseline 列が NULL、`is_anomalous` が false で build・テストが通る → タスク 3 の not_null 対象から baseline 列を外し、`is_anomalous` を not_null とする。
3. `get_risk_forecast` で指定日の行がない（未来日・未取込日）：Athena の結果があっても指定日が含まれなければ「該当データなし」を返す → タスク 4 `test_risk_forecast_reports_not_found_when_date_missing`。
4. `min_level`・`limit` の不正値（"HIGH"、"高"、0、21、真偽値、文字列の "5"）は Athena を呼ばずに拒否 → タスク 4 の既存パラメータ化テストへ追加。
5. 既存の 1 日分模擬データが残っている作業環境でゲートを実行した場合も複数日データが追加生成される → タスク 1 `test_ensure_mock_transactions_generates_missing_history`。

---

### タスク 1： 模擬データの複数日生成とゲートの生成対象追加

**対象ファイル：**
- 変更：`scripts/generate_mock_data.py`
- 変更：`scripts/pre_review_check.py`（`_ensure_mock_transactions`）
- 新規：`src/tests/test_generate_mock_data.py`
- 変更：`src/tests/test_pre_review_check.py`

**インターフェース：**
- 提供：CLI `--days N`（既定 1、1 以上の整数。0 以下は終了コード 2）。`--date` は最終日。
- 提供：`generate_daily_series(end_date: str, days: int, total_count: int, seed: int) -> dict[str, tuple[list[dict], list[dict]]]`（日付 `YYYYMMDD` → (取引, 監査メモ)）。
- 提供：定数 `RECURRING_ACCOUNT_POOL_SIZE = 20`、`RECURRING_ACCOUNT_RATIO = 0.3`、`SPIKE_ACCOUNT_COUNT = 2`、`SPIKE_EXTRA_TX = 4`、スパイク取引の金額範囲 `450000〜500000`。
- 提供：ゲートは `data/mock/daily_transactions_20261208.csv`（`--date 20261208`）と、`20261109〜20261207` の 29 ファイル（`--date 20261207 --days 29`）のうち欠けているものがあれば生成する。

- [ ] **ステップ 1：** 変更前のコードで `uv run python scripts/generate_mock_data.py --date 20261208 --output-dir <scratch>` を実行し、2 ファイルの SHA-256 を記録してテストの期待値に使う。
- [ ] **ステップ 2：失敗するテストを書く**（`src/tests/test_generate_mock_data.py`）
  - `test_single_day_output_is_unchanged`：`main(["--date","20261208","--output-dir",tmp])` の 2 ファイルの SHA-256 が ステップ 1 の値と一致。
  - `test_multi_day_generates_consecutive_files`：`--date 20261207 --days 29` で `daily_transactions_20261109.csv`〜`_20261207.csv` の 29 ファイルと同数の監査メモが生成される。
  - `test_multi_day_has_recurring_accounts`：29 日分で 5 日以上出現する口座 ID が 10 以上存在。
  - `test_multi_day_embeds_spikes`：最終日と 15 日目（`days >= 15` の場合）に、同一口座で金額 450,000 以上の取引が 4 件以上ある口座が 2 口座存在。
  - `test_multi_day_is_reproducible`：同一引数で 2 回生成した結果が一致。
  - `test_days_must_be_positive`：`--days 0` で終了コード 2。
- [ ] **ステップ 3：** `uv run pytest src/tests/test_generate_mock_data.py -v` → 新規テストが FAIL（`--days` 未定義）。
- [ ] **ステップ 4：実装**。`--days 1` は従来の処理経路をそのまま使う。`--days >= 2` では日ごとに `random.Random(f"{seed}:{date}")` と `fake.seed_instance(seed * 100000000 + int(date))` を用い、正常取引の口座 ID を確率 0.3 でシード固定の継続口座プール（20 口座、`random.Random(seed)` から生成）から選ぶ。スパイク対象はプール先頭 2 口座、スパイク日は最終日と 15 日目、各日に正常取引として 4 件を追加（tx_id は連番を継続）。モジュール Docstring に複数日生成を追記。
- [ ] **ステップ 5：ゲートのテストと実装**。`test_ensure_mock_transactions_generates_missing_history`：`data/mock` に 20261208 のみ存在する偽ルートで、`_run_subprocess` が `--date 20261207 --days 29` 付きで 1 回呼ばれる（20261208 は再生成しない）。すべて存在する場合は呼ばれない。
- [ ] **ステップ 6：** `uv run pytest src/tests -q` が全件 PASS、`PYTHONIOENCODING=utf-8 uv run python scripts/pre_review_check.py` が全項目 PASS（dbt build は 30 日分のデータで通過）。
- [ ] **ステップ 7：** 独立レビュー → `APPROVE` 後にコミット `feat(scripts): generate multi-day mock data with recurring accounts`。

### タスク 2： dbt mart `mart_account_risk_scores`

**対象ファイル：**
- 変更：`dbt_project/dbt_project.yml`（vars 追加）
- 新規：`dbt_project/models/marts/mart_account_risk_scores.sql`
- 変更：`dbt_project/models/marts/_marts.yml`
- 新規：`dbt_project/tests/assert_account_risk_score_consistent.sql`
- 新規：`dbt_project/tests/assert_account_risk_scores_cover_all_transactions.sql`

**インターフェース：**
- 参照：`mart_transaction_risk_flags`（`partition_date`、`account_id`、`amount_jpy`、`is_*`）。
- 提供：vars `risk_points_high_value: 20`、`risk_points_late_night: 15`、`risk_points_frequent_account: 20`、`risk_points_pii_suspected: 15`、`risk_points_amount_deviation_max: 30`、`risk_zscore_cap: 3`、`risk_history_window: 7`、`risk_history_min_days: 3`、`risk_level_high_min: 60`、`risk_level_medium_min: 30`。
- 提供：列 `partition_date`(date)、`account_id`、`tx_count`、`total_amount_jpy`、`high_value_count`、`late_night_count`、`frequent_account_count`、`pii_suspected_count`、`history_days`、`amount_zscore`(double, NULL 可)、`high_value_points`、`late_night_points`、`frequent_account_points`、`pii_suspected_points`、`amount_deviation_points`(double)、`risk_score`(double, 0〜100)、`risk_level`（`high`/`medium`/`low`）。

- [ ] **ステップ 1：** 2 つの singular テストを書く。`assert_account_risk_score_consistent`：`risk_score` が NULL・0 未満・100 超、または `least(各点の合計, 100)` との差が 1e-9 を超える行、`risk_level` と閾値の不一致行を返す。`assert_account_risk_scores_cover_all_transactions`：取込日ごとの `sum(tx_count)` と `mart_transaction_risk_flags` の件数の不一致を返す。
- [ ] **ステップ 2：** `uv run --group dbt python scripts/run_dbt.py build` → 参照先モデルなしで FAIL。
- [ ] **ステップ 3：** モデルを実装。口座 × 取込日に集計 → `window` 関数（`partition by account_id order by partition_date rows between 7 preceding and 1 preceding`）で `avg`・`stddev_samp`・`count` → z スコアと点数。`_marts.yml` に日本語の説明と `unique_combination` 相当（既存の流儀に合わせ singular テストまたは `dbt_utils` を使わない方式）・`not_null`・`accepted_values` を追加し、説明に「優先順位付けのための指標であり不正の確定ではない」を明記。DuckDB / Athena で関数差異がある場合のみ `cross_db.sql` にマクロを追加。
- [ ] **ステップ 4：** dbt build 全件 PASS。30 日分データでスパイク口座 2 口座が最終日に `high` であることを `dbt show`（または一時スクリプト）で確認し、結果をレビュー依頼に記載。
- [ ] **ステップ 5：** ゲート PASS → 独立レビュー `APPROVE` → コミット `feat(dbt): add account risk score mart`。

### タスク 3： dbt mart `mart_daily_risk_forecast`

**対象ファイル：**
- 新規：`dbt_project/models/marts/mart_daily_risk_forecast.sql`
- 変更：`dbt_project/models/marts/_marts.yml`
- 新規：`dbt_project/tests/assert_daily_risk_forecast_consistent.sql`

**インターフェース：**
- 参照：`mart_daily_compliance_summary.flagged_count`、タスク 2 の `mart_account_risk_scores.risk_level`。
- 提供：列 `partition_date`、`flagged_count`、`history_days`、`baseline_flagged_count`(double, NULL 可)、`baseline_stddev`(double, NULL 可)、`deviation`(double, NULL 可)、`is_anomalous`(boolean, not null)、`next_day_forecast_flagged_count`(double)、`high_risk_account_count`(bigint)。

- [ ] **ステップ 1：** singular テストを書く：`is_anomalous` が仕様の判定式と一致しない行、`history_days < 3` なのに `is_anomalous` が真の行、`next_day_forecast_flagged_count` が当日を含む直近 7 日平均と一致しない行を返す。
- [ ] **ステップ 2：** dbt build → FAIL を確認。
- [ ] **ステップ 3：** モデルを実装（ウィンドウ `rows between 7 preceding and 1 preceding` と `rows between 6 preceding and current row`）。`_marts.yml` に説明（季節性・トレンド非考慮の単純な移動平均である旨）と `unique`/`not_null`（`partition_date`・`flagged_count`・`is_anomalous`・`next_day_forecast_flagged_count`・`high_risk_account_count`）。
- [ ] **ステップ 4：** dbt build 全件 PASS。1 日分データのみのローカルレイクでも PASS することを一時ディレクトリで確認。
- [ ] **ステップ 5：** ゲート PASS → 独立レビュー `APPROVE` → コミット `feat(dbt): add daily risk forecast mart`。

### タスク 4： 会話 API の照会ツール 2 本と画面の質問例

**対象ファイル：**
- 変更：`src/chat_api/tools.py`
- 変更：`src/chat_api/assistant.py`（`TOOL_SYSTEM_PROMPT` にスコアは不正の確定ではない旨を追記する場合のみ）
- 変更：`src/tests/test_chat_tools.py`
- 変更：`frontend/app.py`（`SUGGESTIONS`、キャプション）
- 変更：`src/tests/test_frontend.py`（必要な場合）

**インターフェース：**
- 提供：`TOOL_ACCOUNT_RISK_RANKING = "get_account_risk_ranking"`、`TOOL_RISK_FORECAST = "get_risk_forecast"`、`RISK_LEVEL_FILTERS = {"high": ("high",), "medium": ("high","medium"), "low": ("high","medium","low")}`、`DEFAULT_RISK_RANKING_LIMIT = 10`、`MAX_RISK_RANKING_LIMIT = 20`、`FORECAST_WINDOW_DAYS = 7`。
- `get_account_risk_ranking` 返却：`{"date", "matched_count", "accounts": [{"account_id"(伏字), "risk_score", "risk_level", "points": {...5 項目}, "tx_count", "total_amount_jpy"}], "note"}`。SQL の `risk_level IN (...)` は `RISK_LEVEL_FILTERS` の固定値のみ埋め込む。
- `get_risk_forecast` 返却：`{"date", "next_day_forecast_flagged_count", "days": [直近 7 取込日（昇順）の各列]}`。SQL は `partition_date <= CAST(? AS DATE) ORDER BY partition_date DESC LIMIT 7`、結果に指定日がなければ「該当データなし」のエラー結果。

- [ ] **ステップ 1：テストを書く／更新**：`test_tool_config_defines_exactly_three_fixed_tools` を 5 ツールに更新。`test_account_risk_ranking_masks_account_and_filters_level`（SQL に `risk_level IN ('high', 'medium')`・`LIMIT 10`、`ExecutionParameters == ["'2026-12-07'"]`、返却口座 ID が伏字、SQL に `merchant_name`・`memo`・`tx_id` を含まない）。`test_account_risk_ranking_rejects_invalid_args`（`min_level` "HIGH"・"高"、`limit` 0・21・True・"5"、未知キー → Athena 未呼び出し）。`test_risk_forecast_returns_ascending_window_and_next_day`。`test_risk_forecast_reports_not_found_when_date_missing`。`test_requests_are_valid_for_real_athena_api` に新ツールを追加。
- [ ] **ステップ 2：** `uv run pytest src/tests/test_chat_tools.py -v` → 新規テスト FAIL。
- [ ] **ステップ 3：** 実装。ツール説明は日本語で、スコアが要確認口座の優先順位付けの指標であり不正の確定ではないこと、予測が単純な移動平均であることを明記。既存の検証関数・`_run_query`・`_convert_value` を再利用。
- [ ] **ステップ 4：** 画面の `SUGGESTIONS` に「2026-12-07 のリスクスコア上位の口座を教えて」「2026-12-07 時点の要確認件数の推移と翌日の予測は？」を追加し、キャプションに口座リスクスコア・予測を追記。既存の画面テストが通ることを確認。
- [ ] **ステップ 5：** `uv run pytest src/tests -q` 全件 PASS、ゲート PASS → 独立レビュー `APPROVE` → コミット `feat(chat): add account risk ranking and forecast tools`。

### タスク 5： compute モジュールの照会対象テーブル追加

**対象ファイル：**
- 変更：`infra/modules/compute/variables.tf`（`athena_table_names` の既定値に `mart_account_risk_scores`・`mart_daily_risk_forecast`）
- 変更：`infra/envs/dev/main.tf`（明示的に渡している場合のみ）

- [ ] **ステップ 1：** `terraform -chdir=infra/envs/dev init`（未初期化の場合）→ `terraform -chdir=infra/envs/dev validate` PASS、`terraform fmt -check -recursive infra` PASS。
- [ ] **ステップ 2：** `terraform -chdir=infra/envs/dev plan` を実行し（読み取りのみ）、想定は「0 追加・1〜2 変更・0 削除」（会話 API Lambda の IAM インラインポリシーとコードパッケージ）。新規リソース・削除がないことを確認し結果をレビュー依頼に添付。
- [ ] **ステップ 3：** ゲート PASS → 独立レビュー `APPROVE` → コミット `feat(infra): allow chat api to read risk score marts`。

### タスク 6： 日本語文書の更新

**対象ファイル：**
- 変更：`README.md`、`docs/basic_design.md`（3.2.1 ツール表、5.5 dbt モデル・判定規則・テスト件数、8.2 は変更なし、10.1 既知の制約に予測の単純性・スコアの位置付け）、`docs/parameter_sheet.md`（dbt vars、`athena_table_names` 既定値）、`docs/handover.md`（Phase 8 の項、Next Step、申し送り：複数日データの配置日付と冪等性の注意）

- [ ] **ステップ 1：** 文書を更新し、ゲートの中国語混入チェック PASS、12 桁数字・メールアドレスが含まれないことを確認。
- [ ] **ステップ 2：** コミット `docs: describe phase 8 risk scoring and forecast`（文書のみのためレビューは任意）。

### タスク 7： dev 環境への反映とエンドツーエンド検証（要承認）

- [ ] **ステップ 1：** 変更内容（タスク 5 の plan 結果、S3 への CSV 29 ファイル配置、`dbt build --target athena`、Interface Endpoint の一時有効化と無効化）と費用見積もりを中国語で利用者へ提示し、明示的な承認を得る。承認がなければ本タスクは保留して タスク 8 へ進む。
- [ ] **ステップ 2：** 承認後、`terraform apply`（Lambda・IAM）→ `--date 20261207 --days 29` の CSV を raw バケットへ配置 → 検証 Lambda の処理件数を確認 → `docs/handover.md` 申し送りの手順で `dbt build --target athena`（全件 PASS）。
- [ ] **ステップ 3：** Athena と DuckDB で `mart_account_risk_scores`（high 件数）と `mart_daily_risk_forecast`（異常日）の一致を確認。
- [ ] **ステップ 4：** Endpoint を有効化し、画面または API から新ツール 2 本の質問を行い、回答の数値と mart の一致を確認 → Endpoint 無効化。結果を `docs/handover.md` に追記してコミット `docs(handover): record phase 8 dev verification`。

### タスク 8： プッシュ・PR・CI 確認

- [ ] **ステップ 1：** ゲート全項目 PASS を再確認し、`git push -u origin feat/phase8-risk-scoring`（`AGENTS.md` の開発期例外の条件を満たすことを確認、満たさなければ利用者に確認）。
- [ ] **ステップ 2：** `gh pr create --base main`（日本語の説明、末尾に生成元表記）。
- [ ] **ステップ 3：** `quality-gate`・`iac-scan` の通過を確認し、中国語で報告。
