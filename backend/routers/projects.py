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
from ..security.auth import DEFAULT_PROJECT_ID, ROLE_RANK, VALID_TOKEN_SCOPES

router = APIRouter()
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,47}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_PROJECT_COLOR = "#1d4ed8"


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    slug: str | None = Field(default=None, max_length=48)
    description: str = Field(default="", max_length=300)
    businessLine: str = Field(default="", max_length=60)
    color: str = Field(default=DEFAULT_PROJECT_COLOR, max_length=16)
    seedEnvironments: bool = True


class ProjectUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
    businessLine: str | None = Field(default=None, max_length=60)
    color: str | None = Field(default=None, max_length=16)
    archived: bool | None = None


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


def _normalize_color(value: str | None) -> str:
    cleaned = (value or "").strip()
    if cleaned and COLOR_RE.fullmatch(cleaned):
        return cleaned.lower()
    return DEFAULT_PROJECT_COLOR


def _project_wire(row, role: str = "owner") -> dict:
    keys = row.keys()
    return {
        "id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"],
        "businessLine": row["business_line"] if "business_line" in keys else "",
        "color": (row["color"] if "color" in keys else None) or DEFAULT_PROJECT_COLOR,
        "archivedAt": row["archived_at"] if "archived_at" in keys else None,
        "role": role,
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


@router.get("/api/projects")
def list_projects(auth: AuthContext = require_user()):
    with rt.db() as connection:
        return {"items": list_user_projects(connection, auth.user_id, auth.platform_role)}


@router.get("/api/projects/overview")
def projects_portfolio_overview(auth: AuthContext = require_user()):
    """Return every accessible project enriched with portfolio KPIs for the Projects Hub."""
    cutoff_7d = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
    with rt.db() as connection:
        projects = list_user_projects(connection, auth.user_id, auth.platform_role)
        items = []
        for proj in projects:
            pid = proj["id"]
            ep_count = connection.execute("SELECT COUNT(*) FROM endpoints WHERE project_id=?", (pid,)).fetchone()[0]
            case_count = connection.execute("SELECT COUNT(*) FROM cases WHERE project_id=?", (pid,)).fetchone()[0]
            plan_count = connection.execute("SELECT COUNT(*) FROM test_plans WHERE project_id=?", (pid,)).fetchone()[0]
            env_count = connection.execute("SELECT COUNT(*) FROM environments WHERE project_id=?", (pid,)).fetchone()[0]
            member_count = connection.execute(
                "SELECT COUNT(*) FROM project_members WHERE project_id=?", (pid,)
            ).fetchone()[0]
            runs_7d = connection.execute(
                """SELECT status, case_total, pass_count, fail_count
                   FROM runs
                   WHERE project_id=? AND started_at >= ? AND status NOT IN ('queued', 'running')""",
                (pid, cutoff_7d),
            ).fetchall()
            total_cases_7d = sum(int(r["case_total"] or 0) for r in runs_7d)
            pass_cases_7d = sum(int(r["pass_count"] or 0) for r in runs_7d)
            fail_cases_7d = sum(int(r["fail_count"] or 0) for r in runs_7d)
            pass_rate_7d = round(pass_cases_7d * 100.0 / total_cases_7d, 1) if total_cases_7d > 0 else None
            last_row = connection.execute(
                """SELECT id, name, status, case_total, pass_count, fail_count, environment_name, started_at
                   FROM runs WHERE project_id=? ORDER BY started_at DESC, id DESC LIMIT 1""",
                (pid,),
            ).fetchone()
            last_run = None
            if last_row:
                ct = int(last_row["case_total"] or 0)
                pc = int(last_row["pass_count"] or 0)
                last_run = {
                    "id": last_row["id"],
                    "name": last_row["name"],
                    "status": last_row["status"],
                    "environmentName": last_row["environment_name"],
                    "passRate": round(pc * 100.0 / ct, 1) if ct > 0 else None,
                    "startedAt": last_row["started_at"],
                }
            items.append({
                **proj,
                "stats": {
                    "endpointCount": ep_count,
                    "caseCount": case_count,
                    "planCount": plan_count,
                    "envCount": env_count,
                    "memberCount": member_count,
                    "runCount7d": len(runs_7d),
                    "passRate7d": pass_rate_7d,
                    "failCount7d": fail_cases_7d,
                },
                "lastRun": last_run,
            })
    return {"items": items}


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
    business_line = body.businessLine.strip()
    color = _normalize_color(body.color)
    ts = rt.now()
    project_id = uuid.uuid4().hex[:12]
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM projects WHERE lower(slug)=lower(?)", (slug,)).fetchone():
            raise HTTPException(409, "该项目标识已存在")
        connection.execute(
            """INSERT INTO projects(id, slug, name, description, business_line, color, created_by, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (project_id, slug, name, body.description.strip(), business_line, color, auth.user_id, ts, ts),
        )
        if auth.auth_type == "session":
            connection.execute(
                """INSERT INTO project_members(project_id, user_id, role, created_at)
                VALUES(?, ?, 'owner', ?)
                ON CONFLICT (project_id, user_id) DO NOTHING""",
                (project_id, auth.user_id, ts),
            )
        # Seed standard environment templates so the new business line is immediately ready.
        env_templates = (
            [("dev", "开发环境", 0), ("test", "测试环境", 1), ("staging", "预发环境", 0)]
            if body.seedEnvironments
            else [("test", "测试环境", 1)]
        )
        for suffix, env_name, is_active in env_templates:
            connection.execute(
                """INSERT INTO environments(id, project_id, name, base_url, auth_type, is_active, variables_json, updated_at)
                VALUES(?, ?, ?, '', 'bearer', ?, '[]', ?)""",
                (f"env-{project_id[:8]}-{suffix}", project_id, env_name, is_active, ts),
            )
        row = connection.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return _project_wire(row, "owner")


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
        business_line = body.businessLine.strip() if body.businessLine is not None else (row["business_line"] or "")
        color = _normalize_color(body.color) if body.color is not None else (row["color"] or DEFAULT_PROJECT_COLOR)
        archived_at = row["archived_at"]
        if body.archived is True:
            if project_id == DEFAULT_PROJECT_ID:
                raise HTTPException(400, "默认项目不可归档")
            active_count = connection.execute(
                "SELECT COUNT(*) FROM projects WHERE archived_at IS NULL"
            ).fetchone()[0]
            if active_count <= 1 and row["archived_at"] is None:
                raise HTTPException(400, "至少需保留一个活跃项目")
            archived_at = archived_at or rt.now()
        elif body.archived is False:
            archived_at = None
        connection.execute(
            """UPDATE projects
               SET name=?, description=?, business_line=?, color=?, archived_at=?, updated_at=?
               WHERE id=?""",
            (name, description, business_line, color, archived_at, rt.now(), project_id),
        )
        updated = connection.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return _project_wire(updated, "owner")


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
