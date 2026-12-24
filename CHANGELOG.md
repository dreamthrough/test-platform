# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-24

### Added

#### OpenAPI / Swagger 接口管理与在线调试
- **智能导入预检与二次确认**：支持本地文件（JSON / YAML）与在线 URL / Swagger UI 地址导入；导入前展示目标项目确认、重复接口/文档自动去重统计，并自动识别整份文档所需的鉴权方案（BearerAuth / API Key / Basic / OAuth2）与前置环境变量，支持一键补齐至当前激活环境。
- **Swagger-style `Authorize` 临时调试鉴权**：接口管理页、接口详情页与单接口调试弹窗共享会话级临时鉴权，支持直接粘贴 Bearer Token、复用环境变量或使用账号密码临时登录换取 Token，不改动团队共享环境配置。
- **OpenAPI 变更 Diff 与影响分析**：自动追踪同名文档版本演进，标记破坏性变更并定位受影响测试用例支持一键回归。

#### 用例生成、测试规范与通用断言
- **Schema 规则 + AI 混合用例生成**：支持正向、参数校验（含路径参数非法值）、权限校验与文档错误码表全覆盖异常用例生成，支持跨分类同业务码去重与实时流式阶段日志。
- **团队测试规范强制约束**：支持自定义项目级测试规范并从 Agent 记忆一键同步；用例生成阶段自动遵循 `$.data.*` 响应包裹路径与业务码断言规则，编辑器内提供实时合规校验提示。
- **通用断言引擎**：支持 JSONPath、响应头、耗时阈值（`latency_ms`）与 JSON Schema 断言。

#### 依赖图谱、业务流程编排与测试夹具
- **自动依赖图谱（DAG）与 AI 一句话生成业务流**：基于 OpenAPI 路径与 Schema 自动解析接口上下游依赖关系、识别链路风险，并支持两阶段流式 AI 编排（自动补齐前置登录、修正提取指针与断言）。
- **测试夹具可视化编排与在线试跑**：自动发现 CRUD 配套 `Setup + Teardown` 模板一键创建，提供可视化步骤编排器、响应变量提取芯片、在线 Dry-Run 试跑验证与 JSON 数据集完整 CRUD。

#### 测试环境、执行报告与 Agent 自愈闭环
- **真实网关连通性健康检查**：独立探测环境网关连通性与响应延迟（与单条用例执行失败解耦），服务端加密托管凭据与敏感变量。
- **多维度测试报告与 Allure 集成**：结构化报告支持类型筛选、请求/响应脱敏证据、执行上下文快照与内嵌 Allure HTML 报告，支持一键交由测试 Agent 自动诊断失败原因。
- **项目级测试 Agent 与 LangMem 记忆**：支持自然语言查询、报告诊断、草稿生成与确认后执行晋级；支持项目级测试规范与排错经验沉淀。
- **团队多项目与 CI/CD 协作**：支持 RBAC 多项目空间隔离、PostgreSQL + 独立 Worker 队列 + Cron 定时执行计划、质量门禁与飞书/企微/钉钉/Webhook 告警通知，提供开箱即用的 Docker Compose 部署方案。
