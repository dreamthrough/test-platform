"""Specs, overview, health, and interactive endpoint catalog routes."""
from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import urlparse

import httpx
import requests
from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..runtime import rt
from ..security import AuthContext, require_project
from ..environment_login import (
    ACCOUNT_VARIABLE, PASSWORD_VARIABLE, TOKEN_VARIABLE, LoginError, bearer_token,
    direct_test_session, is_login_route, login_variables, needs_environment_token,
    response_access_token,
)
from ..pytest_harness.diagnostics import MissingFieldsError
from ..pytest_harness.test_generated import redact_text, request_step, safe_preview
from ..pytest_harness.variables import VariableError, resolve_auth, resolve_case
from ..services.execution import login_endpoint_for_run, request_contract
from ..services.openapi import (
    MAX_SPEC_BYTES, SwaggerPage, UrlImport, canonical_json, decode_endpoint, deduplicate_endpoints,
    document_url, infer_document_format, is_html_document, parse_document, persist_endpoints,
    positive_status, read_online_document, security_schemes_from_document, source_media_type,
)
from ..services.secrets import resolve_runtime_secrets
from ..services.spec_diff import record_spec_diff, spec_diff_wire

ENVIRONMENT_BEARER_VARIABLES = ("access_token", "bearer_token", "token")
router = APIRouter()


@router.get("/api/health")
def health():
    return {"status": "ok"}


@router.get("/api/overview")
def overview(auth: AuthContext = require_project("viewer", token_scope="read")):
    pid = auth.project_id
    with rt.db() as connection:
        return {
            "endpointCount": connection.execute("SELECT COUNT(*) FROM endpoints WHERE project_id=?", (pid,)).fetchone()[0],
            "caseCount": connection.execute("SELECT COUNT(*) FROM cases WHERE project_id=?", (pid,)).fetchone()[0],
            "runCount": connection.execute("SELECT COUNT(*) FROM runs WHERE project_id=?", (pid,)).fetchone()[0],
            "failCount": connection.execute("SELECT COALESCE(SUM(fail_count),0) FROM runs WHERE project_id=?", (pid,)).fetchone()[0],
            "specCount": connection.execute("SELECT COUNT(*) FROM specs WHERE project_id=?", (pid,)).fetchone()[0],
        }


