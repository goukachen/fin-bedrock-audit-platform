# Claude Code 项目入口指引

本文件用于将项目最上位规则、安全/FinOps 护栏、研发工作流与当前进度自动加载到 Claude Code 上下文中，与 Antigravity 共用同一份唯一真相源（Single Source of Truth）。

@AGENTS.md
@.agents/rules/aws-fin-guardrails.md
@.agents/rules/auto-dev-workflow.md
@docs/handover.md

## 子代理协作说明

- 编码与本地门禁验证：可委托给 `.claude/agents/coder.md`（`coder`）。
- 独立代码与架构审计：提交前必须委托给 `.claude/agents/reviewer.md`（`reviewer`，只读权限），获得 `APPROVE` 后方可本地 `git commit`。
- 高风险操作（`git push`、`terraform apply`、`terraform destroy`）均受 `.claude/settings.json` 权限护栏保护，必须经人工确认后方可执行。
