"""OpenAPI document diffing and impacted test case discovery."""
from __future__ import annotations

import json
import uuid
from typing import Any

from ..runtime import rt
from .openapi import resolve_schema

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


def _extract_body_signature(operation: dict[str, Any], document: dict[str, Any]) -> tuple[bool, dict[str, dict[str, Any]]]:
    req_body = operation.get("requestBody")
    if not isinstance(req_body, dict):
        # Swagger 2.0 body parameter fallback
        for param in operation.get("parameters") or []:
            if isinstance(param, dict) and param.get("in") == "body":
                schema = resolve_schema(param.get("schema") or {}, document)
                props = schema.get("properties") if isinstance(schema, dict) else {}
                req = set(schema.get("required") or []) if isinstance(schema, dict) else set()
                fields = {
                    k: {"required": k in req, "type": str((v or {}).get("type") or "any")}
                    for k, v in (props or {}).items()
                    if isinstance(v, dict)
                }
                return bool(param.get("required")), fields
        return False, {}

    content = req_body.get("content") or {}
    media = content.get("application/json") or next(iter(content.values()), {})
    schema = resolve_schema((media or {}).get("schema") or {}, document)
    props = schema.get("properties") if isinstance(schema, dict) else {}
    req = set(schema.get("required") or []) if isinstance(schema, dict) else set()
    fields = {
        k: {"required": k in req, "type": str((v or {}).get("type") or "any")}
        for k, v in (props or {}).items()
        if isinstance(v, dict)
    }
    return bool(req_body.get("required")), fields


