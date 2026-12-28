---
name: flow-and-fixture-builder
description: Analyze OpenAPI endpoint dependencies, inspect existing business flows for capture/variable risks, and discover paired CRUD Setup/Teardown test fixtures.
---

# Flow & Fixture Builder

Use this skill when designing multi-step business flows, diagnosing broken `${flow.*}` variable wiring, or setting up reusable test data fixtures.

## Procedure

1. **Map project dependencies**
   - Call `dep_graph_get()` to inspect inferred producer→consumer edges, recommended flows, and `flowAnalysis` risks (`invalid_capture_pointer`, `missing_variable`).
2. **Audit existing business flows**
   - Call `flow_list()` and `flow_get(flowId=...)` to inspect step order, `captures` JSON Pointers (verify `/data/*` wrapper), and `${flow.*}` references.
   - Use `endpoint_get(endpointId=...)` whenever a capture pointer or request body field needs verification against OpenAPI.
3. **Discover paired Setup + Teardown fixtures**
   - Call `recipe_discover_templates()` to find auto-paired CRUD creation (`POST`) and cleanup (`DELETE`/cancel) templates.
   - Call `recipe_list()` and `dataset_list()` to reuse existing recipes and parameterized JSON datasets instead of duplicating them.
4. **Report actionable blueprint**
   - Present the recommended flow step sequence, capture pointers, required preconditions (e.g. login / admin role), and suggested Setup/Teardown pairing.
