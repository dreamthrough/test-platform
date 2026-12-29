---
name: ui-automation-playwright
description: 设计、生成、执行与排查基于 Playwright 的 Web UI 自动化测试用例，支持定位器自愈与失败转缺陷闭环。
---

# Playwright UI 自动化测试 SOP

## 适用场景
- 用户希望通过自然语言快速生成 Web UI 回归用例
- 维护页面对象（Page Objects）与具备自愈能力的备选定位器（`fallbackLocators`）
- 排查 UI 自动化失败截图、定位器失效或将确认的页面 Bug 转为缺陷单

## 执行流程
1. **探测执行环境**：调用 `ui_runtime_status` 确认 Playwright 与 Chromium 是否就绪。
2. **盘点页面与元素**：调用 `ui_page_list` 与 `ui_case_list` 查看已有页面对象、元素数量和用例状态。
3. **设计/生成 UI 用例**：
   - 调用 `ui_case_generate` 生成结构化步骤 DSL（`goto` / `fill` / `click` / `assert_*` / `screenshot`）。
   - 优先使用语义化定位器（`role` / `testid` / `placeholder` / `text`）作为备选 `fallbackLocators`，禁止把明文密码写死在步骤中（统一引用 `${login_account}` / `${login_password}`）。
4. **自愈与归因**：
   - 若执行记录中出现 `healed: { from, to }`，建议将主定位器更新为稳定命中的备选定位器。
   - 若确认为前端渲染报错或业务 Bug，调用 `defect_create`（需用户确认）或在报告页点击「转缺陷」。

## 红线
- 严禁在 UI 步骤或缺陷描述中写入明文密码、Token 或 Cookie。
- 涉及 `prod` / 生产环境的破坏性表单提交必须人工确认。
