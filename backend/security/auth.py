"""Authentication, session signing, CI API tokens, and project RBAC dependencies."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from fastapi import Depends, HTTPException, Request, Response

from ..runtime import rt

DEFAULT_PROJECT_ID = "default"
SESSION_COOKIE = "agent_session"
ROLE_RANK: dict[str, int] = {
    "viewer": 10,
    "dev": 20,
    "qa": 30,
    "owner": 40,
}
VALID_PROJECT_ROLES = tuple(ROLE_RANK.keys())
VALID_TOKEN_SCOPES = ("read", "run", "write", "ci")


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * ((4 - len(encoded) % 4) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${_b64url_encode(salt)}${_b64url_encode(derived)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n_s, r_s, p_s, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = _b64url_decode(salt_b64)
        expected = _b64url_decode(hash_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _signing_key() -> bytes:
    configured = (os.environ.get("PLATFORM_SECRET_KEY") or "").strip()
    if configured:
        return hashlib.sha256(configured.encode("utf-8")).digest()
    key_file = rt.LOCAL_DIR / ".secret_key"
    try:
        if key_file.is_file():
            raw = key_file.read_text(encoding="utf-8").strip()
            if raw:
                return hashlib.sha256(raw.encode("utf-8")).digest()
        rt.LOCAL_DIR.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_urlsafe(48)
        fd = os.open(key_file, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(generated)
        return hashlib.sha256(generated.encode("utf-8")).digest()
    except OSError:
        return hashlib.sha256(b"interface-test-ephemeral-dev-key").digest()


def create_session_token(user_id: str, username: str, role: str, *, ttl_hours: int | None = None) -> str:
    ttl = ttl_hours if ttl_hours is not None else rt.SETTINGS.session_ttl_hours
    now_ts = int(time.time())
    header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload = _b64url_encode(
        json.dumps(
            {"sub": user_id, "username": username, "role": role, "iat": now_ts, "exp": now_ts + ttl * 3600},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = _b64url_encode(hmac.new(_signing_key(), signing_input, hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


def verify_session_token(token: str) -> dict | None:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        header_b64, payload_b64, sig_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = _b64url_encode(hmac.new(_signing_key(), signing_input, hashlib.sha256).digest())
        if not hmac.compare_digest(sig_b64, expected_sig):
            return None
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if not isinstance(payload, dict) or int(payload.get("exp", 0)) <= int(time.time()):
            return None
        if not payload.get("sub"):
            return None
        return payload
    except Exception:
        return None


def generate_api_token() -> tuple[str, str, str]:
    raw = "pat_" + secrets.token_urlsafe(32)
    return raw, raw[:12], hash_api_token(raw)


def hash_api_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def auth_required() -> bool:
    raw = os.environ.get("AUTH_REQUIRED")
    if raw is not None and raw.strip():
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return bool(rt.current_database_url())


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=rt.SETTINGS.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=rt.SETTINGS.cookie_secure,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE, path="/")


@dataclass(frozen=True)
class AuthContext:
    user_id: str
    username: str
    display_name: str
    platform_role: Literal["admin", "member"]
    project_id: str
    project_role: Literal["owner", "qa", "dev", "viewer"]
    auth_type: Literal["session", "token", "local_bypass"]
    token_scopes: frozenset[str] = frozenset()

    @property
    def is_admin(self) -> bool:
        return self.platform_role == "admin"


def _effective_scopes(scopes: set[str]) -> set[str]:
    effective = set(scopes)
    if "write" in effective:
        effective.update({"read", "run"})
    if "ci" in effective or "run" in effective:
        effective.add("read")
    if "ci" in effective:
        effective.add("run")
    return effective


def _token_role(scopes: set[str]) -> Literal["owner", "qa", "dev", "viewer"]:
    eff = _effective_scopes(scopes)
    if "write" in eff:
        return "qa"
    if "run" in eff:
        return "dev"
    return "viewer"


def _requested_project_id(request: Request) -> str | None:
    header_val = (request.headers.get("x-project-id") or "").strip()
    if header_val:
        return header_val
    query_val = (request.query_params.get("projectId") or "").strip()
    if query_val:
        return query_val
    return None


def _extract_bearer(request: Request) -> str | None:
    auth_header = (request.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    api_token = (request.headers.get("x-api-token") or "").strip()
    return api_token or None


def list_user_projects(connection, user_id: str, platform_role: str) -> list[dict]:
    if platform_role == "admin":
        rows = connection.execute("SELECT * FROM projects ORDER BY created_at ASC, id ASC").fetchall()
        return [
            {
                "id": row["id"],
                "slug": row["slug"],
                "name": row["name"],
                "description": row["description"],
                "role": "owner",
                "createdAt": row["created_at"],
                "updatedAt": row["updated_at"],
            }
            for row in rows
        ]
    rows = connection.execute(
        """SELECT p.*, m.role AS member_role
        FROM projects p
        JOIN project_members m ON m.project_id = p.id
        WHERE m.user_id = ?
        ORDER BY p.created_at ASC, p.id ASC""",
        (user_id,),
    ).fetchall()
    return [
        {
            "id": row["id"],
            "slug": row["slug"],
            "name": row["name"],
            "description": row["description"],
            "role": row["member_role"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }
        for row in rows
    ]


def ensure_bootstrap_data(connection) -> None:
    """Seed the default project and optional env-configured bootstrap admin user."""
    ts = rt.now()
    connection.execute(
        """INSERT INTO projects(id, slug, name, description, created_by, created_at, updated_at)
        VALUES(?, ?, ?, ?, NULL, ?, ?)
        ON CONFLICT (id) DO NOTHING""",
        (DEFAULT_PROJECT_ID, "default", "默认项目", "默认接口自动化工作空间", ts, ts),
    )

    admin_user = (os.environ.get("ADMIN_USERNAME") or rt.SETTINGS.bootstrap_admin_username).strip()
    admin_pass = (os.environ.get("ADMIN_PASSWORD") or rt.SETTINGS.bootstrap_admin_password).strip()
    admin_email = (os.environ.get("ADMIN_EMAIL") or rt.SETTINGS.bootstrap_admin_email).strip() or None
    if admin_user and admin_pass:
        existing_count = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if existing_count == 0:
            user_id = uuid.uuid4().hex[:12]
            connection.execute(
                """INSERT INTO users(id, username, email, display_name, password_hash, role, is_active, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, 'admin', 1, ?, ?)""",
                (user_id, admin_user, admin_email, admin_user, hash_password(admin_pass), ts, ts),
            )
            connection.execute(
                """INSERT INTO project_members(project_id, user_id, role, created_at)
                VALUES(?, ?, 'owner', ?)
                ON CONFLICT (project_id, user_id) DO NOTHING""",
                (DEFAULT_PROJECT_ID, user_id, ts),
            )


def _authenticate_request(
    request: Request,
    *,
    min_role: str = "viewer",
    token_scope: str | None = "read",
    require_project_access: bool = True,
) -> AuthContext:
    bearer = _extract_bearer(request)
    cookie_token = (request.cookies.get(SESSION_COOKIE) or "").strip() or None
    requested_project = _requested_project_id(request)

    # CSRF guard for browser-originated mutating requests not carrying an explicit Bearer token.
    if not bearer and request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
        if (request.headers.get("sec-fetch-site") or "").lower() == "cross-site":
            raise HTTPException(403, "拒绝跨站请求")

    # 1. CI API Token authentication (`pat_...`)
    if bearer and bearer.startswith("pat_"):
        token_hash = hash_api_token(bearer)
        with rt.db() as connection:
            row = connection.execute(
                "SELECT * FROM api_tokens WHERE token_hash=? AND revoked_at IS NULL",
                (token_hash,),
            ).fetchone()
            if not row:
                raise HTTPException(401, "API Token 无效或已撤销")
            if row["expires_at"]:
                try:
                    if datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):
                        raise HTTPException(401, "API Token 已过期")
                except ValueError:
                    pass
            if requested_project and requested_project != row["project_id"]:
                raise HTTPException(403, "API Token 仅限所属项目使用")
            try:
                scopes = set(json.loads(row["scopes_json"] or "[]"))
            except (TypeError, ValueError):
                scopes = set()
            effective = _effective_scopes(scopes)
            if token_scope and token_scope not in effective:
                raise HTTPException(403, f"API Token 缺少 {token_scope} 权限")
            role = _token_role(scopes)
            if require_project_access and ROLE_RANK[role] < ROLE_RANK[min_role]:
                raise HTTPException(403, "API Token 权限不足")
            connection.execute(
                "UPDATE api_tokens SET last_used_at=? WHERE id=?",
                (rt.now(), row["id"]),
            )
            return AuthContext(
                user_id=row["user_id"] or f"token:{row['id']}",
                username=f"token:{row['name']}",
                display_name=row["name"],
                platform_role="member",
                project_id=row["project_id"],
                project_role=role,
                auth_type="token",
                token_scopes=frozenset(effective),
            )

    # 2. Session JWT authentication (Bearer JWT or HttpOnly Cookie)
    raw_jwt = bearer or cookie_token
    if raw_jwt:
        claims = verify_session_token(raw_jwt)
        if not claims:
            raise HTTPException(401, "登录状态已失效，请重新登录")
        with rt.db() as connection:
            user = connection.execute("SELECT * FROM users WHERE id=?", (claims["sub"],)).fetchone()
            if not user or not user["is_active"]:
                raise HTTPException(401, "账号不存在或已停用")
            platform_role = "admin" if user["role"] == "admin" else "member"
            if not require_project_access:
                return AuthContext(
                    user_id=user["id"],
                    username=user["username"],
                    display_name=user["display_name"],
                    platform_role=platform_role,
                    project_id=requested_project or DEFAULT_PROJECT_ID,
                    project_role="owner" if platform_role == "admin" else "viewer",
                    auth_type="session",
                )
            project_id = requested_project
            if not project_id:
                accessible = list_user_projects(connection, user["id"], platform_role)
                if not accessible:
                    raise HTTPException(403, "当前账号尚未加入任何项目")
                project_id = accessible[0]["id"]
            project = connection.execute("SELECT id FROM projects WHERE id=?", (project_id,)).fetchone()
            if not project:
                raise HTTPException(404, "项目不存在")
            if platform_role == "admin":
                project_role: Literal["owner", "qa", "dev", "viewer"] = "owner"
            else:
                member = connection.execute(
                    "SELECT role FROM project_members WHERE project_id=? AND user_id=?",
                    (project_id, user["id"]),
                ).fetchone()
                if not member or member["role"] not in ROLE_RANK:
                    raise HTTPException(403, "无权访问该项目")
                project_role = member["role"]
            if ROLE_RANK[project_role] < ROLE_RANK[min_role]:
                raise HTTPException(403, "当前项目角色权限不足")
            return AuthContext(
                user_id=user["id"],
                username=user["username"],
                display_name=user["display_name"],
                platform_role=platform_role,
                project_id=project_id,
                project_role=project_role,
                auth_type="session",
            )

    # 3. No credentials provided
    if auth_required():
        raise HTTPException(401, "请先登录")

    project_id = requested_project or DEFAULT_PROJECT_ID
    if require_project_access and requested_project:
        with rt.db() as connection:
            if not connection.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
                raise HTTPException(404, "项目不存在")
    return AuthContext(
        user_id="local-admin",
        username="local",
        display_name="本地管理员",
        platform_role="admin",
        project_id=project_id,
        project_role="owner",
        auth_type="local_bypass",
    )


def require_user():
    def _dep(request: Request) -> AuthContext:
        return _authenticate_request(request, require_project_access=False)

    return Depends(_dep)


def require_admin():
    def _dep(request: Request) -> AuthContext:
        ctx = _authenticate_request(request, require_project_access=False)
        if not ctx.is_admin:
            raise HTTPException(403, "需要系统管理员权限")
        return ctx

    return Depends(_dep)


def require_project(min_role: str = "viewer", *, token_scope: str | None = "read"):
    def _dep(request: Request) -> AuthContext:
        return _authenticate_request(
            request,
            min_role=min_role,
            token_scope=token_scope,
            require_project_access=True,
        )

    return Depends(_dep)
