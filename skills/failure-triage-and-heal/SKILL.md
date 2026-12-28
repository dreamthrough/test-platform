---
name: failure-triage-and-heal
description: Diagnose a failed API test run report using real request/response evidence, distinguish contract bugs from bad test inputs or permission errors, and propose/apply safe case fixes without masking real failures.
---

# Failure Triage & Heal

Use this skill when a user asks why a test run failed, passes a 12-character report ID, or wants to fix a broken test case.

## Procedure

1. **Read full report evidence**
   - Call `run_get(runId=<report_id>)`.
   - Inspect `executionContext` (environment, auth mode, account), `requestDetails`, `responsePreview`, `fieldErrors`, and `failedAssertions` (including `candidatePath`, `candidateActual`, `candidatePassed`).
2. **Load contract & rules**
   - Call `case_get(caseId=<case_id>)` to inspect the exact `pathValues`, `query`, `body`, `authOverride`, and `assertions`.
   - If needed, call `endpoint_get(endpointId=<endpoint_id>)` to verify OpenAPI status codes, business codes, and schema wrapper (`$.data.*`).
   - Call `spec_rule_get()` and `memory_search(query="")` to follow project conventions.
3. **Classify root cause (do NOT jump to changing assertions!)**
   - **Test input mismatch**: e.g. a "non-integer ID -> 400" test sent `coupon_id=1` instead of `abc`. Fix `pathValues`, **not** `expectedStatus`.
   - **Auth / permission issue**: e.g. ordinary user calling `/api/admin/*` returns `403 / 10021`. Advise switching environment or using Authorize with an admin account — **never** change the expected assertion to `403`.
   - **Assertion wrapper mismatch**: e.g. `$.city` missing while `candidatePath: $.data.city` has `candidatePassed: true`. Safe to update assertion `target`.
   - **Real backend bug / 5xx**: Report the bug clearly. **Never** weaken assertions to pass.
4. **Apply safe fix (only with confirmation)**
   - For verified test-side fixes, call `case_update(..., confirm=true)` after explaining the exact diff to the user.
   - If the lesson is reusable across endpoints, call `memory_save(content=...)` (no plaintext secrets).
5. **Verify**
   - Report the exact change made and suggest re-running the updated case to confirm.