def extract_endpoint_signatures(document: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """Extract normalized endpoint contract signatures from an OpenAPI / Swagger document."""
    signatures: dict[tuple[str, str], dict[str, Any]] = {}
    root_security = sorted({name for item in (document.get("security") or []) if isinstance(item, dict) for name in item.keys()})
    for path, path_item in (document.get("paths") or {}).items():
        if not isinstance(path_item, dict):
            continue
        shared_params = [p for p in (path_item.get("parameters") or []) if isinstance(p, dict)]
        for method, operation in path_item.items():
            if method.lower() not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            params: dict[str, dict[str, Any]] = {}
            for param in [*shared_params, *(operation.get("parameters") or [])]:
                if not isinstance(param, dict) or param.get("in") == "body":
                    continue
                name = str(param.get("name") or "").strip()
                location = str(param.get("in") or "").strip()
                if not name or not location:
                    continue
                schema = resolve_schema(param.get("schema") or {}, document)
                params[f"{location}:{name}"] = {
                    "name": name,
                    "in": location,
                    "required": bool(param.get("required") or location == "path"),
                    "type": str(schema.get("type") or param.get("type") or "string"),
                }
            body_required, body_fields = _extract_body_signature(operation, document)
            responses = sorted(str(code) for code in (operation.get("responses") or {}).keys())
            op_sec = operation.get("security")
            if op_sec is None:
                security = root_security
            else:
                security = sorted({name for item in op_sec if isinstance(item, dict) for name in item.keys()})
            signatures[(method.upper(), path)] = {
                "method": method.upper(),
                "path": path,
                "summary": str(operation.get("summary") or operation.get("operationId") or path),
                "params": params,
                "bodyRequired": body_required,
                "bodyFields": body_fields,
                "responses": responses,
                "security": security,
            }
    return signatures


def compute_spec_diff(old_doc: dict[str, Any], new_doc: dict[str, Any]) -> dict[str, Any]:
    """Compare two OpenAPI documents and classify added, removed, changed, and breaking endpoints."""
    old_map = extract_endpoint_signatures(old_doc)
    new_map = extract_endpoint_signatures(new_doc)

    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []

    for key in sorted(set(new_map) - set(old_map)):
        ep = new_map[key]
        added.append({"method": ep["method"], "path": ep["path"], "summary": ep["summary"]})

    for key in sorted(set(old_map) - set(new_map)):
        ep = old_map[key]
        removed.append({"method": ep["method"], "path": ep["path"], "summary": ep["summary"], "breaking": True})

    for key in sorted(set(old_map) & set(new_map)):
        old_ep, new_ep = old_map[key], new_map[key]
        notes: list[str] = []
        breaking = False

        # Parameters diff
        old_params, new_params = old_ep["params"], new_ep["params"]
        for pkey in sorted(set(new_params) - set(old_params)):
            p = new_params[pkey]
            if p["required"]:
                breaking = True
                notes.append(f"新增必填参数 {p['in']}:{p['name']} ({p['type']})")
            else:
                notes.append(f"新增可选参数 {p['in']}:{p['name']}")
        for pkey in sorted(set(old_params) - set(new_params)):
            p = old_params[pkey]
            breaking = True
            notes.append(f"移除参数 {p['in']}:{p['name']}")
        for pkey in sorted(set(old_params) & set(new_params)):
            op, np = old_params[pkey], new_params[pkey]
            if not op["required"] and np["required"]:
                breaking = True
                notes.append(f"参数 {np['in']}:{np['name']} 变为必填")
            if op["type"] != np["type"]:
                breaking = True
                notes.append(f"参数 {np['in']}:{np['name']} 类型变更：{op['type']} → {np['type']}")

        # Request body diff
        if not old_ep["bodyRequired"] and new_ep["bodyRequired"]:
            breaking = True
            notes.append("请求体变为必填")
        old_fields, new_fields = old_ep["bodyFields"], new_ep["bodyFields"]
        for fname in sorted(set(new_fields) - set(old_fields)):
            nf = new_fields[fname]
            if nf["required"]:
                breaking = True
                notes.append(f"请求体新增必填字段 {fname} ({nf['type']})")
            else:
                notes.append(f"请求体新增可选字段 {fname}")
        for fname in sorted(set(old_fields) - set(new_fields)):
            breaking = True
            notes.append(f"请求体移除字段 {fname}")
        for fname in sorted(set(old_fields) & set(new_fields)):
            of, nf = old_fields[fname], new_fields[fname]
            if not of["required"] and nf["required"]:
                breaking = True
                notes.append(f"请求体字段 {fname} 变为必填")
            if of["type"] != nf["type"]:
                breaking = True
                notes.append(f"请求体字段 {fname} 类型变更：{of['type']} → {nf['type']}")

        # Security diff
        if old_ep["security"] != new_ep["security"]:
            if set(new_ep["security"]) - set(old_ep["security"]):
                breaking = True
            notes.append(f"认证方案变更：{old_ep['security'] or ['无']} → {new_ep['security'] or ['无']}")

        # Responses diff
        if old_ep["responses"] != new_ep["responses"]:
            notes.append(f"响应状态码变更：{old_ep['responses']} → {new_ep['responses']}")

        if notes:
            changed.append({
                "method": new_ep["method"],
                "path": new_ep["path"],
                "summary": new_ep["summary"],
                "breaking": breaking,
                "changes": notes,
            })

    breaking_count = len(removed) + sum(1 for item in changed if item["breaking"])
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "counts": {
            "added": len(added),
            "removed": len(removed),
            "changed": len(changed),
            "breaking": breaking_count,
        },
    }


