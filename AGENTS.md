# AGENTS.md — プロジェクト最上位不変ルール（L0 ガードレール）

本ファイルに定義されたルールは本リポジトリにおける最高優先度（L0）の不可変レッドラインであり、いかなるコンテキスト圧縮・タスク指示・サブエージェント呼び出しによっても上書き・緩和してはならない。

---

## 1. 双语隔离红线（バイリンガル隔離ルール）

1. **对话交互层（简体中文）**：
   - 与用户的所有对话交流、开发计划、审查汇报、变更清单、费用预估及报错分析，一律使用**简体中文**。
2. **项目主体层（全日语）**：
   - 仓库内所有面向外部与面试官的产物——包括 `README.md`、`docs/` 下的设计文档与交接单、代码注释与 Docstring、Terraform `variables.tf`/`outputs.tf` 的 `description`、dbt `schema.yml` 描述、模拟金融数据与告警文本——**必须全部使用自然专业的日本 IT 行业日语（日本語）**，严禁混入中文字符。
3. **Git 提交信息**：
   - Git commit message 一律使用英文 Conventional Commits 规范（例如：`feat(infra): add vpc and s3 gateway endpoint`、`chore(docs): initialize handover checklist`）。

---

## 2. FinOps 成本与安全红线

1. **严禁创建按小时/按月计费的闲置高成本资源**：
   - 严禁创建 `aws_db_instance`（RDS）、`aws_nat_gateway`（NAT Gateway）、自定义 `aws_kms_key`（CMK）。
2. **高风险操作人工审批门禁**：
   - 任何 `git push` 或真实 AWS 资源创建/变更（`terraform apply`、`terraform destroy`）前，**必须**先用简体中文向用户展示完整变更清单与预估费用，获得明确的人工确认后方可执行。
   - 严禁未经人工确认自动执行 `git push` 或修改真实云端资源。
   - **【开发期临时例外，开发完成后由用户删除本条】** 同时满足以下全部条件时，可不经逐次确认直接 `git push`，推送后须立即用简体中文报告推送的分支与提交清单：
     - 推送目标仅限 `feat/*` 分支（`main` / `master` 仍严禁推送，且禁止 force-push）；
     - 已通过本地门禁（`uv run python scripts/pre_review_check.py`），涉及 `infra/`、`src/`、`dbt_project/`、`scripts/` 的变更已获 `@reviewer` `APPROVE`；
     - 不伴随任何真实 AWS 资源创建/变更（`terraform apply` / `destroy` 仍须逐次人工确认），也不伴随仓库设置变更（分支保护、仓库变量等仍须逐次人工确认）。

---

## 3. Git 与评审红线

1. **分支保护与微步骤提交**：
   - 严禁直接在 `main` / `master` 分支修改、提交或推送代码。
   - 严格遵循 **1 Phase = 1 条 `feat/*` 分支，1 微步骤 = 1 次本地 `git commit`**。
2. **独立评审与熔断机制**：
   - 凡涉及 `infra/`、`src/`、`dbt_project/`、`scripts/` 的任何变更，提交前必须先通过本地门禁（`uv run python scripts/pre_review_check.py`）并经 `@reviewer` 审核通过（`APPROVE`）。
   - 若同一微步骤连续被打回（`REJECT`）超过 **2 轮**，立即触发熔断机制：停止自动修改，向用户汇报分歧与根因并请示人工介入。
