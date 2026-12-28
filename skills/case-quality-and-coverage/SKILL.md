---
name: case-quality-and-coverage
description: Audit API test case quality across 5 dimensions (assertions, negative preconditions, authOverride, $.data.* wrapper, duplicates) and scan OpenAPI contract coverage gaps including missing documented error codes.
---

# Case Quality & Coverage Audit

Use this skill to prevent "false green" test suites (tests that pass with HTTP 200 only or send valid inputs for negative scenarios) and find uncovered endpoints or error codes before a release.

## Procedure

1. **Run 5-dimension case quality review**
   - Call `case_review(onlyIssues=true)` (optionally scoped by `endpointId`).
   - Review `invalid` and `needs_fix` items:
     - `missing_business_assertion`: add `$.code` and key `$.data.*` assertions (never count HTTP-only checks as verified).
     - `invalid_negative_path_value`: fix `pathValues` (e.g. `1` → `abc` for non-integer 400 tests, `1` → `999999999` for 404 tests).
     - `auth_override_misuse`: remove `authOverride="none"` from expired/invalid-token or forbidden-role tests.
     - `root_jsonpath_mismatch`: update `$.field` → `$.data.field`.
     - `duplicate_case`: report redundant cases for cleanup.
2. **Scan contract coverage gaps**
   - Call `coverage_gap_scan()`.
   - Report `coverageRate`, `uncoveredEndpoints`, `missingNegativeEndpoints`, and `missingErrorCodes`.
3. **Prioritize fixes via failure clusters**
   - When paired with a recent failed run, call `run_get(runId=...)` and inspect `failureClusters` and `receipt` (`unverified`, `effectivePassRate`) to fix root-cause clusters first.
4. **Apply safe updates with confirmation**
   - Propose targeted `case_update(..., confirm=true)` patches only for clear test-side issues.
   - Never weaken assertions to hide real 403/5xx failures.
