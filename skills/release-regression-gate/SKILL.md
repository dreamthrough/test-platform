---
name: release-regression-gate
description: Evaluate release readiness using OpenAPI version diffs, impacted test cases, scheduled quality-gate plans, recent run reports, and gateway health status.
---

# Release Regression Gate

Use this skill before a release or after syncing an updated OpenAPI specification to assess risk and determine required regression scope.

## Procedure

1. **Check API changes & blast radius**
   - Call `spec_diff_list(limit=5)` to see recent OpenAPI imports/syncs.
   - For the latest relevant diff, call `spec_diff_get(diffId=...)` to inspect added, changed, removed, and **breaking** endpoints plus `impactedCases`.
2. **Check configured quality gates & environments**
   - Call `plan_list()` to review existing regression plans, pass-rate thresholds, and bound Setup/Teardown recipes.
   - Call `env_list()` and confirm target environment health before proposing execution.
3. **Review recent execution evidence**
   - Call `run_list(limit=10)` and `run_get(runId=...)` for any recent failed runs tied to impacted endpoints.
4. **Deliver Go / No-Go recommendation**
   - Summarize breaking changes, impacted case IDs, open failure risks, and the minimum regression set required before release.
