"""Authentication, initial setup, and team user management routes."""
from __future__ import annotations

import re
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..runtime import rt
from ..security import (
    DEFAULT_PROJECT_ID,
    SESSION_COOKIE,
    AuthContext,
    auth_required,
    clear_session_cookie,
    create_session_token,
    hash_password,
    list_user_projects,
    require_admin,
    require_user,
    set_session_cookie,
    verify_password,
    verify_session_token,
)

router = APIRouter()
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,48}$")


def _user_wire(row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row["email"],
        "displayName": row["display_name"],
        "role": row["role"],
        "isActive": bool(row["is_active"]),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


class SetupRequest(BaseModel):
    username: str = Field(min_length=2, max_length=48)
    password: str = Field(min_length=6, max_length=128)
    displayName: str = Field(default="", max_length=80)
    email: str | None = Field(default=None, max_length=160)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=1, max_length=128)


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=2, max_length=48)
    password: str = Field(min_length=6, max_length=128)
    displayName: str = Field(default="", max_length=80)
    email: str | None = Field(default=None, max_length=160)
    role: Literal["admin", "member"] = "member"


class UserUpdateRequest(BaseModel):
    displayName: str | None = Field(default=None, max_length=80)
    email: str | None = Field(default=None, max_length=160)
    role: Literal["admin", "member"] | None = None
    isActive: bool | None = None
    password: str | None = Field(default=None, min_length=6, max_length=128)


@router.get("/api/auth/status")
def auth_status(request: Request):
    required = auth_required()
    with rt.db() as connection:
        user_count = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        needs_setup = user_count == 0
        cookie_token = (request.cookies.get(SESSION_COOKIE) or "").strip()
        bearer = (request.headers.get("authorization") or "").strip()
        raw_jwt = bearer[7:].strip() if bearer.lower().startswith("bearer ") and not bearer[7:].strip().startswith("pat_") else cookie_token
        if raw_jwt:
            claims = verify_session_token(raw_jwt)
            if claims:
                user = connection.execute("SELECT * FROM users WHERE id=? AND is_active=1", (claims["sub"],)).fetchone()
                if user:
                    return {
                        "authRequired": required,
                        "needsSetup": False,
                        "authenticated": True,
                        "user": _user_wire(user),
                        "projects": list_user_projects(connection, user["id"], user["role"]),
                    }
        if not required:
            return {
                "authRequired": False,
                "needsSetup": needs_setup,
                "authenticated": True,
                "user": {
                    "id": "local-admin",
                    "username": "local",
                    "email": None,
                    "displayName": "本地管理员",
                    "role": "admin",
                    "isActive": True,
                },
                "projects": list_user_projects(connection, "local-admin", "admin"),
            }
        return {
            "authRequired": True,
            "needsSetup": needs_setup,
            "authenticated": False,
            "user": None,
            "projects": [],
        }


@router.post("/api/auth/setup")
def bootstrap_admin(body: SetupRequest, response: Response):
    username = body.username.strip()
    if not USERNAME_RE.fullmatch(username):
        raise HTTPException(400, "用户名需为 2-48 位字母、数字、点、下划线或连字符")
    email = (body.email or "").strip() or None
    display_name = body.displayName.strip() or username
    ts = rt.now()
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
            raise HTTPException(409, "平台已完成初始化，请直接登录")
        user_id = uuid.uuid4().hex[:12]
        connection.execute(
            """INSERT INTO users(id, username, email, display_name, password_hash, role, is_active, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, 'admin', 1, ?, ?)""",
            (user_id, username, email, display_name, hash_password(body.password), ts, ts),
        )
        connection.execute(
            """INSERT INTO project_members(project_id, user_id, role, created_at)
            VALUES(?, ?, 'owner', ?)
            ON CONFLICT (project_id, user_id) DO NOTHING""",
            (DEFAULT_PROJECT_ID, user_id, ts),
        )
        user = connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        projects = list_user_projects(connection, user_id, "admin")
    token = create_session_token(user["id"], user["username"], user["role"])
    set_session_cookie(response, token)
    return {"user": _user_wire(user), "projects": projects, "accessToken": token}


