---
name: document-import-and-knowledge
description: Import OpenAPI/Swagger specs and project knowledge docs (PRD, business rules, architecture notes), verify deduplication and auth prerequisites, and feed domain context into API testing.
---

# Document Import & Knowledge

Use this skill when onboarding a project with OpenAPI specifications, PRD documents, business rules, or architecture notes.

## Procedure

1. **Separate API contract vs. project knowledge**
   - **OpenAPI / Swagger (`.json` / `.yaml` / Swagger URL)**: defines executable routes, schemas, security schemes, and error code tables. Import through the **本地接口文档** / **在线接口地址** preview→confirm flow so target project, dedup stats, and missing auth variables (`login_account`, `login_password`, `access_token`, `x_test_key`) are checked first.
   - **PRD / Business Rules / Architecture Notes (`.md` / `.txt` / `.csv` / pasted text)**: defines business workflows, state transitions, role permissions (e.g. `USER` vs `STAFF/ADMIN`), and acceptance criteria. Import via the **PRD / 项目文档** tab or call `project_doc_save(title=..., docType=..., content=...)`.
2. **Never store plaintext secrets in knowledge docs**
   - Strip real passwords, JWT tokens, API keys, and webhook URLs before calling `project_doc_save`. Place credentials in Environment Management instead.
3. **Verify imported knowledge & link to rules**
   - Call `project_doc_list()` to confirm stored documents and summaries without duplicates.
   - Call `project_doc_get(docId=...)` when designing test cases or triaging failures that depend on business rules or role matrices.
   - Promote durable cross-endpoint rules (e.g. response wrapper `$.data.*`, special status codes) into project memories with `memory_save` and sync via `spec_rule_sync_memories`.
4. **Verify environment readiness**
   - Pair with `openapi-onboarding`: call `env_list()` and `env_health_check()` before running tests against the imported APIs.
