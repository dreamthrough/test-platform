"""Project workspaces, project members (RBAC), and CI API token management routes."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..runtime import rt
from ..security import (
    AuthContext,
    generate_api_token,
    list_user_projects,
    require_user,
)
from ..security.auth import ROLE_RANK, VALID_TOKEN_SCOPES

router = APIRouter()
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,47}$")


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    slug: str | None = Field(default=None, max_length=48)
    description: str = Field(default="", max_length=300)


class ProjectUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)


class MemberUpsertRequest(BaseModel):
    userId: str = Field(min_length=1, max_length=64)
    role: Literal["owner", "qa", "dev", "viewer"] = "qa"


class TokenCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[Literal["read", "run", "write", "ci"]] = Field(default_factory=lambda: ["read", "run", "ci"])
    expiresInDays: int | None = Field(default=90, ge=1, le=3650)


def _require_project_membership(connection, auth: AuthContext, project_id: str, min_role: str = "viewer") -> None:
    if not connection.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        raise HTTPException(404, "项目不存在")
    if auth.is_admin:
        return
    if auth.auth_type == "token":
        if auth.project_id != project_id:
            raise HTTPException(403, "无权访问该项目")
        if ROLE_RANK[auth.project_role] < ROLE_RANK[min_role]:
            raise HTTPException(403, "权限不足")
        return
    row = connection.execute(
        "SELECT role FROM project_members WHERE project_id=? AND user_id=?",
        (project_id, auth.user_id),
    ).fetchone()
    if not row or ROLE_RANK.get(row["role"], 0) < ROLE_RANK[min_role]:
        raise HTTPException(403, "无权操作该项目")


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")
    if len(cleaned) >= 2 and SLUG_RE.fullmatch(cleaned[:48]):
        return cleaned[:48]
    return f"proj-{uuid.uuid4().hex[:8]}"


@router.get("/api/projects")
def list_projects(auth: AuthContext = require_user()):
    with rt.db() as connection:
        return {"items": list_user_projects(connection, auth.user_id, auth.platform_role)}


@router.post("/api/projects")
def create_project(body: ProjectCreateRequest, auth: AuthContext = require_user()):
    if auth.auth_type == "token":
        raise HTTPException(403, "API Token 不能创建项目")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "项目名称不能为空")
    slug = (body.slug or "").strip().lower() or _slugify(name)
    if not SLUG_RE.fullmatch(slug):
        raise HTTPException(400, "项目标识需为 2-48 位小写字母、数字、下划线或连字符")
    ts = rt.now()
    project_id = uuid.uuid4().hex[:12]
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM projects WHERE lower(slug)=lower(?)", (slug,)).fetchone():
            raise HTTPException(409, "该项目标识已存在")
        connection.execute(
            """INSERT INTO projects(id, slug, name, description, created_by, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?)""",
            (project_id, slug, name, body.description.strip(), auth.user_id, ts, ts),
        )
        if auth.auth_type == "session":
            connection.execute(
                """INSERT INTO project_members(project_id, user_id, role, created_at)
                VALUES(?, ?, 'owner', ?)
                ON CONFLICT (project_id, user_id) DO NOTHING""",
                (project_id, auth.user_id, ts),
            )
        # Seed a default environment for the new project so it is immediately usable.
        connection.execute(
            """INSERT INTO environments(id, project_id, name, base_url, auth_type, is_active, variables_json, updated_at)
            VALUES(?, ?, '测试环境', '', 'bearer', 1, '[]', ?)""",
            (f"env-{project_id[:8]}", project_id, ts),
        )
        row = connection.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return {
        "id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"],
        "role": "owner",
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


@router.patch("/api/projects/{project_id}")
def update_project(project_id: str, body: ProjectUpdateRequest, auth: AuthContext = require_user()):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_project_membership(connection, auth, project_id, "owner")
        row = connection.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        name = body.name.strip() if body.name is not None else row["name"]
        if not name:
            raise HTTPException(400, "项目名称不能为空")
        description = body.description.strip() if body.description is not None else row["description"]
        connection.execute(
            "UPDATE projects SET name=?, description=?, updated_at=? WHERE id=?",
            (name, description, rt.now(), project_id),
        )
        updated = connection.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return {
        "id": updated["id"],
        "slug": updated["slug"],
        "name": updated["name"],
        "description": updated["description"],
        "role": "owner",
        "createdAt": updated["created_at"],
        "updatedAt": updated["updated_at"],
    }


@router.get("/api/projects/{project_id}/members")
def list_project_members(project_id: str, auth: AuthContext = require_user()):
    with rt.db() as connection:
        _require_project_membership(connection, auth, project_id, "viewer")
        rows = connection.execute(
            """SELECT m.user_id, m.role, m.created_at, u.username, u.display_name, u.email, u.role AS platform_role, u.is_active
            FROM project_members m
            JOIN users u ON u.id = m.user_id
            WHERE m.project_id=?
            ORDER BY m.created_at ASC, u.username ASC""",
            (project_id,),
        ).fetchall()
    return {
        "items": [
            {
                "userId": row["user_id"],
                "username": row["username"],
                "displayName": row["display_name"],
                "email": row["email"],
                "platformRole": row["platform_role"],
                "isActive": bool(row["is_active"]),
                "role": row["role"],
                "createdAt": row["created_at"],
            }
            for row in rows
        ]
    }


@router.post("/api/projects/{project_id}/members")
def upsert_project_member(project_id: str, body: MemberUpsertRequest, auth: AuthContext = require_user()):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_project_membership(connection, auth, project_id, "owner")
        user = connection.execute("SELECT * FROM users WHERE id=?", (body.userId,)).fetchone()
        if not user:
            raise HTTPException(404, "用户不存在")
        connection.execute(
            """INSERT INTO project_members(project_id, user_id, role, created_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT (project_id, user_id) DO UPDATE SET role=excluded.role""",
            (project_id, body.userId, body.role, rt.now()),
        )
    return {
        "userId": user["id"],
        "username": user["username"],
        "displayName": user["display_name"],
        "role": body.role,
    }


@router.delete("/api/projects/{project_id}/members/{user_id}")
def remove_project_member(project_id: str, user_id: str, auth: AuthContext = require_user()):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_project_membership(connection, auth, project_id, "owner")
        deleted = connection.execute(
            "DELETE FROM project_members WHERE project_id=? AND user_id=?",
            (project_id, user_id),
        )
        if not deleted.rowcount:
            raise HTTPException(404, "项目成员不存在")
    return {"projectId": project_id, "userId": user_id}


@router.get("/api/projects/{project_id}/tokens")
def list_project_tokens(project_id: str, auth: AuthContext = require_user()):
    with rt.db() as connection:
        _require_project_membership(connection, auth, project_id, "owner")
        rows = connection.execute(
            """SELECT id, project_id, user_id, name, token_prefix, scopes_json, expires_at, last_used_at, revoked_at, created_at
            FROM api_tokens
            WHERE project_id=?
            ORDER BY created_at DESC, id DESC""",
            (project_id,),
        ).fetchall()
    return {
        "items": [
            {
                "id": row["id"],
                "projectId": row["project_id"],
                "name": row["name"],
                "tokenPrefix": row["token_prefix"],
                "scopes": json.loads(row["scopes_json"] or "[]"),
                "expiresAt": row["expires_at"],
                "lastUsedAt": row["last_used_at"],
                "revokedAt": row["revoked_at"],
                "createdAt": row["created_at"],
            }
            for row in rows
        ]
    }


@router.post("/api/projects/{project_id}/tokens")
def create_project_token(project_id: str, body: TokenCreateRequest, auth: AuthContext = require_user()):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "令牌名称不能为空")
    scopes = [scope for scope in dict.fromkeys(body.scopes) if scope in VALID_TOKEN_SCOPES]
    if not scopes:
        raise HTTPException(400, "请至少选择一个权限范围")
    plaintext, prefix, token_hash = generate_api_token()
    token_id = uuid.uuid4().hex[:12]
    ts = rt.now()
    expires_at = (
        (datetime.now(timezone.utc) + timedelta(days=body.expiresInDays)).isoformat(timespec="seconds")
        if body.expiresInDays
        else None
    )
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_project_membership(connection, auth, project_id, "owner")
        connection.execute(
            """INSERT INTO api_tokens(id, project_id, user_id, name, token_prefix, token_hash, scopes_json, expires_at, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (token_id, project_id, auth.user_id, name, prefix, token_hash, json.dumps(scopes), expires_at, ts),
        )
    return {
        "id": token_id,
        "projectId": project_id,
        "name": name,
        "tokenPrefix": prefix,
        "token": plaintext,
        "scopes": scopes,
        "expiresAt": expires_at,
        "createdAt": ts,
    }


@router.delete("/api/projects/{project_id}/tokens/{token_id}")
def revoke_project_token(project_id: str, token_id: str, auth: AuthContext = require_user()):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_project_membership(connection, auth, project_id, "owner")
        updated = connection.execute(
            "UPDATE api_tokens SET revoked_at=? WHERE id=? AND project_id=? AND revoked_at IS NULL",
            (rt.now(), token_id, project_id),
        )
        if not updated.rowcount:
            raise HTTPException(404, "API Token 不存在或已撤销")
    return {"id": token_id, "revoked": True}