@router.post("/api/auth/login")
def login(body: LoginRequest, response: Response):
    identifier = body.username.strip()
    with rt.db() as connection:
        user = connection.execute(
            "SELECT * FROM users WHERE lower(username)=lower(?) OR (email IS NOT NULL AND lower(email)=lower(?))",
            (identifier, identifier),
        ).fetchone()
        if not user or not verify_password(body.password, user["password_hash"]):
            raise HTTPException(401, "用户名或密码错误")
        if not user["is_active"]:
            raise HTTPException(403, "账号已停用，请联系管理员")
        projects = list_user_projects(connection, user["id"], user["role"])
    token = create_session_token(user["id"], user["username"], user["role"])
    set_session_cookie(response, token)
    return {"user": _user_wire(user), "projects": projects, "accessToken": token}


@router.post("/api/auth/logout")
def logout(response: Response):
    clear_session_cookie(response)
    return {"ok": True}


@router.get("/api/auth/me")
def me(auth: AuthContext = require_user()):
    with rt.db() as connection:
        if auth.auth_type == "local_bypass":
            user_data = {
                "id": auth.user_id,
                "username": auth.username,
                "email": None,
                "displayName": auth.display_name,
                "role": auth.platform_role,
                "isActive": True,
            }
        else:
            row = connection.execute("SELECT * FROM users WHERE id=?", (auth.user_id,)).fetchone()
            user_data = _user_wire(row) if row else {
                "id": auth.user_id,
                "username": auth.username,
                "displayName": auth.display_name,
                "role": auth.platform_role,
                "isActive": True,
            }
        projects = list_user_projects(connection, auth.user_id, auth.platform_role)
    return {"user": user_data, "projects": projects}


@router.get("/api/users")
def list_users(_admin: AuthContext = require_admin()):
    with rt.db() as connection:
        rows = connection.execute("SELECT * FROM users ORDER BY created_at ASC, username ASC").fetchall()
    return {"items": [_user_wire(row) for row in rows]}


@router.post("/api/users")
def create_user(body: UserCreateRequest, _admin: AuthContext = require_admin()):
    username = body.username.strip()
    if not USERNAME_RE.fullmatch(username):
        raise HTTPException(400, "用户名需为 2-48 位字母、数字、点、下划线或连字符")
    email = (body.email or "").strip() or None
    display_name = body.displayName.strip() or username
    ts = rt.now()
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM users WHERE lower(username)=lower(?)", (username,)).fetchone():
            raise HTTPException(409, "该用户名已存在")
        if email and connection.execute("SELECT 1 FROM users WHERE lower(email)=lower(?)", (email,)).fetchone():
            raise HTTPException(409, "该邮箱已存在")
        user_id = uuid.uuid4().hex[:12]
        connection.execute(
            """INSERT INTO users(id, username, email, display_name, password_hash, role, is_active, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (user_id, username, email, display_name, hash_password(body.password), body.role, ts, ts),
        )
        row = connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return _user_wire(row)


@router.patch("/api/users/{user_id}")
def update_user(user_id: str, body: UserUpdateRequest, admin: AuthContext = require_admin()):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "用户不存在")
        if user_id == admin.user_id and (body.isActive is False or body.role == "member"):
            raise HTTPException(400, "不能停用或降级当前登录的管理员账号")
        display_name = body.displayName.strip() if body.displayName is not None else row["display_name"]
        email = (body.email.strip() or None) if body.email is not None else row["email"]
        role = body.role if body.role is not None else row["role"]
        is_active = (1 if body.isActive else 0) if body.isActive is not None else row["is_active"]
        password_hash = hash_password(body.password) if body.password else row["password_hash"]
        if email and connection.execute(
            "SELECT 1 FROM users WHERE lower(email)=lower(?) AND id<>?", (email, user_id)
        ).fetchone():
            raise HTTPException(409, "该邮箱已被其他用户使用")
        connection.execute(
            """UPDATE users SET display_name=?, email=?, role=?, is_active=?, password_hash=?, updated_at=?
            WHERE id=?""",
            (display_name or row["username"], email, role, is_active, password_hash, rt.now(), user_id),
        )
        updated = connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return _user_wire(updated)
