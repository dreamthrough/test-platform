---
name: case-design-with-rules
description: Inspect an OpenAPI endpoint's schema and documented error codes alongside project test rules and memories before creating, editing, or reviewing API test cases.
---

# Case Design With Rules

Use this skill when designing, reviewing, or refining test cases for one or more endpoints.

## Procedure

1. **Discover target endpoints**
   - Call `endpoint_search(query=..., method=...)` to locate exact endpoint IDs.
   - Call `endpoint_get(endpointId=...)` to inspect parameters, required body fields, response wrapper, and `documentedErrorScenarios`.
2. **Load project governance**
   - Call `spec_rule_get()` for mandatory naming format (e.g. `[模块] 动作_场景_预期`), response wrapper (`$.data.*`), and business code (`$.code`) rules.
   - Call `memory_search(query=<module>)` to avoid repeating past mistakes.
3. **Audit existing coverage & prevent duplicates**
   - Call `case_search(endpointId=...)` before designing new cases.
   - Never duplicate an existing condition by only changing sample values or wording.
4. **Validate negative-case preconditions**
   - Non-integer / invalid-format path parameter cases (`400`) must set invalid `pathValues` (e.g. `{"id": "abc"}`).
   - Not-found cases (`404`) must use a nonexistent ID (e.g. `{"id": "999999999"}`).
   - Only missing-auth (`401/10011`) cases should use `authOverride: "none"`.
   - Every documented `400 / 401 / 403 / 404 / 409 / 500` business code should be explicitly covered with `$.code` assertions (canonical JSONPath key: `target`).
5. **Update & sync**
   - Use `case_update(..., confirm=true)` to fix existing cases when confirmed.
   - Call `spec_rule_sync_memories()` after recording new project-wide conventions via `memory_save`.
