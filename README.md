# API Test Agent（接口测试 Agent 工作台）

[![Version](https://img.shields.io/badge/version-1.0.0-2f8a6e)](./CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12+-3776ab)](./requirements.txt)
[![React](https://img.shields.io/badge/React-19%20%2B%20Vite%206-61dafb)](./package.json)

面向测试与研发团队的 **AI 驱动接口测试平台**。以 OpenAPI / Swagger 文档为单一事实来源，打通 **接口解析与鉴权识别 → 在线 Authorize 调试 → 规范驱动用例生成 → 依赖图谱与 AI 业务流编排 → 测试夹具造数清理 → pytest / Allure 报告与失败诊断自愈 → CI/CD 质量门禁** 的全生命周期闭环。

支持 **单机本地快速启动（SQLite）** 与 **团队 Docker Compose 生产部署（PostgreSQL + 独立 Worker + Cron 定时调度）**。

---

## 核心特性

### 1. OpenAPI / Swagger 智能导入与在线调试
- **二步预检确认与自动去重**：支持本地 JSON / YAML 文件及在线 URL / Swagger UI 地址导入，导入前核对目标项目与重复接口统计，完整保留参数约束、响应示例与错误码说明。
- **鉴权前置变量自动识别**：导入时自动分析文档中的 `BearerAuth`、`apiKey`（如 `X-Test-Key`）、`Basic`、`OAuth2` 方案与登录路由，检测当前环境缺失的前置变量（`login_account` / `login_password` / `access_token` / `x_test_key` 等）并一键补齐占位。
- **Swagger-style `Authorize` 临时鉴权**：接口详情与单接口调试共享会话级临时鉴权，支持直接粘贴 Bearer Token、一键复用环境变量或通过账号密码临时登录换取 Token，不修改团队共享环境配置。
- **OpenAPI 变更 Diff 与影响分析**：自动记录同名文档版本变更、标识破坏性改动并关联受影响用例一键回归。

### 2. 规范驱动用例生成与通用断言引擎
- **Schema 规则 + AI 混合生成**：支持正向、参数校验（含路径参数非法类型）、权限校验与文档错误码表全覆盖异常用例；具备跨分类同业务码去重与实时阶段日志流。
- **项目级测试规范强制约束**：支持维护团队测试规范（命名格式、响应包裹 `$.data.*`、`$.code` 业务码校验等）并从 Agent 记忆一键同步，生成阶段自动校正断言路径，编辑器内实时校验合规性。
- **多维断言引擎**：支持 JSONPath、响应头、响应耗时阈值（`latency_ms`）与 JSON Schema 断言。

### 3. 依赖图谱、AI 业务流编排与测试夹具
- **自动依赖图谱（DAG）**：基于 OpenAPI 路径与 Schema 自动解析接口上下游依赖与链路风险，支持选中节点筛选与点击路径跳转接口详情。
- **AI 一句话生成业务流**：两阶段流式编排，自动补齐前置登录、推导变量提取指针（JSON Pointer）与步骤断言，预览后可直接保存或进入编排器微调。
- **测试夹具可视化编排与试跑**：自动从项目 CRUD 接口发现配套 `Setup + Teardown` 模板一键创建，提供可视化步骤编排、`${setup.*}` 快捷引用芯片、在线 Dry-Run 试跑验证与参数化 JSON 数据集完整 CRUD。

### 4. 测试环境、执行报告与 Agent 自愈闭环
- **真实网关连通性健康检查**：一键探测环境网关连通性与延迟，与单条用例执行结果解耦；敏感变量与凭据采用服务端加密托管（只写不回显明文）。
- **结构化报告 + 内嵌 Allure**：记录脱敏后的请求/响应证据与执行上下文快照，支持按类型筛选报告，并支持一键交由测试 Agent 自动归因分析。
- **测试 Agent 与项目记忆（LangMem）**：支持自然语言查询、报告诊断、生成待验证草稿与人工确认后执行晋级；支持沉淀项目级测试规范与排错经验。
- **团队多项目与 CI/CD 门禁**：内置 RBAC 权限管理（`Owner / QA / Dev / Viewer`）、多项目隔离、Cron 定时执行计划、飞书/企微/钉钉/Webhook 通知及 GitHub Actions / GitLab CI 触发脚本。

---

## 快速开始

### 方式一：本地单机启动（推荐体验）

前置环境：Node.js 20+、Python 3.12+（如需生成 Allure HTML 报告，需本机有 Java JRE）。

```bash
# 1. 安装前端依赖
npm install

# 2. 创建 Python 虚拟环境并安装后端依赖
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

# 3. 构建前端并一键启动服务（macOS / Linux，默认 127.0.0.1:8000）
npm start
```

Windows（PowerShell）启动方式：

```powershell
npm run build
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

> 注：macOS / Linux / Windows 三端均支持核心功能；本地 Vision 图片文字识别（OCR）仅限 macOS，其他系统会自动降级提示改用视觉模型。推荐生产或 Windows 团队部署优先使用下方 Docker Compose。

打开浏览器访问 `http://127.0.0.1:8000/`。

开发模式（前后端热更新）：

```bash
# 终端 1：启动后端 API
.venv/bin/python -m uvicorn backend.main:app --reload

# 终端 2：启动 Vite 前端开发服务器（http://localhost:5173）
npm run dev
```

### 方式二：团队 Docker Compose 部署（PostgreSQL + Worker + Scheduler）

生产 / 团队共用部署默认开启账号登录（RBAC）、多项目隔离、服务端加密托管、独立执行队列与 Cron 定时调度：

```bash
cp .env.example .env
# 编辑 .env，务必修改 POSTGRES_PASSWORD 与 PLATFORM_SECRET_KEY，按需设置 PUBLIC_BASE_URL
docker compose up -d --build
```

启动后访问 `http://<server>:8000/`：
1. 首次访问会引导创建系统管理员账号（也可通过 `.env` 中的 `ADMIN_USERNAME` / `ADMIN_PASSWORD` 预置）。
2. 在「团队与项目」中管理项目成员与项目级 CI 令牌（`pat_...`）。
3. 如需将本地历史 `.local/agent.sqlite3` 数据迁移至 PostgreSQL：

```bash
.venv/bin/python scripts/migrate_sqlite_to_pg.py \
  --target-url "postgresql://interface_test:<password>@127.0.0.1:5432/interface_test"
```

---

## Agent 工具化（Tool Registry / MCP Server / Skills）

平台将核心能力封装为 **32 个标准 Agent Tool**（`backend/agent_tools/`），同时内置 **零依赖 MCP Server（stdio）** 与 **7 个可复用 `SKILL.md` 工作流**，既可供内置测试 Agent 调用，也可直接接入 Claude Code、Codex、Cursor、Antigravity 等外部 Agent。

### 1. Tool Registry 与 HTTP API
- **统一导出 4 种 Schema**：`GET /api/agent/tools?format=generic|openai|anthropic|mcp`
- **安全调用入口**：`POST /api/agent/tools/{tool_name}/invoke`（强制项目隔离、RBAC 分级、递归敏感字段脱敏及写操作 `confirm=true` 确认门禁）
- **覆盖域**：
  - 接口：`endpoint_search`、`endpoint_get`
  - 用例：`case_search`、`case_get`、`case_update`（需确认）
  - 报告：`run_list`、`run_get`（含 `candidatePath` 断言路径诊断）
  - 环境：`env_list`、`env_health_check`
  - 规范与记忆：`spec_rule_get`、`spec_rule_sync_memories`、`memory_search`、`memory_save`
  - 依赖与业务流：`dep_graph_get`、`flow_list`、`flow_get`
  - 夹具与数据集：`recipe_discover_templates`、`recipe_list`、`dataset_list`
  - 变更与发布门禁：`spec_diff_list`、`spec_diff_get`、`plan_list`
  - 项目知识文档：`project_doc_list`、`project_doc_get`、`project_doc_save`、`project_doc_search`（分块检索）
  - 质量门控、缺陷与用量分析：`case_review`、`coverage_gap_scan`、`candidate_score`、`defect_list`、`defect_create`、`llm_usage_summary`
  - UI 自动化（Playwright）：`ui_runtime_status`、`ui_page_list`、`ui_case_list`、`ui_case_generate`（需确认）
- **LangGraph `StateGraph` 编排**（`v1.1`，共 6 张状态图，零新增依赖）：
  - **Supervisor 多 Agent 总路由**（`POST /api/agent/supervisor`，各输入框默认开启）：`input_guard(Code 注入/明文密钥护栏) → pre_route_guard(规则/正则/向量前置拦截，0 LLM) → supervisor(模糊反问 / 正式环境当日首次确认记住 / 拆解子任务) → sub_agent_runner(混合编排) → synthesize(纯代码确定性指标计算) → output_guard(全链路脱敏与结构校验)`
  - **接口测试 Agent**（`POST /api/ai/agent/run-graph`）：`load_context → reason ⇄ execute_tool（只读自动执行 / 写入转人工确认）→ finalize`
  - **UI 自动化 Agent**（`POST /api/ui/agent/run-graph`）：`explore → plan → run ⇄ heal → sync_assets`，支持 SPA 真实元素探索、LLM 步骤规划、定位器自愈回写与报告持久化控制台/网络报错，并与接口测试数据及记忆域（`ui:<project_id>` vs `project:<project_id>`）严格隔离。
  - **失败归因与自愈图**（`POST /api/agent/graphs/triage-heal`）：`fetch_evidence → classify → propose_patch / check_env / propose_defect`
  - **用例生成与评分重写图**（`POST /api/agent/graphs/case-gen-gate`）：`load_context → generate_draft → score_gate ⇄ rewrite_draft → finalize`
  - **发版回归门禁并行图**（`POST /api/agent/graphs/release-gate`）：`start → 并行(spec_diff / coverage / case_quality / env) → decide_gate(go | warn | no_go)`
- **Postman / OpenAPI 调试集合**：内置 [docs/postman_collection.json](./docs/postman_collection.json)（Postman v2.1.0，32 个核心场景请求）与 [docs/openapi.json](./docs/openapi.json)（OpenAPI 3.0.3 全量 128 个接口）。
- **内置 Agent 可视化**：`AgentWorkbench` 支持最多 5 步只读工具链调用（折叠展示 `ToolTraceBar`），并将 `case_update` 等写入建议渲染为 **「确认应用 / 跳过」** 卡片；即使离线分析报告，确定性的 `$.data.*` 路径修复也会自动生成一键应用卡片。

### 2. 接入外部 Agent（MCP Server）

`backend/mcp_server.py` 实现标准 **MCP JSON-RPC 2.0 over stdio**，无需额外安装第三方 `mcp` 包：

```json
{
  "mcpServers": {
    "api-test-agent": {
      "command": ".venv/bin/python",
      "args": ["-m", "backend.mcp_server", "--project", "default", "--allow-write", "--allow-execute"]
    }
  }
}
```

> 默认只读安全模式；按需添加 `--allow-write`、`--allow-execute` 或 `--auto-confirm`。Windows 下将 `command` 改为 `.venv\\Scripts\\python.exe`。

### 3. 可复用 `SKILL.md` 工作流（`skills/`）

| Skill | 说明 |
| --- | --- |
| [`failure-triage-and-heal`](./skills/failure-triage-and-heal/SKILL.md) | 失败报告取证归因与安全修复（严禁篡改预期掩盖 Bug/权限错误） |
| [`case-design-with-rules`](./skills/case-design-with-rules/SKILL.md) | 按测试规范、记忆与错误码表设计/评审用例 |
| [`case-quality-and-coverage`](./skills/case-quality-and-coverage/SKILL.md) | 用例静态质量体检、覆盖缺口扫描、失败聚类与候选用例评分门控 |
| [`document-import-and-knowledge`](./skills/document-import-and-knowledge/SKILL.md) | 导入 PRD、业务规则与架构文档，沉淀为项目上下文知识库 |
| [`openapi-onboarding`](./skills/openapi-onboarding/SKILL.md) | 文档导入后环境连通性、鉴权方案与前置变量检查 |
| [`flow-and-fixture-builder`](./skills/flow-and-fixture-builder/SKILL.md) | 依赖图谱分析、业务流变量连线审查与 CRUD 配套夹具推荐 |
| [`release-regression-gate`](./skills/release-regression-gate/SKILL.md) | 发版前 OpenAPI Diff 影响面评估、门禁与 Go/No-Go 建议 |
| [`ui-automation-playwright`](./skills/ui-automation-playwright/SKILL.md) | Playwright 页面探索、用例生成、定位器自愈与 UI 失败转缺陷闭环 |

---

## 技术架构

```text
├── src/                      # React 19 + TypeScript + Vite 前端工作台
│   ├── InterfacesPage.tsx    # 接口管理、详情、Authorize 临时鉴权与 Diff
│   ├── CasesPage.tsx         # 用例管理、规范合规检查与流式 AI 生成
│   ├── FlowsPage.tsx         # 业务流程编排、AI 一句话生成与依赖图谱
│   ├── DatasetsPage.tsx      # Setup/Teardown 测试夹具编排、试跑与数据集
│   ├── EnvironmentPage.tsx   # 环境配置、加密变量托管与真实网关健康探测
│   ├── UiAutomationPage.tsx  # Playwright UI 自动化（页面/元素/用例编排/报告/Graph 闭环）
│   ├── AgentWorkbench.tsx    # 项目级测试 Agent 对话、工具调用追踪与修改确认卡片
│   └── RunReportDialog.tsx   # 结构化执行报告与内嵌 Allure 视图
├── backend/                  # FastAPI + SQLAlchemy/Alembic + pytest 执行后端
│   ├── agent_tools/          # 统一 Tool Registry（36 个标准工具，支持 OpenAI/Anthropic/MCP）
│   ├── mcp_server.py         # 零依赖 MCP JSON-RPC 2.0 stdio 服务
│   ├── routers/              # REST / 流式接口（specs/cases/flows/recipes/runs/plans/ci/tools/ui）
│   ├── services/             # OpenAPI 解析、依赖图谱、执行准备、Diff、自愈诊断、UI 引擎与 LangGraph
│   ├── pytest_harness/       # pytest 动态执行器、通用断言引擎与脱敏诊断
│   ├── db/                   # 数据库模型、连接封装与 Alembic 迁移脚本
│   ├── prompts/              # 可自定义的用例生成、接口 Agent 与 UI Agent 提示词
│   ├── worker.py             # 独立并发任务执行 Worker
│   └── scheduler.py          # Cron 定时执行计划调度器
├── skills/                   # 8 个可复用 SKILL.md 工作流 SOP
├── deploy/                   # Docker 启动入口脚本
├── scripts/                  # SQLite → PostgreSQL 迁移工具
└── tests/                    # pytest 自动化回归测试套件
```

---

## 环境变量说明

完整配置模板见 [.env.example](./.env.example)：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_PORT` | `8000` | Web 与 API 服务端口 |
| `DATABASE_URL` | 本地 SQLite | 团队部署使用 PostgreSQL 连接串 |
| `PLATFORM_SECRET_KEY` | 本地随机 | 生产必填（≥32 字符），用于会话签名与环境/AI 密钥加密存储 |
| `AUTH_REQUIRED` | 本地 `false` / Docker `true` | 是否强制开启用户登录与 RBAC 校验 |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | CI 回调与 Webhook 告警中使用的报告访问基址 |
| `CORS_ORIGINS` | `http://localhost:8000` | 允许的前端跨域来源（逗号分隔） |
| `MAX_CONCURRENT_RUNS` | `4` | Worker 最大并发执行数 |
| `SCHEDULER_POLL_SECONDS` | `15` | Cron 调度器轮询间隔（秒） |
| `ALLURE_COMMAND` | 自动检测 | 自定义 Allure CLI 可执行文件路径 |

---

## 安全与隐私设计

- **凭据不落明文**：环境敏感变量、AI 模型 API Key 与 Webhook URL 均在服务端加密托管，接口只返回配置状态不回显明文；临时 `Authorize` 凭据仅存于当前浏览器会话（`sessionStorage`）。
- **报告与记忆全链路脱敏**：请求头中的 `Authorization`、Cookie、密码字段与敏感变量值在结构化报告、Allure 附件、Agent 诊断及 LangMem 记忆中均自动脱敏。
- **不上传本地运行数据**：`.gitignore` 默认排除 `.local/`、`.env`、`*.sqlite3`、`*.key`、`*.pem` 与构建产物。

---

## 测试与校验

```bash
# 前端类型检查与生产构建
npm run build

# 后端数据库迁移验证
DATABASE_URL=sqlite:///./migration_check.sqlite3 .venv/bin/python -m alembic upgrade head

# 运行后端 pytest 测试套件
.venv/bin/python -m pytest -q
```

---

## License

本项目采用 [MIT License](./LICENSE) 开源。
