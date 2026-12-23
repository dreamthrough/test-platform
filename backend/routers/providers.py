"""Server-side team AI model provider configuration (encrypted API keys)."""
from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, SecretStr

from ..runtime import rt
from ..ai_connection import AiConnection, _api_target, complete
from ..security import AuthContext, decrypt_secret, encrypt_secret, require_project

router = APIRouter()


class AiProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scope: Literal["project", "global"] = "project"
    baseUrl: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=200)
    apiKey: str = Field(min_length=1, max_length=8192)
    isDefault: bool = True


class AiProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    baseUrl: str | None = Field(default=None, min_length=1, max_length=2048)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    apiKey: str | None = Field(default=None, max_length=8192)
    isDefault: bool | None = None


def _provider_wire(row) -> dict:
    return {
        "id": row["id"],
        "projectId": row["project_id"],
        "scope": "global" if row["project_id"] is None else "project",
        "name": row["name"],
        "baseUrl": row["base_url"],
        "model": row["model"],
        "hasApiKey": bool(row["api_key_ciphertext"]),
        "isDefault": bool(row["is_default"]),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def resolve_ai_connection(connection, project_id: str, provided: AiConnection | None) -> AiConnection | None:
    """Use explicit caller connection when provided; otherwise load project or global server-side default."""
    if provided is not None:
        if provided.mode == "subscription" and not rt.SETTINGS.local_cli_enabled:
            raise HTTPException(400, "服务端部署模式未启用本机 CLI 订阅，请使用团队托管模型或 API Key")
        return provided
    row = connection.execute(
        """SELECT * FROM ai_providers
        WHERE project_id = ? OR project_id IS NULL
        ORDER BY CASE WHEN project_id = ? THEN 0 ELSE 1 END, is_default DESC, updated_at DESC
        LIMIT 1""",
        (project_id, project_id),
    ).fetchone()
    if not row:
        return None
    try:
        api_key = decrypt_secret(row["api_key_ciphertext"])
    except ValueError as error:
        raise HTTPException(500, str(error)) from None
    return AiConnection(mode="api", baseUrl=row["base_url"], model=row["model"], apiKey=SecretStr(api_key))


@router.get("/api/ai/providers")
def list_ai_providers(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute(
            """SELECT * FROM ai_providers
            WHERE project_id = ? OR project_id IS NULL
            ORDER BY CASE WHEN project_id = ? THEN 0 ELSE 1 END, is_default DESC, updated_at DESC""",
            (auth.project_id, auth.project_id),
        ).fetchall()
    return {"items": [_provider_wire(row) for row in rows], "localCliEnabled": rt.SETTINGS.local_cli_enabled}


@router.post("/api/ai/providers")
def create_ai_provider(body: AiProviderCreate, auth: AuthContext = require_project("qa", token_scope="write")):
    if body.scope == "global" and not auth.is_admin:
        raise HTTPException(403, "仅系统管理员可配置全局默认 AI 模型")
    target_project = None if body.scope == "global" else auth.project_id
    probe = AiConnection(mode="api", baseUrl=body.baseUrl, model=body.model, apiKey=SecretStr(body.apiKey))
    try:
        _api_target(probe)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    provider_id = uuid.uuid4().hex[:12]
    ts = rt.now()
    ciphertext = encrypt_secret(body.apiKey.strip())
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if body.isDefault:
            if target_project is None:
                connection.execute("UPDATE ai_providers SET is_default=0 WHERE project_id IS NULL")
            else:
                connection.execute("UPDATE ai_providers SET is_default=0 WHERE project_id=?", (target_project,))
        connection.execute(
            """INSERT INTO ai_providers(id, project_id, name, base_url, model, api_key_ciphertext, is_default, created_by, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                provider_id,
                target_project,
                body.name.strip(),
                body.baseUrl.strip().rstrip("/"),
                body.model.strip(),
                ciphertext,
                1 if body.isDefault else 0,
                auth.user_id,
                ts,
                ts,
            ),
        )
        row = connection.execute("SELECT * FROM ai_providers WHERE id=?", (provider_id,)).fetchone()
    return _provider_wire(row)


@router.put("/api/ai/providers/{provider_id}")
def update_ai_provider(provider_id: str, body: AiProviderUpdate, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM ai_providers WHERE id=?", (provider_id,)).fetchone()
        if not row:
            raise HTTPException(404, "AI 模型配置不存在")
        if row["project_id"] is None and not auth.is_admin:
            raise HTTPException(403, "仅系统管理员可修改全局 AI 模型配置")
        if row["project_id"] is not None and row["project_id"] != auth.project_id:
            raise HTTPException(404, "AI 模型配置不存在")

        name = body.name.strip() if body.name is not None else row["name"]
        base_url = body.baseUrl.strip().rstrip("/") if body.baseUrl is not None else row["base_url"]
        model = body.model.strip() if body.model is not None else row["model"]
        if body.apiKey and body.apiKey.strip():
            key_plain = body.apiKey.strip()
            ciphertext = encrypt_secret(key_plain)
        else:
            key_plain = decrypt_secret(row["api_key_ciphertext"])
            ciphertext = row["api_key_ciphertext"]
        try:
            _api_target(AiConnection(mode="api", baseUrl=base_url, model=model, apiKey=SecretStr(key_plain)))
        except ValueError as error:
            raise HTTPException(400, str(error)) from None

        is_default = (1 if body.isDefault else 0) if body.isDefault is not None else row["is_default"]
        if is_default:
            if row["project_id"] is None:
                connection.execute("UPDATE ai_providers SET is_default=0 WHERE project_id IS NULL")
            else:
                connection.execute("UPDATE ai_providers SET is_default=0 WHERE project_id=?", (row["project_id"],))
        connection.execute(
            """UPDATE ai_providers SET name=?, base_url=?, model=?, api_key_ciphertext=?, is_default=?, updated_at=?
            WHERE id=?""",
            (name, base_url, model, ciphertext, is_default, rt.now(), provider_id),
        )
        updated = connection.execute("SELECT * FROM ai_providers WHERE id=?", (provider_id,)).fetchone()
    return _provider_wire(updated)


@router.delete("/api/ai/providers/{provider_id}")
def delete_ai_provider(provider_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM ai_providers WHERE id=?", (provider_id,)).fetchone()
        if not row:
            raise HTTPException(404, "AI 模型配置不存在")
        if row["project_id"] is None and not auth.is_admin:
            raise HTTPException(403, "仅系统管理员可删除全局 AI 模型配置")
        if row["project_id"] is not None and row["project_id"] != auth.project_id:
            raise HTTPException(404, "AI 模型配置不存在")
        connection.execute("DELETE FROM ai_providers WHERE id=?", (provider_id,))
    return {"id": provider_id}


@router.post("/api/ai/providers/{provider_id}/test")
def test_ai_provider(provider_id: str, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT * FROM ai_providers WHERE id=? AND (project_id=? OR project_id IS NULL)",
            (provider_id, auth.project_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "AI 模型配置不存在")
        api_key = decrypt_secret(row["api_key_ciphertext"])
    conn_cfg = AiConnection(mode="api", baseUrl=row["base_url"], model=row["model"], apiKey=SecretStr(api_key))
    try:
        complete(conn_cfg, "This is a connectivity check. Reply with OK only.", test=True)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    return {"ok": True}
