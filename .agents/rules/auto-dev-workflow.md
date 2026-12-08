---
trigger: model_decision
description: 轻重分级自动化开发与评审工作流（按改动范围自动选择轻量路径或完整 4 阶段流）
---

# 轻重分级自动化开发工作流

根据当前任务涉及的文件范围，自动匹配以下两条路径之一执行。所有面向用户的汇报与状态更新必须遵循 `AGENTS.md` 中的简体中文交互规范。

---

## 路径 A：轻量路径（纯文档变更）

**适用条件**：仅修改 `README.md`、`docs/` 下的 Markdown 文档，且完全不涉及 `infra/`、`src/`、`dbt_project/`、`scripts/` 或 `.github/workflows/`。

**执行步骤**：
1. 检查 `git status`，确认当前处于对应的 `feat/*` 或 `fix/*` 分支（严禁直接在 `main` / `master` 修改或提交）。
2. 完成文档撰写或修订。
3. 核查以下两项：
   - 面向外部与面试官的文档（`README.md`、`docs/`）全部使用自然专业的日本 IT 行业日语，无残留中文字符；
   - Markdown 标题层级、表格、代码块与链接格式正确。
4. 进行本地 `git commit`（使用英文 Conventional Commits），**严禁自动 `git push`**。

---

## 路径 B：完整 4 阶段流（代码 / 基础设施 / 脚本 / CI 变更）

**适用条件**：任何涉及 `infra/`、`src/`、`dbt_project/`、`scripts/` 或 `.github/workflows/` 的新增或修改，**强制触发**本流程。

### 阶段 1：分支与上下文检查
1. 执行 `git status` 与 `git branch`，确认当前处于本 Phase 对应的 `feat/*` 或 `fix/*` 分支。
2. 核对 `docs/handover.md` 中的 `Next Step` 与当前微步骤目标，确保每次仅聚焦一个微步骤。

### 阶段 2：编码与本地门禁（`@coder`）
1. 由 `@coder` 严格按照当前微步骤目标、`AGENTS.md` 及 `.agents/rules/aws-fin-guardrails.md` 完成实现与单元测试。
2. 运行本地前置门禁脚本：
   ```powershell
   uv run python scripts/pre_review_check.py
   ```
3. 按证据先行契约整理 `changed_files`、`verification_commands`、`verification_results`（完整原始输出与 `exit_code`）及 `unverified_items`，提交 `@reviewer` 审核。

### 阶段 3：独立评审与修复循环（`@reviewer`）
1. 由 `@reviewer` 仅基于 `git diff`、仓库规范与 `pre_review_check.py` 原始输出进行独立审计。
2. 若评审结果为 `REJECT`：
   - `@coder` 仅针对 `REJECT` 指出的具体问题进行修复并重新运行本地门禁，再次提交评审。
   - **熔断红线**：review-fix 循环最多执行 **2 轮**；若连续被打回超过 2 轮，立即暂停，向用户汇报问题详情并请示人工介入。
3. 评审结果为 `APPROVE` 后方可进入阶段 4。

### 阶段 4：交接单更新与本地提交
1. 更新 `docs/handover.md`（全日语）：勾选当前微步骤复选框、更新状态标签（如 `[実装済み・未検証]` 或 `[検証済み]`）以及 `Next Step` 章节。
2. 执行本地 `git commit`（1 微步骤 = 1 次英文 Conventional Commits 提交）。
3. **严禁自动 `git push` 或 `terraform apply`**：向用户汇报本次提交摘要与下一步建议，等待人工确认。