def find_impacted_cases(connection, project_id: str, diff: dict[str, Any]) -> list[dict[str, Any]]:
    """Find all single cases and business flows impacted by removed or changed endpoints."""
    route_changes: dict[tuple[str, str], dict[str, Any]] = {}
    for item in diff.get("removed") or []:
        route_changes[(item["method"], item["path"])] = {
            "changeKind": "removed",
            "breaking": True,
            "reasons": ["接口已从 OpenAPI 文档中移除"],
        }
    for item in diff.get("changed") or []:
        route_changes[(item["method"], item["path"])] = {
            "changeKind": "changed",
            "breaking": bool(item.get("breaking")),
            "reasons": item.get("changes") or [],
        }
    if not route_changes:
        return []

    rows = connection.execute(
        "SELECT id, name, method, path, category, enabled, steps_json FROM cases WHERE project_id=?",
        (project_id,),
    ).fetchall()
    impacted: list[dict[str, Any]] = []
    for row in rows:
        if row["method"] == "FLOW":
            try:
                steps = json.loads(row["steps_json"] or "[]")
            except (TypeError, ValueError):
                steps = []
            matched_reasons: list[str] = []
            is_breaking = False
            kind = "changed"
            for step in steps:
                if not isinstance(step, dict):
                    continue
                key = (str(step.get("method") or "").upper(), str(step.get("path") or "").partition("?")[0])
                hit = route_changes.get(key)
                if hit:
                    if hit["changeKind"] == "removed":
                        kind = "removed"
                    is_breaking = is_breaking or hit["breaking"]
                    step_label = step.get("name") or f"{key[0]} {key[1]}"
                    matched_reasons.extend(f"[{step_label}] {r}" for r in hit["reasons"])
            if matched_reasons:
                impacted.append({
                    "caseId": row["id"],
                    "name": row["name"],
                    "method": "FLOW",
                    "path": row["path"],
                    "enabled": bool(row["enabled"]),
                    "changeKind": kind,
                    "breaking": is_breaking,
                    "reasons": matched_reasons[:8],
                })
        else:
            key = (str(row["method"]).upper(), str(row["path"]).partition("?")[0])
            hit = route_changes.get(key)
            if hit:
                impacted.append({
                    "caseId": row["id"],
                    "name": row["name"],
                    "method": row["method"],
                    "path": row["path"],
                    "enabled": bool(row["enabled"]),
                    "changeKind": hit["changeKind"],
                    "breaking": hit["breaking"],
                    "reasons": hit["reasons"][:8],
                })
    return impacted


def record_spec_diff(
    connection,
    *,
    project_id: str,
    spec_id: int,
    previous_spec_id: int | None,
    title: str,
    source_label: str,
    old_doc: dict[str, Any] | None,
    new_doc: dict[str, Any],
) -> dict[str, Any] | None:
    """Compute and persist a spec_diffs snapshot whenever an existing spec evolves."""
    if not old_doc:
        return None
    diff = compute_spec_diff(old_doc, new_doc)
    counts = diff["counts"]
    if counts["added"] == 0 and counts["removed"] == 0 and counts["changed"] == 0:
        return None
    impacted = find_impacted_cases(connection, project_id, diff)
    diff_id = uuid.uuid4().hex[:12]
    created_at = rt.now()
    connection.execute(
        """INSERT INTO spec_diffs
           (id, project_id, spec_id, previous_spec_id, title, source_label,
            added_count, removed_count, changed_count, breaking_count, impacted_case_count,
            diff_json, impacted_cases_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            diff_id,
            project_id,
            spec_id,
            previous_spec_id,
            title,
            source_label,
            counts["added"],
            counts["removed"],
            counts["changed"],
            counts["breaking"],
            len(impacted),
            json.dumps(diff, ensure_ascii=False),
            json.dumps(impacted, ensure_ascii=False),
            created_at,
        ),
    )
    return {
        "id": diff_id,
        "specId": spec_id,
        "previousSpecId": previous_spec_id,
        "title": title,
        "sourceLabel": source_label,
        "addedCount": counts["added"],
        "removedCount": counts["removed"],
        "changedCount": counts["changed"],
        "breakingCount": counts["breaking"],
        "impactedCaseCount": len(impacted),
        "diff": diff,
        "impactedCases": impacted,
        "createdAt": created_at,
    }


def spec_diff_wire(row, *, include_detail: bool = False) -> dict[str, Any]:
    base = {
        "id": row["id"],
        "specId": row["spec_id"],
        "previousSpecId": row["previous_spec_id"],
        "title": row["title"],
        "sourceLabel": row["source_label"],
        "addedCount": row["added_count"],
        "removedCount": row["removed_count"],
        "changedCount": row["changed_count"],
        "breakingCount": row["breaking_count"],
        "impactedCaseCount": row["impacted_case_count"],
        "createdAt": row["created_at"],
    }
    if include_detail:
        base["diff"] = json.loads(row["diff_json"] or "{}")
        base["impactedCases"] = json.loads(row["impacted_cases_json"] or "[]")
    return base