@router.get("/api/specs")
def list_specs(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute(
            """SELECT s.*, COUNT(DISTINCT se.endpoint_id) endpoint_count
            FROM specs s LEFT JOIN spec_endpoints se ON se.spec_id=s.id
            WHERE s.project_id=?
            GROUP BY s.id ORDER BY s.id DESC""",
            (auth.project_id,),
        ).fetchall()
    items = []
    for row in rows:
        source = urlparse(row["source_url"] or "")
        items.append({"id": row["id"], "title": row["title"], "sourceLabel": row["source_label"],
                      "sourceLocation": f"{source.hostname}{source.path}" if source.hostname else None,
                      "endpointCount": row["endpoint_count"], "importedAt": row["imported_at"]})
    return {"items": items}


def store_spec(
    document: dict[str, Any],
    source_label: str,
    source_type: str,
    *,
    project_id: str = "default",
    raw_document: bytes | None = None,
    source_url: str | None = None,
    source_format: str | None = None,
):
    title = ((document.get("info") or {}).get("title") or "未命名接口文档").strip()
    raw_json = json.dumps(document, ensure_ascii=False, sort_keys=True)
    if raw_document is None:
        raw_document = raw_json.encode("utf-8")
    source_format = source_format or infer_document_format(raw_document)
    content_sha256 = hashlib.sha256(raw_document).hexdigest()
    fingerprint = canonical_json(document)
    with rt.db() as connection:
        previous_row = connection.execute(
            "SELECT id, raw_json FROM specs WHERE project_id=? AND title=? ORDER BY id DESC LIMIT 1",
            (project_id, title),
        ).fetchone()
        previous_doc = None
        previous_spec_id = None
        if previous_row:
            previous_spec_id = previous_row["id"]
            try:
                previous_doc = json.loads(previous_row["raw_json"])
            except (TypeError, ValueError):
                previous_doc = None
        candidates = connection.execute(
            "SELECT id,raw_json FROM specs WHERE project_id=? AND title=? AND source_label=? AND source_type=? ORDER BY id DESC",
            (project_id, title, source_label, source_type),
        ).fetchall()
        existing_id = next((row["id"] for row in candidates if canonical_json(json.loads(row["raw_json"])) == fingerprint), None)
        if existing_id is None:
            existing_id = connection.execute(
                """INSERT INTO specs
                (project_id,title,source_label,source_type,imported_at,raw_json,source_format,source_url,raw_document,content_sha256,content_size)
                VALUES(?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                (project_id, title, source_label, source_type, rt.now(), raw_json, source_format, source_url, raw_document,
                 content_sha256, len(raw_document)),
            ).fetchone()[0]
        else:
            connection.execute(
                """UPDATE specs SET imported_at=?,raw_json=?,source_format=?,source_url=?,raw_document=?,
                content_sha256=?,content_size=? WHERE id=? AND project_id=?""",
                (rt.now(), raw_json, source_format, source_url, raw_document, content_sha256, len(raw_document), existing_id, project_id),
            )
        count = persist_endpoints(connection, existing_id, document, project_id=project_id)
        deduplicate_endpoints(connection, project_id=project_id)
        diff_summary = record_spec_diff(
            connection,
            project_id=project_id,
            spec_id=existing_id,
            previous_spec_id=previous_spec_id if previous_spec_id != existing_id else None,
            title=title,
            source_label=source_label,
            old_doc=previous_doc if previous_spec_id != existing_id else None,
            new_doc=document,
        )
    response: dict[str, Any] = {"title": title, "endpointCount": count}
    if diff_summary:
        response["diffSummary"] = {
            "id": diff_summary["id"],
            "addedCount": diff_summary["addedCount"],
            "removedCount": diff_summary["removedCount"],
            "changedCount": diff_summary["changedCount"],
            "breakingCount": diff_summary["breakingCount"],
            "impactedCaseCount": diff_summary["impactedCaseCount"],
        }
    return response


@router.get("/api/specs/diffs")
def list_spec_diffs(limit: int = 30, auth: AuthContext = require_project("viewer", token_scope="read")):
    capped = max(1, min(100, limit))
    with rt.db() as connection:
        rows = connection.execute(
            "SELECT * FROM spec_diffs WHERE project_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
            (auth.project_id, capped),
        ).fetchall()
    return {"items": [spec_diff_wire(row) for row in rows]}


@router.get("/api/specs/diffs/{diff_id}")
def get_spec_diff(diff_id: str, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT * FROM spec_diffs WHERE id=? AND project_id=?",
            (diff_id, auth.project_id),
        ).fetchone()
    if not row:
        raise HTTPException(404, "变更记录不存在")
    return spec_diff_wire(row, include_detail=True)


@router.get("/api/specs/{spec_id}/document")
def get_spec_document(spec_id: int, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            """SELECT id,title,source_label,source_type,source_url,source_format,imported_at,
            content_sha256,content_size,raw_json FROM specs WHERE id=? AND project_id=?""",
            (spec_id, auth.project_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "接口文档不存在")
    return {
        "id": row["id"],
        "title": row["title"],
        "sourceLabel": row["source_label"],
        "sourceType": row["source_type"],
        "sourceUrl": row["source_url"],
        "sourceFormat": row["source_format"],
        "importedAt": row["imported_at"],
        "contentHash": row["content_sha256"],
        "contentSize": row["content_size"],
        "document": json.loads(row["raw_json"]),
    }


@router.get("/api/specs/{spec_id}/source")
def get_spec_source(spec_id: int, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT title,source_format,raw_document,raw_json,content_sha256 FROM specs WHERE id=? AND project_id=?",
            (spec_id, auth.project_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "接口文档不存在")
    raw_document = bytes(row["raw_document"]) if row["raw_document"] is not None else row["raw_json"].encode("utf-8")
    source_format = row["source_format"] or infer_document_format(raw_document)
    return Response(
        content=raw_document,
        media_type=source_media_type(source_format),
        headers={
            "Content-Disposition": f'attachment; filename="spec-{spec_id}.{source_format}"',
            "X-Content-SHA256": row["content_sha256"] or hashlib.sha256(raw_document).hexdigest(),
        },
    )


@router.post("/api/specs/import-file")
async def import_spec_file(file: UploadFile = File(...), auth: AuthContext = require_project("qa", token_scope="write")):
    try:
        raw = await file.read(MAX_SPEC_BYTES + 1)
        document = parse_document(raw, file.filename or "openapi.json")
        return store_spec(
            document,
            file.filename or "本地文件",
            "file",
            project_id=auth.project_id,
            raw_document=raw,
            source_format=infer_document_format(raw, file.filename or "", file.content_type or ""),
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    except Exception as error:
        raise HTTPException(400, f"无法导入接口文档：{error}") from error


@router.post("/api/specs/import-url")
def import_spec_url(body: UrlImport, auth: AuthContext = require_project("qa", token_scope="write")):
    try:
        url = document_url(body.url.strip())
        with rt.httpx.Client(timeout=12, headers={"Accept": "application/json, application/yaml, text/yaml, text/html, */*"}) as client:
            raw, page_url, content_type = read_online_document(client, url)
            source_url = page_url
            if is_html_document(raw, content_type):
                page = SwaggerPage()
                page.feed(raw.decode("utf-8", errors="replace"))
                page.close()
                if not page.spec_url:
                    raise ValueError("此页面没有可识别的 Swagger UI 定义地址，请直接输入 OpenAPI JSON/YAML 地址")
                spec_url = document_url(str(page_url.join(page.spec_url)))
                raw, source_url, content_type = read_online_document(client, spec_url, same_origin_as=page_url)
                if is_html_document(raw, content_type):
                    raise ValueError("Swagger UI 的定义地址返回了网页，请检查访问权限或直接输入 OpenAPI JSON/YAML 地址")
        document = parse_document(raw)
        return store_spec(
            document,
            f"在线文档 · {page_url.netloc.decode('ascii')}",
            "url",
            project_id=auth.project_id,
            raw_document=raw,
            source_url=str(source_url),
            source_format=infer_document_format(raw, content_type=content_type),
        )
    except (httpx.HTTPStatusError, httpx.RequestError, httpx.InvalidURL) as error:
        if isinstance(error, httpx.HTTPStatusError):
            detail = f"服务器返回 HTTP {error.response.status_code}，请检查文档地址与访问权限"
        elif isinstance(error, httpx.TimeoutException):
            detail = "请求超时，请检查接口文档是否可访问"
        else:
            detail = "无法访问接口文档，请检查地址与网络连接"
        raise HTTPException(400, f"在线文档读取失败：{detail}") from error
    except ValueError as error:
        raise HTTPException(400, f"在线文档读取失败：{error}") from error


@router.get("/api/endpoints")
def list_endpoints(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute(
            "SELECT * FROM endpoints WHERE project_id=? ORDER BY spec_id DESC, method, path",
            (auth.project_id,),
        ).fetchall()
        links_by_endpoint: dict[str, list[int]] = {}
        if rows:
            endpoint_ids = [row["id"] for row in rows]
            placeholders = ",".join("?" for _ in endpoint_ids)
            for link in connection.execute(
                f"SELECT endpoint_id, spec_id FROM spec_endpoints WHERE endpoint_id IN ({placeholders})",
                endpoint_ids,
            ).fetchall():
                links_by_endpoint.setdefault(link["endpoint_id"], []).append(link["spec_id"])
        spec_ids = sorted({
            sid
            for row in rows
            for sid in (links_by_endpoint.get(row["id"]) or [row["spec_id"]])
        })
        schemes_by_spec: dict[int, dict[str, Any]] = {}
        imported_by_spec: dict[int, str] = {}
        if spec_ids:
            placeholders = ",".join("?" for _ in spec_ids)
            for spec_row in connection.execute(
                f"SELECT id, imported_at, raw_json FROM specs WHERE id IN ({placeholders})", spec_ids
            ).fetchall():
                imported_by_spec[spec_row["id"]] = spec_row["imported_at"]
                try:
                    document = json.loads(spec_row["raw_json"])
                except (TypeError, ValueError):
                    document = {}
                schemes_by_spec[spec_row["id"]] = security_schemes_from_document(document)
    items = []
    for row in rows:
        row_spec_ids = sorted(set(links_by_endpoint.get(row["id"]) or [row["spec_id"]]))
        updated_at = max((imported_by_spec.get(sid, "") for sid in row_spec_ids), default="") or None
        schemes: dict[str, Any] = {}
        for spec_id in row_spec_ids:
            schemes.update(schemes_by_spec.get(spec_id, {}))
        items.append({**decode_endpoint(row, schemes), "updatedAt": updated_at, "specIds": row_spec_ids})
    items.sort(key=lambda item: (item["updatedAt"] or "", max(item["specIds"]) if item["specIds"] else 0), reverse=True)
    return {"items": items}


class EndpointTryRequest(BaseModel):
    endpointId: str
    environmentId: str | None = None
    pathValues: dict[str, Any] = Field(default_factory=dict)
    query: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, Any] = Field(default_factory=dict)
    cookies: dict[str, Any] = Field(default_factory=dict)
    requestBody: Any = None
    auth: dict[str, Any] = Field(default_factory=dict)
    secretVariables: dict[str, str] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)


def endpoint_requires_bearer(connection, endpoint):
    security = json.loads(endpoint["security_json"])
    if not security or endpoint["spec_id"] is None:
        return False
    spec = connection.execute("SELECT raw_json FROM specs WHERE id=?", (endpoint["spec_id"],)).fetchone()
    if not spec:
        return False
    schemes = (json.loads(spec["raw_json"]).get("components") or {}).get("securitySchemes") or {}
    return any(str((schemes.get(name) or {}).get("scheme", "")).lower() == "bearer"
               or (name not in schemes and "bearer" in name.lower()) for name in security)


def cache_interactive_token(environment_id, token):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        environment = connection.execute("SELECT variables_json FROM environments WHERE id=?", (environment_id,)).fetchone()
        if not environment:
            return
        definitions = [item for item in json.loads(environment["variables_json"]) if item["name"] != TOKEN_VARIABLE]
        definitions.append({"name": TOKEN_VARIABLE, "secret": True})
        connection.execute("UPDATE environments SET variables_json=?, updated_at=? WHERE id=?",
                           (json.dumps(definitions, ensure_ascii=False), rt.now(), environment_id))


@router.post("/api/endpoints/try")
def try_endpoint(body: EndpointTryRequest, auth: AuthContext = require_project("dev", token_scope="run")):
    endpoint_id = body.endpointId
    if len(json.dumps(body.model_dump(), ensure_ascii=False).encode()) > 1024 * 1024:
        raise HTTPException(400, "调试请求内容不能超过 1 MB")
    with rt.db() as connection:
        endpoint_row = connection.execute(
            "SELECT * FROM endpoints WHERE id=? AND project_id=?", (endpoint_id, auth.project_id)
        ).fetchone()
        if not endpoint_row:
            raise HTTPException(404, "接口不存在")
        if body.environmentId is not None:
            environment = connection.execute(
                "SELECT * FROM environments WHERE id=? AND project_id=?", (body.environmentId, auth.project_id)
            ).fetchone()
            if not environment:
                raise HTTPException(404, "所选运行环境不存在")
        else:
            environment = connection.execute(
                "SELECT * FROM environments WHERE project_id=? AND is_active=1", (auth.project_id,)
            ).fetchone()
            if not environment:
                raise HTTPException(400, "请先激活或指定一个环境")
        if not environment["base_url"]:
            raise HTTPException(400, "请先为目标环境配置 Base URL")
        endpoint = decode_endpoint(endpoint_row)
        requires_bearer = endpoint_requires_bearer(connection, endpoint_row)
        merged_auth, merged_secrets, merged_settings = resolve_runtime_secrets(
            connection,
            environment["id"],
            request_auth=body.auth,
            request_secret_variables=body.secretVariables,
            request_settings=body.settings,
        )

    try:
        timeout_seconds = min(60, max(1, int(merged_settings.get("timeoutSec", 10))))
    except (TypeError, ValueError):
        timeout_seconds = 10
    variables = {}
    secret_names = []
    for variable in json.loads(environment["variables_json"]):
        name = variable["name"]
        if variable["secret"]:
            value = merged_secrets.get(name, "")
            if value.strip():
                variables[name] = value
                secret_names.append(name)
        else:
            variables[name] = variable.get("value", "")

    path_values = dict(body.pathValues)
    query_values = dict(body.query)
    header_values = {key: value for key, value in body.headers.items() if not isinstance(value, str) or value.strip()}
    cookie_values_by_name = {
        name: value for name, value in body.cookies.items() if not isinstance(value, str) or value.strip()
    }
    for location, values in (
        ("path", path_values),
        ("query", query_values),
        ("header", header_values),
        ("cookie", cookie_values_by_name),
    ):
        for parameter in endpoint["params"]:
            name = parameter.get("name")
            current = values.get(name)
            if parameter.get("in") == location and name in variables and (
                current is None or isinstance(current, str) and not current.strip()
            ):
                values[name] = "${" + name + "}"
    cookie_values = [f"{name}={value}" for name, value in cookie_values_by_name.items()]
    if cookie_values:
        existing = next((value for key, value in header_values.items() if key.lower() == "cookie" and isinstance(value, str)), "")
        header_values = {key: value for key, value in header_values.items() if key.lower() != "cookie"}
        header_values["Cookie"] = "; ".join(filter(None, [existing, *cookie_values]))
    step = {
        "name": endpoint["summary"] or endpoint["path"], "method": endpoint["method"], "path": endpoint["path"],
        "pathValues": path_values, "query": query_values, "headers": header_values,
        "body": body.requestBody, "expectedStatus": positive_status(endpoint),
        "requestContract": request_contract(endpoint["params"], endpoint["body"]),
    }
    if not endpoint["security"] and is_login_route(endpoint["method"], endpoint["path"]):
        step["loginEndpoint"] = True

    auth = {**merged_auth, "mode": environment["auth_type"]}
    auth_notice = None
    token = None
    try:
        resolved_auth = resolve_auth(auth, variables)
        token = bearer_token(resolved_auth.get("token"))
    except VariableError:
        resolved_auth = auth
    if not token:
        token = next((
            candidate for name in ENVIRONMENT_BEARER_VARIABLES
            if (candidate := bearer_token(variables.get(name)))
        ), None)
    if requires_bearer and not token and not step.get("loginEndpoint"):
        credentials = login_variables(variables)
        if all(credentials):
            try:
                with rt.db() as connection:
                    login_path, login_schema = login_endpoint_for_run(connection, [{"authSpecId": endpoint_row["spec_id"]}])
                token = rt.login_for_token(environment["base_url"], login_path, login_schema, credentials, timeout_seconds)
                variables[TOKEN_VARIABLE] = token
                if TOKEN_VARIABLE not in secret_names:
                    secret_names.append(TOKEN_VARIABLE)
            except (HTTPException, LoginError) as error:
                auth_notice = f"自动登录未完成：{error.detail if isinstance(error, HTTPException) else error}。已发送未认证请求。"
        else:
            auth_notice = "当前环境没有可用的 access_token 或登录凭据，已发送未认证请求。"

    started_auth = token or resolved_auth.get("token")
    if requires_bearer and started_auth:
        request_auth, bearer = {}, started_auth
    else:
        request_auth, bearer = rt.flow_step_auth(step, auth, variables, started_auth)
    try:
        resolved_step = resolve_case(step, variables)
        with direct_test_session() as session:
            response, duration, path, request_secrets, _ = request_step(
                resolved_step, session, environment["base_url"], request_auth,
                [variables[name] for name in secret_names], flow_token=bearer,
            )
    except MissingFieldsError as error:
        raise HTTPException(422, {"code": "missing_required_fields", "message": str(error), "fields": error.fields}) from None
    except VariableError as error:
        raise HTTPException(422, str(error)) from None
    except requests.RequestException as error:
        raise HTTPException(502, f"{type(error).__name__}: 请求未能完成，请检查目标服务状态与网络连接") from None

    returned_token = response_access_token(response)
    token_update = None
    if returned_token and (requires_bearer or step.get("loginEndpoint")):
        cache_interactive_token(environment["id"], returned_token)
        token_update = {"environmentId": environment["id"], "accessToken": returned_token}
        request_secrets = [*request_secrets, returned_token]
    try:
        response_body = safe_preview(response.json(), request_secrets, truncate=False)
        response_text = json.dumps(response_body, ensure_ascii=False, allow_nan=False)
        response_kind = "json"
    except ValueError:
        response_body = response_text = redact_text(response.text, request_secrets)
        response_kind = "text"
    body_truncated = len(response_text.encode("utf-8")) > rt.MAX_INTERACTIVE_RESPONSE_BYTES
    if body_truncated:
        response_body = response_text[:20000]
        response_kind = "text"
    payload = {
        "status": response.status_code, "statusText": response.reason or "", "expectedStatus": step["expectedStatus"],
        "durationMs": duration, "url": redact_text(environment["base_url"].rstrip("/") + "/" + path.lstrip("/"), request_secrets),
        "contentType": response.headers.get("content-type", ""), "body": response_body, "bodyType": response_kind,
        "headers": safe_preview(dict(response.headers), request_secrets),
    }
    if body_truncated:
        payload["bodyTruncated"] = True
    if auth_notice:
        payload["authNotice"] = auth_notice
    if token_update:
        payload["environmentVariableUpdate"] = token_update
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})
