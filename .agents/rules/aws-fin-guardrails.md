---
trigger: always_on
description: AWS 安全、FinOps 极致低成本与多用户会话隔离强制规范
---

# AWS 安全・FinOps・多用户隔离强制规范

本规范适用于 `fin-bedrock-audit-platform` 仓库内所有基础设施代码（Terraform）、应用代码（Python/Lambda）、数据转换（dbt）与 CI/CD 配置。

---

## 1. 安全红线（Security Guardrails）

1. **零硬编码凭证与敏感信息**：
   - 严禁在任何代码、配置、测试或文档中硬编码 AWS Account ID（12 位数字）、AWS Access Key（`AKIA...`）、Secret Access Key、Session Token 或真实个人隐私信息（PII）。
   - 所有账号、区域、资源 ARN 必须通过 Terraform 变量、数据源（`data.aws_caller_identity`）或环境变量注入。
2. **CI/CD 无密钥认证**：
   - GitHub Actions 仅允许使用 **OIDC（OpenID Connect）** 临时凭证对接 AWS，严禁配置长期 IAM User 静态密钥。
3. **S3 默认安全加固**：
   - 所有 S3 存储桶强制开启服务器端加密，并强制配置 `aws_s3_bucket_public_access_block`（全部 4 项为 `true`，彻底禁止公开访问）。
4. **IAM 最小权限原则**：
   - 所有 IAM Role 与 Policy 严格遵循最小权限原则，必须精确限定 `Action` 与具体目标 `Resource` ARN，严禁使用 `"Action": "*"` 或 `"Resource": "*"`（AWS 官方明确要求必须为 `*` 且无资源级权限的只读/无状态 API 除外，并须加日语注释说明理由）。

---

## 2. 多用户并发与对话历史隔离红线（Multi-Tenant Isolation）

1. **计算层严格无状态**：
   - Lambda 函数严禁在模块级全局变量、类属性或本地缓存中保存用户对话历史、鉴权上下文或请求状态，杜绝 Lambda 热启动容器复用导致的多用户串话。
2. **服务端鉴权防越权（防 IDOR）**：
   - `user_id` 必须由服务端从可信鉴权上下文（JWT Claims / Amazon Cognito Authorizer）中提取。
   - 严禁直接信任前端请求体（Request Body）或查询参数（Query String）传入的 `user_id`。
3. **DynamoDB 双主键隔离与 TTL 过期**：
   - 对话历史表必须采用复合主键设计：
     - 分区键：`pk = USER#{user_id}#SESSION#{session_id}`
     - 排序键：`sk = MSG#{ISO8601_timestamp}`
   - 所有读写操作（`PutItem` / `Query` / `GetItem` / `DeleteItem`）必须强制拼接服务端鉴权提取后的 `user_id`，严禁仅凭 `session_id` 查询。
   - DynamoDB 表必须开启 `ttl` 属性，应用层写入每条消息时必须写入 **30 天后过期**的 Unix 时间戳。

---

## 3. FinOps 极致低成本红线（Near-Zero Cost Architecture）

1. **零闲置湖仓与会话存储**：
   - 严禁创建 `aws_db_instance`（RDS）与 `aws_nat_gateway`（NAT Gateway）。
   - 分析存储架构采用 **S3（Parquet）+ AWS Glue Data Catalog + Amazon Athena + `dbt-athena`**（本地开发与单测配合 DuckDB），并为 Athena Workgroup 配置单次查询扫描量上限（`bytes_scanned_cutoff_per_query`）。
   - 对话历史存储采用 **Amazon DynamoDB**：强制设置 `billing_mode = "PAY_PER_REQUEST"`，且在 `dev` 环境显式关闭 PITR（`enable_pitr = false`）。
2. **免费加密方案**：
   - S3 存储桶默认使用免费 **SSE-S3（`AES256`）**。
   - DynamoDB 开启默认 AWS 托管加密（SSE）且**不指定 `kms_key_arn`**。
   - 严禁创建自定义 `aws_kms_key`（Customer Managed Key / CMK，避免 $1/月固定费用）。
3. **VPC Endpoint 开关控制**：
   - 网络层默认仅创建免费的 **S3 Gateway VPC Endpoint**。
   - 付费的 Bedrock Interface Endpoint（AWS PrivateLink）必须通过布尔变量 `enable_private_endpoints` 控制，且在 `dev` 环境默认设为 `false`。
4. **日志、预算与模型成本控制**：
   - 必须通过 `aws_budgets_budget` 配置月度预算告警，阈值设为 **$1.00**（实际支出或预测支出超过 80% 时触发告警）。
   - 所有 `aws_cloudwatch_log_group` 强制配置 `retention_in_days = 3`。
   - AWS Bedrock 推理默认使用低价轻量模型（推理配置 ID）：`jp.anthropic.claude-haiku-4-5-20251001-v1:0`（当前默认）、`jp.anthropic.claude-haiku-5-5` 或 `apac.amazon.nova-lite-v1:0`。允许列表以 `infra/modules/bedrock/variables.tf` 的 validation 为准，变更时须同步更新本条与 `.agents/agents/reviewer.md`。上述 ID 均为推理配置 ID 原文（各模型的 ID 形式不同，例如 Claude Haiku 5.5 不带日期与版本后缀），核对时须与 validation 逐字一致。`anthropic.claude-3-haiku-20240307-v1:0` 已在东京区域停止提供。各模型在本账号的可用状态会变化（截至 2026-12-21 的调查记录见 `docs/handover.md` Phase 9A），以实际 Converse 调用结果为准。
   - 本地 `pytest` 单元测试必须使用 `moto` 或 `unittest.mock` 完全隔离所有 AWS / Bedrock / DynamoDB 网络调用，确保本地单测 **零云端费用**。
