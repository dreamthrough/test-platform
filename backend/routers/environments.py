"""Environment management routes."""
from __future__ import annotations

import json
import uuid
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..runtime import rt
from ..environment_login import PASSWORD_VARIABLE, TOKEN_VARIABLE
from ..pytest_harness.variables import VARIABLE_NAME
from ..security import AuthContext, require_project
from ..services.secrets import describe_environment_secrets, save_environment_secrets

router = APIRouter()


def environment_wire(row, connection=None) -> dict[str, Any]:
    variables = json.loads(row["variables_json"])
    secret_info = (
        describe_environment_secrets(connection, row["id"])
        if connection is not None
        else {"configuredAuthKeys": [], "configuredSecretVariables": [], "timeoutSec": None}
    )
    configured_vars = set(secret_info["configuredSecretVariables"])
    enriched_variables = [
        {**item, "hasSecret": item["name"] in configured_vars} if item.get("secret") else item
        for item in variables
    ]
    return {
        "id": row["id"],
        "name": row["name"],
        "baseUrl": row["base_url"],
        "authType": row["auth_type"],
        "isActive": bool(row["is_active"]),
        "variables": enriched_variables,
        "configuredAuthKeys": secret_info["configuredAuthKeys"],
        "timeoutSec": secret_info["timeoutSec"],
        "updatedAt": row["updated_at"],
    }


@router.get("/api/environments")
def list_environments(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute(
            "SELECT * FROM environments WHERE project_id=? ORDER BY is_active DESC, name, id",
            (auth.project_id,),
        ).fetchall()
        items = [environment_wire(row, connection) for row in rows]
    return {"items": items}


class EnvironmentVariable(BaseModel):
    name: str
    value: str = ""
    secret: bool = False


class EnvironmentRequest(BaseModel):
    name: str
    baseUrl: str = ""
    authType: str = "none"
    variables: list[EnvironmentVariable] | None = None
    authSecrets: dict[str, str] | None = None
    secretVariables: dict[str, str] | None = None
    timeoutSec: int | None = None
    clearAuthSecrets: bool = False
    clearSecretVariables: list[str] = Field(default_factory=list)


class EnvironmentSecretsRequest(BaseModel):
    authSecrets: dict[str, str] | None = None
    secretVariables: dict[str, str] | None = None
    timeoutSec: int | None = None
    clearAuthSecrets: bool = False
    clearSecretVariables: list[str] = Field(default_factory=list)


def save_environment(
    body: EnvironmentRequest,
    environment_id: str | None = None,
    *,
    project_id: str = "default",
    updated_by: str | None = None,
):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "环境名称不能为空")
    base_url = body.baseUrl.strip().rstrip("/")
    if base_url:
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise HTTPException(400, "Base URL 必须以 http:// 或 https:// 开头")
    allowed_auth = {"none", "bearer", "basic", "api_key_header", "api_key_query", "oauth2"}
    auth_type = body.authType if body.authType in allowed_auth else "none"
    variables = None
    if body.variables is not None:
        keys = set()
        variables = []
        for variable in body.variables:
            key = variable.name.strip()
            if not VARIABLE_NAME.fullmatch(key):
                raise HTTPException(400, "变量名须以字母或下划线开头，可包含字母、数字、下划线、点和连字符")
            if key in keys:
                raise HTTPException(400, f"变量名重复：{key}")
            keys.add(key)
            secret = variable.secret or key in (TOKEN_VARIABLE, PASSWORD_VARIABLE)
            item = {"name": key, "secret": secret}
            if not secret:
                item["value"] = variable.value
            variables.append(item)

    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute(
            "SELECT 1 FROM environments WHERE project_id=? AND lower(name)=lower(?) AND id<>?",
            (project_id, name, environment_id or ""),
        ).fetchone():
            raise HTTPException(400, "该环境名称已存在")
        if environment_id is None:
            environment_id = uuid.uuid4().hex[:12]
            connection.execute(
                "INSERT INTO environments(id,project_id,name,base_url,auth_type,variables_json,updated_at) VALUES(?,?,?,?,?,?,?)",
                (environment_id, project_id, name, base_url, auth_type, json.dumps(variables or [], ensure_ascii=False), rt.now()),
            )
        else:
            updated = connection.execute(
                """UPDATE environments SET name=?,base_url=?,auth_type=?,variables_json=COALESCE(?,variables_json),
                   updated_at=? WHERE id=? AND project_id=?""",
                (name, base_url, auth_type, json.dumps(variables, ensure_ascii=False) if variables is not None else None,
                 rt.now(), environment_id, project_id),
            )
            if not updated.rowcount:
                raise HTTPException(404, "环境不存在")
        save_environment_secrets(
            connection,
            environment_id,
            auth_secrets=body.authSecrets,
            secret_variables=body.secretVariables,
            timeout_sec=body.timeoutSec,
            clear_auth=body.clearAuthSecrets,
            clear_variables=body.clearSecretVariables,
            updated_by=updated_by,
        )
        row = connection.execute("SELECT * FROM environments WHERE id=? AND project_id=?", (environment_id, project_id)).fetchone()
        return environment_wire(row, connection)


@router.post("/api/environments")
def create_environment(body: EnvironmentRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    return save_environment(body, project_id=auth.project_id, updated_by=auth.user_id)


@router.put("/api/environments/{environment_id}")
def update_environment(environment_id: str, body: EnvironmentRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    return save_environment(body, environment_id, project_id=auth.project_id, updated_by=auth.user_id)


@router.put("/api/environments/{environment_id}/secrets")
def update_environment_secrets(
    environment_id: str,
    body: EnvironmentSecretsRequest,
    auth: AuthContext = require_project("qa", token_scope="write"),
):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM environments WHERE id=? AND project_id=?", (environment_id, auth.project_id)
        ).fetchone()
        if not row:
            raise HTTPException(404, "环境不存在")
        save_environment_secrets(
            connection,
            environment_id,
            auth_secrets=body.authSecrets,
            secret_variables=body.secretVariables,
            timeout_sec=body.timeoutSec,
            clear_auth=body.clearAuthSecrets,
            clear_variables=body.clearSecretVariables,
            updated_by=auth.user_id,
        )
        connection.execute("UPDATE environments SET updated_at=? WHERE id=?", (rt.now(), environment_id))
        updated = connection.execute(
            "SELECT * FROM environments WHERE id=? AND project_id=?", (environment_id, auth.project_id)
        ).fetchone()
        return environment_wire(updated, connection)


@router.post("/api/environments/{environment_id}/activate")
def activate_environment(environment_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM environments WHERE id=? AND project_id=?", (environment_id, auth.project_id)
        ).fetchone()
        if not row:
            raise HTTPException(404, "环境不存在")
        if not row["is_active"]:
            updated_at = rt.now()
            connection.execute(
                "UPDATE environments SET is_active=0,updated_at=? WHERE project_id=? AND is_active=1",
                (updated_at, auth.project_id),
            )
            connection.execute(
                "UPDATE environments SET is_active=1,updated_at=? WHERE id=? AND project_id=?",
                (updated_at, environment_id, auth.project_id),
            )
        rows = connection.execute(
            "SELECT * FROM environments WHERE project_id=? ORDER BY is_active DESC, name, id",
            (auth.project_id,),
        ).fetchall()
        items = [environment_wire(row, connection) for row in rows]
    return {"items": items}
