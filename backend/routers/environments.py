"""Environment management routes."""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any
from urllib.parse import urlparse

import requests
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..runtime import rt
from ..environment_login import PASSWORD_VARIABLE, TOKEN_VARIABLE, direct_test_session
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
    raw_health = row["health_json"] if "health_json" in row.keys() else None
    health = None
    if raw_health:
        try:
            parsed = json.loads(raw_health)
            if isinstance(parsed, dict):
                health = parsed
        except (TypeError, ValueError):
            health = None
    return {
        "id": row["id"],
        "name": row["name"],
        "baseUrl": row["base_url"],
        "authType": row["auth_type"],
        "isActive": bool(row["is_active"]),
        "variables": enriched_variables,
        "configuredAuthKeys": secret_info["configuredAuthKeys"],
        "timeoutSec": secret_info["timeoutSec"],
        "health": health,
        "envTier": (row["env_tier"] if "env_tier" in row.keys() and row["env_tier"] else "test"),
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
    envTier: str | None = None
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
    allowed_tiers = {"dev", "test", "staging", "prod"}
    env_tier = body.envTier if body.envTier in allowed_tiers else None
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
                "INSERT INTO environments(id,project_id,name,base_url,auth_type,env_tier,variables_json,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (environment_id, project_id, name, base_url, auth_type, env_tier or "test", json.dumps(variables or [], ensure_ascii=False), rt.now()),
            )
        else:
            prev = connection.execute(
                "SELECT base_url FROM environments WHERE id=? AND project_id=?", (environment_id, project_id)
            ).fetchone()
            reset_health = bool(prev and (prev["base_url"] or "") != base_url)
            updated = connection.execute(
                """UPDATE environments SET name=?,base_url=?,auth_type=?,env_tier=COALESCE(?,env_tier),
                   variables_json=COALESCE(?,variables_json),
                   health_json=CASE WHEN ? THEN NULL ELSE health_json END,
                   updated_at=? WHERE id=? AND project_id=?""",
                (name, base_url, auth_type, env_tier, json.dumps(variables, ensure_ascii=False) if variables is not None else None,
                 1 if reset_health else 0, rt.now(), environment_id, project_id),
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


_HEALTH_PATH_RE = re.compile(r"^/(?:api(?:/v\d+)?/)?(?:healthz?|ping|readyz?|status|alive)/?$", re.IGNORECASE)


def _probe_environment_gateway(base_url: str, probe_candidates: list[str], timeout_sec: float = 5.0) -> dict[str, Any]:
    checked_at = rt.now()
    clean_url = (base_url or "").strip().rstrip("/")
    if not clean_url:
        return {
            "status": "unconfigured",
            "reachable": False,
            "healthy": False,
            "probePath": None,
            "httpStatus": None,
            "latencyMs": None,
            "message": "尚未配置 Base URL",
            "checkedAt": checked_at,
        }
    parsed = urlparse(clean_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {
            "status": "unreachable",
            "reachable": False,
            "healthy": False,
            "probePath": None,
            "httpStatus": None,
            "latencyMs": None,
            "message": "Base URL 格式无效，请检查地址（含多余空格或缺少协议）",
            "checkedAt": checked_at,
        }

    candidates = list(dict.fromkeys([*probe_candidates, "/api/health", "/health", "/"]))
    last_4xx: dict[str, Any] | None = None
    last_5xx: dict[str, Any] | None = None
    last_error: str | None = None

    with direct_test_session() as session:
        for path in candidates:
            target_url = clean_url + ("/" + path.lstrip("/") if path != "/" else "/")
            t0 = time.perf_counter()
            try:
                resp = session.get(target_url, timeout=timeout_sec, allow_redirects=True)
                latency_ms = max(1, round((time.perf_counter() - t0) * 1000))
            except requests.Timeout:
                last_error = f"连接超时（>{int(timeout_sec)}s）"
                break
            except requests.RequestException as exc:
                last_error = f"无法连接网关（{type(exc).__name__}）"
                break

            code = resp.status_code
            if 200 <= code < 400:
                return {
                    "status": "healthy",
                    "reachable": True,
                    "healthy": True,
                    "probePath": path,
                    "httpStatus": code,
                    "latencyMs": latency_ms,
                    "message": f"网关在线（GET {path} → HTTP {code} · {latency_ms} ms）",
                    "checkedAt": checked_at,
                }
            if 400 <= code < 500:
                last_4xx = {
                    "status": "healthy",
                    "reachable": True,
                    "healthy": True,
                    "probePath": path,
                    "httpStatus": code,
                    "latencyMs": latency_ms,
                    "message": f"网关可达（GET {path} → HTTP {code} · {latency_ms} ms）",
                    "checkedAt": checked_at,
                }
                # Continue trying next candidate (e.g. /api/health -> /health -> /) in case another returns 200.
                continue
            last_5xx = {
                "status": "degraded",
                "reachable": True,
                "healthy": False,
                "probePath": path,
                "httpStatus": code,
                "latencyMs": latency_ms,
                "message": f"网关响应异常（GET {path} → HTTP {code} · {latency_ms} ms）",
                "checkedAt": checked_at,
            }

    if last_4xx:
        return last_4xx
    if last_5xx:
        return last_5xx
    return {
        "status": "unreachable",
        "reachable": False,
        "healthy": False,
        "probePath": candidates[0] if candidates else "/",
        "httpStatus": None,
        "latencyMs": None,
        "message": last_error or "无法连接目标网关",
        "checkedAt": checked_at,
    }


def _project_health_candidates(connection, project_id: str) -> list[str]:
    rows = connection.execute(
        "SELECT path FROM endpoints WHERE project_id=? AND method='GET' AND security_json='[]'",
        (project_id,),
    ).fetchall()
    matches = [row["path"] for row in rows if _HEALTH_PATH_RE.fullmatch(row["path"] or "")]
    return list(dict.fromkeys(matches))[:3]


@router.post("/api/environments/{environment_id}/health")
def check_environment_health(
    environment_id: str,
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT * FROM environments WHERE id=? AND project_id=?", (environment_id, auth.project_id)
        ).fetchone()
        if not row:
            raise HTTPException(404, "环境不存在")
        candidates = _project_health_candidates(connection, auth.project_id)
        base_url = row["base_url"] or ""

    result = _probe_environment_gateway(base_url, candidates)
    with rt.db() as connection:
        connection.execute(
            "UPDATE environments SET health_json=? WHERE id=? AND project_id=?",
            (json.dumps(result, ensure_ascii=False), environment_id, auth.project_id),
        )
        updated = connection.execute(
            "SELECT * FROM environments WHERE id=? AND project_id=?", (environment_id, auth.project_id)
        ).fetchone()
        env_data = environment_wire(updated, connection)
    return {"health": result, "environment": env_data}


@router.post("/api/environments/health-check")
def check_all_environments_health(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute(
            "SELECT id, base_url FROM environments WHERE project_id=? ORDER BY is_active DESC, name, id",
            (auth.project_id,),
        ).fetchall()
        candidates = _project_health_candidates(connection, auth.project_id)

    results: dict[str, dict[str, Any]] = {}
    for row in rows:
        if (row["base_url"] or "").strip():
            results[row["id"]] = _probe_environment_gateway(row["base_url"], candidates)

    with rt.db() as connection:
        for env_id, result in results.items():
            connection.execute(
                "UPDATE environments SET health_json=? WHERE id=? AND project_id=?",
                (json.dumps(result, ensure_ascii=False), env_id, auth.project_id),
            )
        refreshed = connection.execute(
            "SELECT * FROM environments WHERE project_id=? ORDER BY is_active DESC, name, id",
            (auth.project_id,),
        ).fetchall()
        items = [environment_wire(row, connection) for row in refreshed]
    return {"items": items}
