"""Generic Setup / Teardown data recipe CRUD and resolution helpers."""
from __future__ import annotations

import json
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..runtime import rt
from ..security import AuthContext, require_project
from .flows import validate_flow_steps

router = APIRouter()


class RecipePayload(BaseModel):
    name: str
    description: str = ""
    kind: Literal["setup", "teardown"] = "setup"
    environmentId: str | None = None
    steps: list[dict[str, Any]] = Field(min_length=1, max_length=30)
    enabled: bool = True


def recipe_wire(row) -> dict[str, Any]:
    steps = json.loads(row["steps_json"] or "[]")
    return {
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
    return {"items": [recipe_wire(row) for row in rows]}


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
