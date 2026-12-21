---
trigger: model_decision
description: 変更範囲に応じた 2 段階の自動開発・レビューワークフロー（軽量パスまたは 4 フェーズの完全フローを自動選択）
---

# 変更規模に応じた自動開発ワークフロー

現在のタスクが対象とするファイルの範囲に応じて、次の 2 つのパスのいずれかを自動的に選択して実行する。開発者への報告と状態の更新は、すべて `AGENTS.md` に定める簡体字中国語の対話規約に従う。

---

## パス A：軽量パス（ドキュメントのみの変更）

**適用条件**：`README.md` および `docs/` 配下の Markdown ドキュメントのみを変更し、`infra/`・`src/`・`dbt_project/`・`scripts/`・`.github/workflows/` には一切触れない場合。

**手順**：

1. `git status` を確認し、対応する `feat/*` または `fix/*` ブランチ上にいることを確かめる（`main` / `master` 上での直接の修正・コミットは禁止）。
2. ドキュメントを作成・修正する。
3. 次の 2 点を確認する。
   - 外部・面接官向けのドキュメント（`README.md`、`docs/`）がすべて自然で専門的な日本の IT 業界の日本語で記述され、中国語が残っていないこと。
   - Markdown の見出し階層・表・コードブロック・リンクの書式が正しいこと。
4. ローカルで `git commit` を実行する（英語の Conventional Commits 形式）。**`git push` の自動実行は禁止する**（`AGENTS.md` の暫定例外に該当する場合を除く）。

---

## パス B：4 フェーズの完全フロー（コード・インフラ・スクリプト・CI の変更）

**適用条件**：`infra/`・`src/`・`dbt_project/`・`scripts/`・`.github/workflows/` に関わる追加・変更がある場合は、**必ず**本フローを適用する。

### フェーズ 1：ブランチとコンテキストの確認

1. `git status` と `git branch` を実行し、当該フェーズに対応する `feat/*` または `fix/*` ブランチ上にいることを確認する。
2. `docs/handover.md` の `Next Step` と現在のステップの目標を照合し、一度に 1 ステップのみに集中する。

### フェーズ 2：実装とローカルゲート（`@coder`）

1. `@coder` が現在のステップの目標、`AGENTS.md`、`.agents/rules/aws-fin-guardrails.md` に厳密に従って実装と単体テストを行う。
2. ローカルの事前ゲートスクリプトを実行する。

   ```powershell
   uv run python scripts/pre_review_check.py
   ```

3. 証拠先行の契約に従い、`changed_files`・`verification_commands`・`verification_results`（元の出力全文と `exit_code`）・`unverified_items` を整理し、`@reviewer` にレビューを依頼する。

### フェーズ 3：独立レビューと修正ループ（`@reviewer`）

1. `@reviewer` が `git diff`、リポジトリの規約、`pre_review_check.py` の元の出力のみに基づいて独立に監査する。
2. レビュー結果が `REJECT` の場合：
   - `@coder` は `REJECT` で指摘された具体的な問題のみを修正し、ローカルゲートを再実行してから再度レビューを依頼する。
   - **サーキットブレーカー**：レビューと修正のループは最大 **2 回**とする。連続して 2 回を超えて差し戻された場合は直ちに中断し、問題の詳細を開発者に報告して人手の判断を仰ぐ。
3. レビュー結果が `APPROVE` となった後にのみフェーズ 4 に進む。

### フェーズ 4：引き継ぎ書の更新とローカルコミット

1. `docs/handover.md`（日本語）を更新する。現在のステップのチェックボックスを付け、状態ラベル（`[実装済み・未検証]`、`[検証済み]` など）と `Next Step` の章を更新する。
2. ローカルで `git commit` を実行する（1 ステップ = 1 回の英語 Conventional Commits 形式のコミット）。
3. **`git push`（`AGENTS.md` の暫定例外に該当する場合を除く）や `terraform apply` の自動実行は禁止する**。今回のコミットの概要と次のステップの提案を開発者に報告し、人手の確認を待つ。
