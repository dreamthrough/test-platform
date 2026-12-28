---
name: openapi-onboarding
description: Verify environment readiness, gateway connectivity, and endpoint auth schemes right after importing an OpenAPI/Swagger specification.
---

# OpenAPI Onboarding

Use this skill after importing a new OpenAPI / Swagger document or when switching to a new project environment.

## Procedure

1. **Check environments & gateway health**
   - Call `env_list()` to inspect active environment, `baseUrl`, `authType`, and variable configuration status (secret values remain redacted).
   - Call `env_health_check(environmentId=...)` to verify the target gateway is reachable and record real HTTP latency.
2. **Audit imported endpoints & auth prerequisites**
   - Call `endpoint_search(query="")` to confirm the expected endpoint count and modules are present.
   - Inspect protected endpoints with `endpoint_get(endpointId=...)` to confirm required schemes (`BearerAuth` vs `apiKey` such as `X-Test-Key`).
   - Flag `/api/admin/*` endpoints when the active environment only configures a standard user account.
3. **Verify governance rules**
   - Call `spec_rule_get()` and `memory_search(query="")` to check whether response-wrapper or naming conventions are already configured.
   - Report any missing prerequisite variables or role mismatches clearly to the user before running tests.
