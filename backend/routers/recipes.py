"""Generic Setup / Teardown data recipe CRUD and resolution helpers."""
from __future__ import annotations

import json
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..environment_login import direct_test_session
from ..pytest_harness.test_generated import execute_recipe_steps
from ..runtime import rt
from ..security import AuthContext, require_project
from ..services.dependencies import (
    _dedupe_preferred_endpoints, _resource_from_path, extract_response_fields, step_template_from_endpoint,
)
from ..services.execution import RunPreparationError, finalize_run_environment, prepare_run_environment
from ..services.openapi import decode_endpoint
from .flows import validate_flow_steps

router = APIRouter()


class RecipePayload(BaseModel):
    name: str
    description: str = ""
    kind: Literal["setup", "teardown"] = "setup"
    environmentId: str | None = None
    steps: list[dict[str, Any]] = Field(min_length=1, max_length=30)
    enabled: bool = True


def recipe_wire(row, bindings: dict[str, list[str]] | None = None) -> dict[str, Any]:
    steps = json.loads(row["steps_json"] or "[]")
    data: dict[str, Any] = {
        "id": row["id"],
        "projectId": row["project_id"],
        "name": row["name"],
        "description": row["description"] or "",
        "kind": row["kind"],
        "environmentId": row["environment_id"],
        "steps": steps,
        "stepCount": len(steps),
        "enabled": bool(row["enabled"]),
        "createdBy": row["created_by"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }
    if bindings is not None:
        data["usedBy"] = bindings.get(row["id"], [])
    return data


def _recipe_bindings(connection, project_id: str) -> dict[str, list[str]]:
    refs: dict[str, list[str]] = {}
    for row in connection.execute(
        "SELECT name, setup_recipe_id, teardown_recipe_id FROM test_plans WHERE project_id=?",
        (project_id,),
    ).fetchall():
        if row["setup_recipe_id"]:
            refs.setdefault(row["setup_recipe_id"], []).append(f"执行计划：{row['name']}")
        if row["teardown_recipe_id"]:
            refs.setdefault(row["teardown_recipe_id"], []).append(f"执行计划：{row['name']}")
    for row in connection.execute(
        "SELECT name, setup_recipe_id, teardown_recipe_id FROM suites WHERE project_id=?",
        (project_id,),
    ).fetchall():
        if row["setup_recipe_id"]:
            refs.setdefault(row["setup_recipe_id"], []).append(f"测试套件：{row['name']}")
        if row["teardown_recipe_id"]:
            refs.setdefault(row["teardown_recipe_id"], []).append(f"测试套件：{row['name']}")
    return refs


def _discover_recipe_templates(endpoints: list[dict[str, Any]], spec_types: dict[int, str]) -> list[dict[str, Any]]:
    """Auto-discover paired Setup + Teardown fixture templates from project OpenAPI CRUD endpoints."""
    import re as _re

    active = _dedupe_preferred_endpoints(endpoints, spec_types)
    by_resource: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for ep in active:
        res = _resource_from_path(ep.get("path", ""))
        if not res or "/auth/" in ep.get("path", "").lower():
            continue
        by_resource.setdefault((ep.get("specId", 0), res), []).append(ep)

    templates: list[dict[str, Any]] = []
    seen_res: set[str] = set()
    sorted_groups = sorted(
        by_resource.items(),
        key=lambda kv: (
            1 if any("/admin/" in e["path"].lower() for e in kv[1]) else 0,
            -len(kv[1]),
            kv[0][1],
        ),
    )
    for (_, res), group in sorted_groups:
        if len(templates) >= 8 or res in seen_res:
            continue
        creator = next((e for e in group if e["method"] == "POST" and "{" not in e["path"]), None)
        if not creator:
            continue
        cleaner = next((e for e in group if e["method"] == "DELETE" and "{" in e["path"]), None) or next(
            (e for e in group if e["method"] in {"PUT", "POST"} and "{" in e["path"] and any(k in e["path"].lower() for k in ("cancel", "remove", "delete"))),
            None,
        )
        if not cleaner:
            continue
        seen_res.add(res)

        setup_step = step_template_from_endpoint(creator)
        rfields = extract_response_fields(creator)
        id_field = next((f for f in rfields if f["semanticKey"]), None) or (rfields[0] if rfields else None)
        var_name = id_field["varName"] if id_field else f"{res}Id"
        pointer = id_field["pointer"] if id_field else "/data/id"
        setup_step["captures"] = [{"name": var_name, "pointer": pointer, "secret": False}]

        teardown_step = step_template_from_endpoint(cleaner)
        for pname in list((teardown_step.get("pathValues") or {}).keys()):
            teardown_step["pathValues"][pname] = f"${{setup.{var_name}}}"
            break
        if "{" in teardown_step["path"] and not teardown_step.get("pathValues"):
            m = _re.search(r"\{([^}]+)\}", teardown_step["path"])
            if m:
                teardown_step["pathValues"] = {m.group(1): f"${{setup.{var_name}}}"}

        mod = (creator.get("tags") or [res])[0]
        templates.append({
            "id": f"tpl-{res}",
            "resource": res,
            "module": mod,
            "title": f"{mod}配套夹具（{creator.get('summary') or creator['path']} + {cleaner.get('summary') or cleaner['path']}）",
            "variableName": var_name,
            "pointer": pointer,
            "setup": {
                "name": f"[{mod}] 造数：{creator.get('summary') or creator['path']}",
                "description": f"执行前创建测试数据并提取 ${{setup.{var_name}}}（{pointer}）",
                "kind": "setup",
                "steps": [setup_step],
            },
            "teardown": {
                "name": f"[{mod}] 清理：{cleaner.get('summary') or cleaner['path']}",
                "description": f"执行后使用 ${{setup.{var_name}}} 自动清理测试数据",
                "kind": "teardown",
                "steps": [teardown_step],
            },
        })
    return templates


def resolve_run_recipes(
    connection,
    project_id: str,
    setup_recipe_id: str | None,
    teardown_recipe_id: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    setup_steps: list[dict[str, Any]] = []
    teardown_steps: list[dict[str, Any]] = []
    if setup_recipe_id:
        row = connection.execute(
            "SELECT steps_json, enabled, kind FROM data_recipes WHERE id=? AND project_id=?",
            (setup_recipe_id, project_id),
        ).fetchone()
        if row and row["enabled"] and row["kind"] == "setup":
            setup_steps = json.loads(row["steps_json"] or "[]")
    if teardown_recipe_id:
        row = connection.execute(
            "SELECT steps_json, enabled, kind FROM data_recipes WHERE id=? AND project_id=?",
            (teardown_recipe_id, project_id),
        ).fetchone()
        if row and row["enabled"] and row["kind"] == "teardown":
            teardown_steps = json.loads(row["steps_json"] or "[]")
    return setup_steps, teardown_steps


@router.get("/api/recipes")
def list_recipes(
    kind: Literal["setup", "teardown"] | None = None,
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    with rt.db() as connection:
        bindings = _recipe_bindings(connection, auth.project_id)
        if kind:
            rows = connection.execute(
                "SELECT * FROM data_recipes WHERE project_id=? AND kind=? ORDER BY updated_at DESC, id DESC",
                (auth.project_id, kind),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM data_recipes WHERE project_id=? ORDER BY updated_at DESC, id DESC",
                (auth.project_id,),
            ).fetchall()
    return {"items": [recipe_wire(row, bindings) for row in rows]}


@router.get("/api/recipes/templates")
def list_recipe_templates(auth: AuthContext = require_project("viewer", token_scope="read")):
    pid = auth.project_id
    with rt.db() as connection:
        spec_types = {
            r["id"]: r["source_type"]
            for r in connection.execute("SELECT id, source_type FROM specs WHERE project_id=?", (pid,)).fetchall()
        }
        endpoints = [
            decode_endpoint(r)
            for r in connection.execute("SELECT * FROM endpoints WHERE project_id=?", (pid,)).fetchall()
        ]
    return {"items": _discover_recipe_templates(endpoints, spec_types)}


@router.post("/api/recipes/{recipe_id}/duplicate")
def duplicate_recipe(recipe_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    pid = auth.project_id
    with rt.db() as connection:
        row = connection.execute(
            "SELECT * FROM data_recipes WHERE id=? AND project_id=?", (recipe_id, pid)
        ).fetchone()
        if not row:
            raise HTTPException(404, "数据配方不存在")
        new_id = uuid.uuid4().hex[:12]
        now_str = rt.now()
        new_name = f"{row['name']} (副本)"[:160]
        connection.execute(
            """INSERT INTO data_recipes
               (id, project_id, name, description, kind, environment_id, steps_json, enabled, created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                new_id, pid, new_name, row["description"], row["kind"], row["environment_id"],
                row["steps_json"], row["enabled"], auth.user_id, now_str, now_str,
            ),
        )
        created = connection.execute("SELECT * FROM data_recipes WHERE id=?", (new_id,)).fetchone()
    return recipe_wire(created, {})


class RecipeDryRunRequest(BaseModel):
    environmentId: str | None = None
    variables: dict[str, str] = Field(default_factory=dict)
    auth: dict[str, Any] | None = None
    secretVariables: dict[str, str] | None = None
    confirmProd: bool = False


@router.post("/api/recipes/{recipe_id}/test")
def test_recipe_dry_run(
    recipe_id: str,
    body: RecipeDryRunRequest,
    auth: AuthContext = require_project("dev", token_scope="run"),
):
    """Execute a recipe immediately against the chosen/active environment to verify its steps and captures."""
    pid = auth.project_id
    with rt.db() as connection:
        row = connection.execute(
            "SELECT * FROM data_recipes WHERE id=? AND project_id=?", (recipe_id, pid)
        ).fetchone()
        if not row:
            raise HTTPException(404, "数据配方不存在")
        env_id = body.environmentId or row["environment_id"]
        if env_id:
            env = connection.execute("SELECT * FROM environments WHERE id=? AND project_id=?", (env_id, pid)).fetchone()
        else:
            env = connection.execute("SELECT * FROM environments WHERE project_id=? AND is_active=1", (pid,)).fetchone()
        if not env:
            raise HTTPException(400, "未找到可用的运行环境，请先在「测试环境」配置并激活环境")
        if not (env["base_url"] or "").strip():
            raise HTTPException(400, f"环境「{env['name']}」未配置 Base URL")

        steps = json.loads(row["steps_json"] or "[]")
        env_tier = (env["env_tier"] if "env_tier" in env.keys() and env["env_tier"] else "test")
        is_prod_env = env_tier == "prod" or "生产" in (env["name"] or "") or "正式" in (env["name"] or "")
        has_destructive_step = row["kind"] == "teardown" or any(
            str(s.get("method") or "").upper() in {"DELETE", "PUT", "PATCH"} for s in steps
        )
        if is_prod_env and has_destructive_step and not body.confirmProd:
            raise HTTPException(
                403,
                f"生产环境安全拦截：环境「{env['name']}」禁止直接试跑清理/写操作配方，请切换到测试环境或显式确认 confirmProd=true。",
            )
        ep_rows = connection.execute("SELECT id, method, path, security_json, spec_id FROM endpoints WHERE project_id=?", (pid,)).fetchall()
        ep_by_route = {(r["method"], r["path"]): r for r in ep_rows}
        ep_by_id = {r["id"]: r for r in ep_rows}
        for st in steps:
            ep = ep_by_id.get(st.get("endpointId") or "") or ep_by_route.get((st.get("method"), st.get("path")))
            if ep and json.loads(ep["security_json"] or "[]"):
                st["requiresBearer"] = True
                st["authSpecId"] = ep["spec_id"]

        try:
            prepared = prepare_run_environment(
                connection,
                env,
                steps,
                request_auth=body.auth,
                request_secret_variables=body.secretVariables,
                variable_overrides=body.variables,
            )
        except RunPreparationError as exc:
            raise HTTPException(exc.status_code, exc.summary) from None

    try:
        env_payload, _ = finalize_run_environment(prepared)
    except RunPreparationError as exc:
        raise HTTPException(exc.status_code, exc.summary) from None

    variables = dict(env_payload["variables"])
    secrets = [variables[name] for name in env_payload["secret_variables"] if name in variables]
    before_keys = set(variables.keys())
    with direct_test_session() as session:
        step_results = execute_recipe_steps(
            steps, session, env_payload["base_url"], env_payload["auth"], variables, secrets, phase=row["kind"]
        )
    prefix = "setup." if row["kind"] == "setup" else "teardown."
    captured_outputs = {}
    for k, v in variables.items():
        if k.startswith(prefix) and k not in before_keys:
            captured_outputs[k] = "[已脱敏]" if v in secrets else v
    passed = all(item.get("outcome") == "passed" for item in step_results)
    return {
        "recipeId": recipe_id,
        "environmentName": env["name"],
        "passed": passed,
        "steps": step_results,
        "captured": captured_outputs,
    }


@router.post("/api/recipes")
def create_recipe(body: RecipePayload, auth: AuthContext = require_project("qa", token_scope="write")):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "配方名称不能为空")
    steps = validate_flow_steps(body.steps)
    recipe_id = uuid.uuid4().hex[:12]
    now_str = rt.now()
    with rt.db() as connection:
        if body.environmentId:
            if not connection.execute(
                "SELECT 1 FROM environments WHERE id=? AND project_id=?",
                (body.environmentId, auth.project_id),
            ).fetchone():
                raise HTTPException(404, "所选运行环境不存在")
        connection.execute(
            """INSERT INTO data_recipes
               (id, project_id, name, description, kind, environment_id, steps_json, enabled, created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                recipe_id,
                auth.project_id,
                name,
                body.description.strip(),
                body.kind,
                body.environmentId,
                json.dumps(steps, ensure_ascii=False),
                1 if body.enabled else 0,
                auth.user_id,
                now_str,
                now_str,
            ),
        )
        row = connection.execute("SELECT * FROM data_recipes WHERE id=?", (recipe_id,)).fetchone()
    return recipe_wire(row)


@router.put("/api/recipes/{recipe_id}")
def update_recipe(recipe_id: str, body: RecipePayload, auth: AuthContext = require_project("qa", token_scope="write")):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "配方名称不能为空")
    steps = validate_flow_steps(body.steps)
    now_str = rt.now()
    with rt.db() as connection:
        existing = connection.execute(
            "SELECT id FROM data_recipes WHERE id=? AND project_id=?",
            (recipe_id, auth.project_id),
        ).fetchone()
        if not existing:
            raise HTTPException(404, "数据配方不存在")
        if body.environmentId:
            if not connection.execute(
                "SELECT 1 FROM environments WHERE id=? AND project_id=?",
                (body.environmentId, auth.project_id),
            ).fetchone():
                raise HTTPException(404, "所选运行环境不存在")
        connection.execute(
            """UPDATE data_recipes
               SET name=?, description=?, kind=?, environment_id=?, steps_json=?, enabled=?, updated_at=?
               WHERE id=? AND project_id=?""",
            (
                name,
                body.description.strip(),
                body.kind,
                body.environmentId,
                json.dumps(steps, ensure_ascii=False),
                1 if body.enabled else 0,
                now_str,
                recipe_id,
                auth.project_id,
            ),
        )
        row = connection.execute("SELECT * FROM data_recipes WHERE id=?", (recipe_id,)).fetchone()
    return recipe_wire(row)


@router.delete("/api/recipes/{recipe_id}")
def delete_recipe(recipe_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        existing = connection.execute(
            "SELECT id FROM data_recipes WHERE id=? AND project_id=?",
            (recipe_id, auth.project_id),
        ).fetchone()
        if not existing:
            raise HTTPException(404, "数据配方不存在")
        connection.execute(
            "UPDATE test_plans SET setup_recipe_id=NULL WHERE setup_recipe_id=? AND project_id=?",
            (recipe_id, auth.project_id),
        )
        connection.execute(
            "UPDATE test_plans SET teardown_recipe_id=NULL WHERE teardown_recipe_id=? AND project_id=?",
            (recipe_id, auth.project_id),
        )
        connection.execute(
            "UPDATE suites SET setup_recipe_id=NULL WHERE setup_recipe_id=? AND project_id=?",
            (recipe_id, auth.project_id),
        )
        connection.execute(
            "UPDATE suites SET teardown_recipe_id=NULL WHERE teardown_recipe_id=? AND project_id=?",
            (recipe_id, auth.project_id),
        )
        connection.execute("DELETE FROM data_recipes WHERE id=? AND project_id=?", (recipe_id, auth.project_id))
    return {"deleted": recipe_id}
