"""OpenAPI dependency graph analyzer, recommended flow synthesizer, and step auto-wiring."""
from __future__ import annotations

import copy
import re
from typing import Any

from ..environment_login import is_login_route
from ..pytest_harness.variables import request_variable_names
from .openapi import positive_status, resolved_params, sample_value

_IGNORED_DATA_KEYS = {
    "code", "err_code", "error_code", "message", "msg", "trace_id", "request_id",
    "timestamp", "time", "created_at", "updated_at", "deleted_at",
    "page", "page_num", "page_no", "page_size", "size", "limit", "offset", "total", "count",
    "status", "state", "type", "kind", "sort", "order_by", "keyword", "q", "search",
    "success", "ok", "valid", "enabled", "active", "deleted", "remark", "note", "reason",
    "name", "title", "description", "desc", "avatar", "nickname", "role", "version",
}
_GENERIC_ID_KEYS = {"id", "no", "sn", "key", "uuid"}
_NON_RESOURCE_SEGMENTS = {
    "api", "v1", "v2", "v3", "rest", "public", "private", "internal", "admin",
    "user", "users", "me", "my", "current", "dev", "app", "web", "client", "open",
    "list", "detail", "info", "create", "add", "update", "edit", "delete", "remove",
    "cancel", "confirm", "submit", "callback", "notify", "query", "search", "batch",
    "default", "status", "items",
}


def _to_snake(name: str) -> str:
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", str(name or "").strip())
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    return re.sub(r"[^a-z0-9]+", "_", s2.lower()).strip("_")


def _to_camel(snake: str) -> str:
    parts = [p for p in snake.split("_") if p]
    if not parts:
        return "value"
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])


def _singularize(word: str) -> str:
    w = (word or "").lower().strip("_")
    if len(w) <= 2:
        return w
    if w.endswith("ies") and len(w) > 3:
        return w[:-3] + "y"
    if w.endswith(("ses", "xes", "zes", "ches", "shes")) and len(w) > 4:
        return w[:-2]
    if w.endswith("s") and not w.endswith(("ss", "us", "is", "status", "address")):
        return w[:-1]
    return w


def _resource_from_path(path: str) -> str:
    segments = [seg for seg in (path or "").split("/") if seg and not (seg.startswith("{") and seg.endswith("}"))]
    if not segments:
        return ""
    if len(segments) >= 2 and segments[-1].lower() == "items":
        parent = _singularize(_to_snake(segments[-2]))
        if parent and parent not in _NON_RESOURCE_SEGMENTS:
            return f"{parent}_item"
    for seg in reversed(segments):
        cleaned = _to_snake(seg)
        if cleaned and cleaned not in _NON_RESOURCE_SEGMENTS:
            return _singularize(cleaned)
    return _singularize(_to_snake(segments[-1]))


def _canonical_semantic_key(field_name: str, resource: str, *, array_parent: str = "") -> str:
    snake = _to_snake(field_name)
    if not snake:
        return ""
    # Handle plural array inputs like cartItemIds -> cart_item_id
    if snake.endswith("_ids"):
        snake = snake[:-1]
    elif snake.endswith("_nos"):
        snake = snake[:-1]
    if snake in _IGNORED_DATA_KEYS:
        return ""
    if snake in _GENERIC_ID_KEYS:
        owner = _singularize(_to_snake(array_parent)) if array_parent else resource
        if owner in {"item", "list", "record", "row", "data", "result", "content"} and resource:
            owner = resource
        return f"{owner}_{snake}" if owner else snake
    # Normalize token names
    if snake in {"access_token", "token", "jwt"}:
        return "access_token"
    if snake in {"refresh_token"}:
        return "refresh_token"
    # Only treat identifier-like or explicit key/no/id fields as cross-endpoint data links
    parts = snake.split("_")
    if parts[-1] in {"id", "no", "sn", "uuid", "token", "key"} or snake.endswith(("id", "no", "token")):
        # Singularize middle resource part if plural (e.g. products_id -> product_id)
        if len(parts) >= 2:
            parts[-2] = _singularize(parts[-2])
            return "_".join(parts)
        return snake
    return ""


def _unwrap_schema(schema: Any) -> dict[str, Any]:
    if not isinstance(schema, dict):
        return {}
    if schema.get("properties") or schema.get("type") in {"object", "array", "string", "integer", "number", "boolean"}:
        if not (schema.get("anyOf") or schema.get("oneOf") or schema.get("allOf")):
            return schema
    for key in ("anyOf", "oneOf"):
        branches = [b for b in (schema.get(key) or []) if isinstance(b, dict) and b.get("type") != "null"]
        if branches:
            merged = {k: v for k, v in schema.items() if k not in {key}}
            merged.update(_unwrap_schema(branches[0]))
            return merged
    if schema.get("allOf"):
        merged: dict[str, Any] = {}
        props: dict[str, Any] = {}
        for part in schema["allOf"]:
            unwrapped = _unwrap_schema(part)
            merged.update(unwrapped)
            if isinstance(unwrapped.get("properties"), dict):
                props.update(unwrapped["properties"])
        if props:
            merged["properties"] = {**props, **(schema.get("properties") or {})}
        return merged
    return schema


def _primary_success_schema(endpoint: dict[str, Any]) -> dict[str, Any]:
    responses = endpoint.get("responses") or {}
    if not isinstance(responses, dict):
        return {}
    status = str(positive_status(endpoint))
    resp = responses.get(status)
    if not isinstance(resp, dict):
        for code, definition in responses.items():
            if re.fullmatch(r"2\d\d", str(code)) and isinstance(definition, dict):
                resp = definition
                break
    if not isinstance(resp, dict):
        return {}
    if isinstance(resp.get("x-success-schema"), dict):
        return resp["x-success-schema"]
    content = resp.get("content")
    if isinstance(content, dict):
        for media_type in ("application/json", "application/*+json"):
            media = content.get(media_type)
            if isinstance(media, dict) and isinstance(media.get("schema"), dict):
                return media["schema"]
        for media in content.values():
            if isinstance(media, dict) and isinstance(media.get("schema"), dict):
                return media["schema"]
    return {}


def extract_response_fields(endpoint: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract candidate JSON Pointers from an endpoint's 2xx response schema."""
    schema = _primary_success_schema(endpoint)
    if not schema:
        return []
    resource = _resource_from_path(endpoint.get("path", ""))
    fields: list[dict[str, Any]] = []
    seen_pointers: set[str] = set()

    def walk(node: Any, tokens: list[str], depth: int, array_parent: str = "") -> None:
        if depth > 5:
            return
        cur = _unwrap_schema(node)
        if not cur:
            return
        kind = cur.get("type")
        props = cur.get("properties")
        if isinstance(props, dict) and props:
            for key, child in props.items():
                child_u = _unwrap_schema(child)
                child_tokens = [*tokens, str(key)]
                child_kind = child_u.get("type")
                has_nested_props = isinstance(child_u.get("properties"), dict) and bool(child_u.get("properties"))
                if has_nested_props:
                    next_parent = str(key) if str(key) not in {"data", "result", "payload"} else array_parent
                    walk(child_u, child_tokens, depth + 1, next_parent)
                elif child_kind == "array" and isinstance(child_u.get("items"), dict):
                    next_parent = str(key) if str(key) not in {"data", "list", "items", "records", "rows"} else array_parent
                    walk(child_u["items"], [*child_tokens, "0"], depth + 1, next_parent)
                else:
                    pointer = "/" + "/".join(t.replace("~", "~0").replace("/", "~1") for t in child_tokens)
                    if pointer in seen_pointers:
                        continue
                    seen_pointers.add(pointer)
                    sem_key = _canonical_semantic_key(str(key), resource, array_parent=array_parent)
                    json_path = "$" + "".join(f"[{t}]" if t.isdigit() else f".{t}" for t in child_tokens)
                    var_name = _to_camel(sem_key) if sem_key else _to_camel(_to_snake(str(key)))
                    fields.append({
                        "pointer": pointer,
                        "jsonPath": json_path,
                        "field": str(key),
                        "semanticKey": sem_key,
                        "varName": var_name,
                        "type": str(child_kind or "any"),
                        "description": str(child_u.get("description") or "").strip(),
                        "inArray": "0" in child_tokens,
                        "depth": len(child_tokens),
                    })
        elif kind == "array" and isinstance(cur.get("items"), dict):
            walk(cur["items"], [*tokens, "0"], depth + 1, array_parent)

    walk(schema, [], 0)
    return fields


def extract_input_fields(endpoint: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract identifier-like input fields consumed by an endpoint (path, query, body)."""
    resource = _resource_from_path(endpoint.get("path", ""))
    inputs: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    # 1. Path & query params
    for param in endpoint.get("params") or []:
        if not isinstance(param, dict):
            continue
        loc = param.get("in")
        name = str(param.get("name") or "").strip()
        if loc not in {"path", "query"} or not name:
            continue
        sem_key = _canonical_semantic_key(name, resource)
        if not sem_key:
            continue
        if (loc, name) in seen:
            continue
        seen.add((loc, name))
        schema = _unwrap_schema(param.get("schema") or {})
        inputs.append({
            "location": loc,
            "name": name,
            "semanticKey": sem_key,
            "isArray": schema.get("type") == "array",
            "required": bool(param.get("required") or loc == "path"),
            "type": str(schema.get("type") or "string"),
            "description": str(param.get("description") or schema.get("description") or "").strip(),
        })

    # Ensure path template placeholders are always included even if omitted from params list
    for placeholder in re.findall(r"\{([^}]+)\}", endpoint.get("path", "")):
        if ("path", placeholder) in seen:
            continue
        sem_key = _canonical_semantic_key(placeholder, resource)
        if not sem_key:
            continue
        seen.add(("path", placeholder))
        inputs.append({
            "location": "path",
            "name": placeholder,
            "semanticKey": sem_key,
            "isArray": False,
            "required": True,
            "type": "string",
            "description": "",
        })

    # 2. Request body fields
    body_schema = _unwrap_schema((endpoint.get("body") or {}).get("schema") or {})
    required_set = set(body_schema.get("required") or [])
    props = body_schema.get("properties") if isinstance(body_schema.get("properties"), dict) else {}
    for name, prop_schema in props.items():
        if ("body", name) in seen:
            continue
        sem_key = _canonical_semantic_key(name, resource)
        if not sem_key:
            continue
        seen.add(("body", name))
        prop_u = _unwrap_schema(prop_schema)
        inputs.append({
            "location": "body",
            "name": name,
            "semanticKey": sem_key,
            "isArray": prop_u.get("type") == "array",
            "required": name in required_set,
            "type": str(prop_u.get("type") or "string"),
            "description": str(prop_u.get("description") or "").strip(),
        })
    return inputs


def _pointer_exists_in_schema(endpoint: dict[str, Any], pointer: str) -> tuple[bool, str | None]:
    fields = extract_response_fields(endpoint)
    if not fields:
        return True, None
    pointers = {f["pointer"] for f in fields}
    if pointer in pointers:
        return True, None
    # Suggest /data/<leaf> if user wrote /<leaf>
    normalized = pointer.strip()
    if normalized.startswith("/") and not normalized.startswith("/data/"):
        candidate = "/data" + normalized
        if candidate in pointers:
            return False, candidate
    leaf = normalized.rsplit("/", 1)[-1]
    for f in fields:
        if f["field"] == leaf or _to_snake(f["field"]) == _to_snake(leaf):
            return False, f["pointer"]
    return False, None


def _dedupe_preferred_endpoints(endpoints: list[dict[str, Any]], spec_types: dict[int, str] | None = None) -> list[dict[str, Any]]:
    spec_types = spec_types or {}
    real_routes = {
        (ep["method"], ep["path"])
        for ep in endpoints
        if spec_types.get(ep.get("specId"), "") != "sample"
    }
    preferred = [
        ep for ep in endpoints
        if spec_types.get(ep.get("specId"), "") != "sample" or (ep["method"], ep["path"]) not in real_routes
    ]
    return preferred or endpoints


def _producer_score(
    producer: dict[str, Any],
    field: dict[str, Any],
    consumer: dict[str, Any],
    inp: dict[str, Any],
    producer_input_keys: set[str] | None = None,
) -> int:
    score = 0
    if producer.get("specId") == consumer.get("specId"):
        score += 40
    p_path = producer.get("path", "")
    c_path = consumer.get("path", "")
    # Penalize endpoints that echo an input key they themselves require (e.g. POST /reviews echoing skuId)
    if producer_input_keys and inp["semanticKey"] in producer_input_keys:
        score -= 65
    # Non-admin consumer should prefer non-admin producer (e.g. GET /api/products over POST /api/admin/products)
    p_admin = "/admin/" in p_path.lower()
    c_admin = "/admin/" in c_path.lower()
    if p_admin and not c_admin:
        score -= 45
    elif p_admin == c_admin:
        score += 15
    p_res = _resource_from_path(p_path)
    c_res = _resource_from_path(c_path)
    sem_prefix = inp["semanticKey"].rsplit("_", 1)[0] if "_" in inp["semanticKey"] else inp["semanticKey"]
    if p_res and (p_res == sem_prefix or p_res.startswith(sem_prefix) or sem_prefix.startswith(p_res)):
        score += 55
    if p_res and c_res and p_res == c_res:
        score += 20
    method = producer.get("method", "").upper()
    if method == "POST":
        score += 28
    elif method == "GET":
        score += 24
    elif method in {"PUT", "PATCH"}:
        score += 5
    else:
        score -= 40
    if not field.get("inArray"):
        score += 10
    # Prefer collection endpoints (no path params) as root producers so dependency chains terminate cleanly
    if "{" not in p_path:
        score += 12
    # Avoid delete/cancel/logout/preview endpoints as primary data producers
    lower_path = p_path.lower()
    if any(k in lower_path for k in ("cancel", "delete", "remove", "logout", "refund", "preview", "callback")):
        score -= 60
    # Boost when the field's parent array/object name matches the semantic key (e.g. /data/skus/0/skuId)
    if sem_prefix and sem_prefix in field.get("pointer", "").lower():
        score += 18
    return score


def analyze_project_dependencies(
    endpoints: list[dict[str, Any]],
    flows: list[dict[str, Any]] | None = None,
    spec_types: dict[int, str] | None = None,
) -> dict[str, Any]:
    """Build a project-wide OpenAPI dependency graph, recommended chains, and flow risk diagnostics."""
    active_endpoints = _dedupe_preferred_endpoints(endpoints, spec_types)
    ep_by_id = {ep["id"]: ep for ep in active_endpoints}
    all_ep_by_id = {ep["id"]: ep for ep in endpoints}

    response_fields_by_id: dict[str, list[dict[str, Any]]] = {}
    input_fields_by_id: dict[str, list[dict[str, Any]]] = {}
    producers_by_key: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}

    login_endpoint = next(
        (ep for ep in active_endpoints if not ep.get("security") and is_login_route(ep["method"], ep["path"])),
        None,
    )

    for ep in active_endpoints:
        rfields = extract_response_fields(ep)
        ifields = extract_input_fields(ep)
        response_fields_by_id[ep["id"]] = rfields
        input_fields_by_id[ep["id"]] = ifields
        for rf in rfields:
            if rf["semanticKey"]:
                producers_by_key.setdefault(rf["semanticKey"], []).append((ep, rf))

    edges: list[dict[str, Any]] = []
    edge_keys: set[tuple[str, str, str, str]] = set()

    def add_edge(src: str, dst: str, kind: str, label: str, **extra: Any) -> None:
        if src == dst:
            return
        key = (src, dst, kind, label)
        if key in edge_keys:
            return
        edge_keys.add(key)
        edges.append({"from": src, "to": dst, "kind": kind, "label": label, **extra})

    # 1. Auth edges
    if login_endpoint:
        for ep in active_endpoints:
            if ep["id"] != login_endpoint["id"] and ep.get("security"):
                add_edge(login_endpoint["id"], ep["id"], "auth", "Bearer Token", field="accessToken")

    # 2. Data edges (producer -> consumer)
    input_keys_by_id = {eid: {i["semanticKey"] for i in ifields} for eid, ifields in input_fields_by_id.items()}
    for consumer in active_endpoints:
        for inp in input_fields_by_id[consumer["id"]]:
            candidates = [
                (prod, rf) for prod, rf in producers_by_key.get(inp["semanticKey"], [])
                if prod["id"] != consumer["id"]
            ]
            if not candidates:
                continue
            best_prod, best_rf = max(
                candidates,
                key=lambda pair: _producer_score(pair[0], pair[1], consumer, inp, input_keys_by_id.get(pair[0]["id"])),
            )
            if _producer_score(best_prod, best_rf, consumer, inp, input_keys_by_id.get(best_prod["id"])) < 15:
                continue
            add_edge(
                best_prod["id"],
                consumer["id"],
                "data",
                best_rf["varName"],
                field=best_rf["field"],
                semanticKey=inp["semanticKey"],
                pointer=best_rf["pointer"],
                targetLocation=inp["location"],
                targetParam=inp["name"],
                isArray=inp["isArray"],
                required=inp["required"],
            )

    # 3. Resource CRUD lifecycle edges (within same resource stem & spec)
    by_resource: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for ep in active_endpoints:
        res = _resource_from_path(ep.get("path", ""))
        if res and not is_login_route(ep["method"], ep["path"]):
            by_resource.setdefault((ep.get("specId", 0), res), []).append(ep)

    method_rank = {"POST": 0, "GET": 1, "PUT": 2, "PATCH": 2, "DELETE": 3}
    for (_, res), group in by_resource.items():
        if len(group) < 2:
            continue
        post_create = next((e for e in group if e["method"] == "POST" and "{" not in e["path"]), None)
        get_list = next((e for e in group if e["method"] == "GET" and "{" not in e["path"]), None)
        get_detail = next((e for e in group if e["method"] == "GET" and "{" in e["path"]), None)
        mutators = [e for e in group if e["method"] in {"PUT", "PATCH"} and "{" in e["path"]]
        deleter = next((e for e in group if e["method"] == "DELETE" and "{" in e["path"]), None)
        chain = [x for x in [post_create, get_list, get_detail, *(mutators[:1]), deleter] if x]
        for a, b in zip(chain, chain[1:]):
            if not any(ed["from"] == a["id"] and ed["to"] == b["id"] and ed["kind"] == "data" for ed in edges):
                add_edge(a["id"], b["id"], "lifecycle", f"{res} 生命周期")

    # Compute incoming/outgoing degree and topological layer for each node
    data_in: dict[str, list[dict[str, Any]]] = {}
    data_out: dict[str, list[dict[str, Any]]] = {}
    all_in: dict[str, list[dict[str, Any]]] = {}
    all_out: dict[str, list[dict[str, Any]]] = {}
    for ed in edges:
        all_in.setdefault(ed["to"], []).append(ed)
        all_out.setdefault(ed["from"], []).append(ed)
        if ed["kind"] == "data":
            data_in.setdefault(ed["to"], []).append(ed)
            data_out.setdefault(ed["from"], []).append(ed)

    def node_layer(ep: dict[str, Any]) -> int:
        if login_endpoint and ep["id"] == login_endpoint["id"]:
            return 0
        m = ep["method"].upper()
        has_data_in = bool(data_in.get(ep["id"]))
        has_data_out = bool(data_out.get(ep["id"]))
        if not has_data_in:
            return 1
        if has_data_out and m in {"GET", "POST"}:
            return 2
        if m in {"PUT", "PATCH", "DELETE"}:
            return 4
        return 3

    nodes: list[dict[str, Any]] = []
    modules_set: list[str] = []
    for ep in active_endpoints:
        mod = (ep.get("tags") or ["未分组"])[0]
        if mod not in modules_set:
            modules_set.append(mod)
        nodes.append({
            "id": ep["id"],
            "method": ep["method"],
            "path": ep["path"],
            "summary": ep.get("summary") or ep["path"],
            "module": mod,
            "tags": ep.get("tags") or [],
            "requiresAuth": bool(ep.get("security")),
            "isLogin": bool(login_endpoint and ep["id"] == login_endpoint["id"]),
            "layer": node_layer(ep),
            "inCount": len(all_in.get(ep["id"], [])),
            "outCount": len(all_out.get(ep["id"], [])),
            "dataInCount": len(data_in.get(ep["id"], [])),
            "dataOutCount": len(data_out.get(ep["id"], [])),
            "outputs": [
                {"varName": f["varName"], "pointer": f["pointer"], "field": f["field"], "semanticKey": f["semanticKey"]}
                for f in response_fields_by_id[ep["id"]]
                if f["semanticKey"]
            ][:8],
            "inputs": [
                {"name": i["name"], "location": i["location"], "semanticKey": i["semanticKey"], "required": i["required"]}
                for i in input_fields_by_id[ep["id"]]
            ][:8],
        })

    # 4. Synthesize recommended business flows
    recommended_flows = _build_recommended_flows(
        active_endpoints, ep_by_id, data_in, by_resource, login_endpoint
    )

    # 5. Analyze existing saved flows for true cross-step edges & blocking risks
    flow_analysis: dict[str, Any] = {}
    for flow in flows or []:
        flow_analysis[flow["id"]] = _analyze_existing_flow(flow, all_ep_by_id, login_endpoint)

    return {
        "nodes": nodes,
        "edges": edges,
        "modules": modules_set,
        "loginEndpointId": login_endpoint["id"] if login_endpoint else None,
        "stats": {
            "nodeCount": len(nodes),
            "edgeCount": len(edges),
            "dataEdgeCount": sum(1 for e in edges if e["kind"] == "data"),
            "authEdgeCount": sum(1 for e in edges if e["kind"] == "auth"),
            "lifecycleEdgeCount": sum(1 for e in edges if e["kind"] == "lifecycle"),
        },
        "recommendedFlows": recommended_flows,
        "flowAnalysis": flow_analysis,
    }


def _backtrack_prerequisites(
    target_id: str,
    ep_by_id: dict[str, dict[str, Any]],
    data_in: dict[str, list[dict[str, Any]]],
    login_endpoint: dict[str, Any] | None,
    max_steps: int = 10,
) -> list[str]:
    ordered: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def dfs(ep_id: str, depth: int) -> None:
        if ep_id in visited or ep_id in visiting or depth > 6 or len(ordered) >= max_steps:
            return
        ep = ep_by_id.get(ep_id)
        if not ep:
            return
        visiting.add(ep_id)
        for edge in data_in.get(ep_id, []):
            if edge.get("required", True):
                dfs(edge["from"], depth + 1)
        visiting.remove(ep_id)
        if ep_id not in visited and len(ordered) < max_steps:
            visited.add(ep_id)
            ordered.append(ep_id)

    dfs(target_id, 0)
    needs_auth = any(ep_by_id.get(eid, {}).get("security") for eid in ordered)
    if needs_auth and login_endpoint and login_endpoint["id"] not in ordered:
        ordered.insert(0, login_endpoint["id"])
    return ordered[:max_steps]


def _build_recommended_flows(
    endpoints: list[dict[str, Any]],
    ep_by_id: dict[str, dict[str, Any]],
    data_in: dict[str, list[dict[str, Any]]],
    by_resource: dict[tuple[int, str], list[dict[str, Any]]],
    login_endpoint: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    recs: list[dict[str, Any]] = []
    seen_chains: set[tuple[str, ...]] = set()

    def push(name: str, description: str, kind: str, ep_ids: list[str]) -> None:
        cleaned = list(dict.fromkeys(eid for eid in ep_ids if eid in ep_by_id))
        if len(cleaned) < 2:
            return
        sig = tuple(cleaned)
        if sig in seen_chains:
            return
        seen_chains.add(sig)
        recs.append({
            "id": f"rec-{len(recs) + 1}",
            "name": name,
            "description": description,
            "kind": kind,
            "endpointIds": cleaned,
            "stepsPreview": [
                {"method": ep_by_id[eid]["method"], "path": ep_by_id[eid]["path"], "summary": ep_by_id[eid].get("summary") or ep_by_id[eid]["path"]}
                for eid in cleaned
            ],
        })

    # A. Deep end-to-end chains discovered by backtracking required data dependencies (prefer user-facing flows first)
    scored_targets = []
    for ep in endpoints:
        if ep["method"] in {"DELETE"}:
            continue
        chain = _backtrack_prerequisites(ep["id"], ep_by_id, data_in, login_endpoint, max_steps=8)
        data_depth = len([eid for eid in chain if not (login_endpoint and eid == login_endpoint["id"])])
        if data_depth >= 2:
            is_admin = "/admin/" in ep["path"].lower()
            scored_targets.append((1 if is_admin else 0, -len(chain), ep["path"], ep, chain))
    scored_targets.sort(key=lambda item: (item[0], item[1], item[2]))
    for _, _, _, ep, chain in scored_targets:
        if len(recs) >= 4:
            break
        # Skip sub-chains already contained in an existing longer chain
        if any(set(chain) <= set(r["endpointIds"]) for r in recs):
            continue
        mod = (ep.get("tags") or ["核心"])[0]
        push(
            f"{mod}全链路 · {ep.get('summary') or ep['path']}",
            f"自动反推 {len(chain)} 个关联步骤，覆盖前置依赖与变量串联",
            "e2e",
            chain,
        )

    # B. Resource CRUD lifecycle chains
    for (_, res), group in sorted(by_resource.items(), key=lambda kv: -len(kv[1])):
        if len(recs) >= 8:
            break
        post_create = next((e for e in group if e["method"] == "POST" and "{" not in e["path"]), None)
        get_list = next((e for e in group if e["method"] == "GET" and "{" not in e["path"]), None)
        get_detail = next((e for e in group if e["method"] == "GET" and "{" in e["path"]), None)
        updater = next((e for e in group if e["method"] in {"PUT", "PATCH"} and "{" in e["path"]), None)
        deleter = next((e for e in group if e["method"] == "DELETE" and "{" in e["path"]), None)
        crud = [e["id"] for e in [post_create, get_list, get_detail, updater, deleter] if e]
        if len(crud) < 3 or not post_create:
            continue
        if any(ep_by_id[eid].get("security") for eid in crud) and login_endpoint and login_endpoint["id"] not in crud:
            crud.insert(0, login_endpoint["id"])
        mod = (post_create.get("tags") or [res])[0]
        push(
            f"{mod}增删改查闭环",
            f"自动识别 {res} 资源的创建、查询、更新与清理闭环（{len(crud)} 步）",
            "crud",
            crud,
        )

    return recs


def _analyze_existing_flow(
    flow: dict[str, Any],
    ep_by_id: dict[str, dict[str, Any]],
    login_endpoint: dict[str, Any] | None,
) -> dict[str, Any]:
    steps = flow.get("steps") or []
    endpoint_ids = flow.get("endpointIds") or []
    data_edges: list[dict[str, Any]] = []
    risks: list[dict[str, Any]] = []

    captured_at: dict[str, tuple[int, str]] = {}
    has_login_before = False
    for idx, step in enumerate(steps):
        ep_id = step.get("endpointId") or (endpoint_ids[idx] if idx < len(endpoint_ids) else "")
        ep = ep_by_id.get(ep_id) or next(
            (e for e in ep_by_id.values() if e["method"] == step.get("method") and e["path"] == step.get("path")),
            None,
        )
        if not ep:
            risks.append({
                "severity": "error",
                "stepIndex": idx,
                "kind": "missing_endpoint",
                "message": f"第 {idx + 1} 步「{step.get('name') or step.get('path')}」未匹配到当前接口文档定义",
            })
        else:
            if not ep.get("security") and is_login_route(ep["method"], ep["path"]):
                has_login_before = True
            elif ep.get("security") and step.get("authOverride") != "none" and not has_login_before and login_endpoint:
                risks.append({
                    "severity": "info",
                    "stepIndex": idx,
                    "kind": "missing_auth_prerequisite",
                    "message": f"第 {idx + 1} 步「{step.get('name')}」需要 Bearer 认证，当前流程无前置登录步骤（将依赖环境自动登录或 Token）",
                })

        # Check variable references in this step against upstream captures
        referenced = request_variable_names(step)
        implicit = {"flow.candidateId", "flow.orderRequestKey"} if step.get("shopAction") else set()
        for ref in sorted(referenced):
            if not ref.startswith("flow.") or ref in implicit:
                continue
            var_name = ref[5:]
            if var_name in captured_at:
                src_idx, src_ptr = captured_at[var_name]
                data_edges.append({
                    "fromStep": src_idx,
                    "toStep": idx,
                    "variable": var_name,
                    "pointer": src_ptr,
                })
            elif not step.get("shopAction"):
                risks.append({
                    "severity": "error",
                    "stepIndex": idx,
                    "kind": "missing_variable",
                    "message": f"第 {idx + 1} 步引用了 `${{{ref}}}`，但上游步骤尚未提取变量 `{var_name}`",
                })

        # Check captures on this step against endpoint 2xx response schema
        for cap in step.get("captures") or []:
            cname = str(cap.get("name") or "").strip()
            cptr = str(cap.get("pointer") or "").strip()
            if cname:
                captured_at[cname] = (idx, cptr)
            if ep and cptr:
                ok, suggested = _pointer_exists_in_schema(ep, cptr)
                if not ok:
                    hint = f"（文档中对应路径可能为 `{suggested}`）" if suggested else ""
                    risks.append({
                        "severity": "warning",
                        "stepIndex": idx,
                        "kind": "invalid_capture_pointer",
                        "message": f"第 {idx + 1} 步提取路径 `{cptr}` 在接口 2xx 响应 Schema 中未找到{hint}",
                        "suggestedPointer": suggested,
                    })

        # ShopAction implicit outputs
        if isinstance(step.get("shopAction"), dict):
            kind = step["shopAction"].get("kind")
            slot = step["shopAction"].get("slot") or 1
            for out_var in {
                "address": ["addressId"],
                "select": [f"skuId{slot}"],
                "add": [f"cartItemId{slot}"],
                "create": ["orderNo"],
            }.get(kind, []):
                captured_at[out_var] = (idx, f"shopAction:{kind}")

    return {"dataEdges": data_edges, "risks": risks}


def _is_placeholder_or_default(value: Any) -> bool:
    if value is None or value == "":
        return True
    if isinstance(value, str):
        if "${" in value:
            return False
        return value in {"1", "test-value", "string", "example"} or len(value) <= 32
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, list):
        return all(not (isinstance(x, str) and "${" in x) for x in value)
    return False


def auto_wire_steps(
    steps: list[dict[str, Any]],
    endpoints_by_id: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Automatically infer upstream response captures and downstream ${flow.xxx} bindings across steps."""
    wired_steps = copy.deepcopy(steps)
    wires: list[dict[str, Any]] = []

    used_var_names: set[str] = set()
    for step in wired_steps:
        for cap in step.get("captures") or []:
            if cap.get("name"):
                used_var_names.add(str(cap["name"]))

    def unique_var_name(base: str) -> str:
        clean = re.sub(r"[^A-Za-z0-9_]", "", base) or "val"
        if not clean[0].isalpha():
            clean = "v_" + clean
        if clean not in used_var_names:
            used_var_names.add(clean)
            return clean
        suffix = 2
        while f"{clean}{suffix}" in used_var_names:
            suffix += 1
        candidate = f"{clean}{suffix}"
        used_var_names.add(candidate)
        return candidate

    def endpoint_for_step(step: dict[str, Any]) -> dict[str, Any] | None:
        ep_id = step.get("endpointId")
        if ep_id and ep_id in endpoints_by_id:
            return endpoints_by_id[ep_id]
        return next(
            (e for e in endpoints_by_id.values() if e["method"] == step.get("method") and e["path"] == step.get("path")),
            None,
        )

    # First pass: normalize login step placeholder credentials to env variables
    for step in wired_steps:
        ep = endpoint_for_step(step)
        if ep and not ep.get("security") and is_login_route(ep["method"], ep["path"]):
            if isinstance(step.get("body"), dict):
                for acc_key in ("account", "username", "phone", "email"):
                    if acc_key in step["body"] and step["body"][acc_key] in {"test-value", "", "string"}:
                        step["body"][acc_key] = "${login_account}"
                for pw_key in ("password", "passwd", "pwd"):
                    if pw_key in step["body"] and step["body"][pw_key] in {"test-value", "", "string"}:
                        step["body"][pw_key] = "${login_password}"

    step_endpoints = [endpoint_for_step(s) for s in wired_steps]
    step_outputs = [extract_response_fields(ep) if ep else [] for ep in step_endpoints]

    for j in range(1, len(wired_steps)):
        consumer_step = wired_steps[j]
        consumer_ep = step_endpoints[j]
        if not consumer_ep or consumer_step.get("shopAction"):
            continue
        inputs = extract_input_fields(consumer_ep)
        for inp in inputs:
            loc = inp["location"]
            param_name = inp["name"]
            # Check current value — skip if user already bound a variable
            if loc == "path":
                cur_val = (consumer_step.get("pathValues") or {}).get(param_name)
            elif loc == "query":
                cur_val = (consumer_step.get("query") or {}).get(param_name)
            else:
                cur_val = consumer_step.get("body", {}).get(param_name) if isinstance(consumer_step.get("body"), dict) else None
            if not _is_placeholder_or_default(cur_val):
                continue

            # Search backward for closest upstream step producing this semanticKey
            matched_idx = None
            matched_rf = None
            for i in range(j - 1, -1, -1):
                if wired_steps[i].get("shopAction"):
                    continue
                for rf in step_outputs[i]:
                    if rf["semanticKey"] == inp["semanticKey"]:
                        matched_idx = i
                        matched_rf = rf
                        break
                if matched_idx is not None:
                    break
            if matched_idx is None or matched_rf is None:
                continue

            upstream = wired_steps[matched_idx]
            upstream.setdefault("captures", [])
            existing_cap = next((c for c in upstream["captures"] if c.get("pointer") == matched_rf["pointer"]), None)
            if existing_cap:
                var_name = existing_cap["name"]
            else:
                var_name = unique_var_name(matched_rf["varName"])
                is_secret = any(k in var_name.lower() for k in ("token", "secret", "password", "key"))
                upstream["captures"].append({
                    "name": var_name,
                    "pointer": matched_rf["pointer"],
                    "secret": is_secret,
                })

            ref_expr = f"${{flow.{var_name}}}"
            bound_val: Any = [ref_expr] if inp["isArray"] else ref_expr
            if loc == "path":
                consumer_step.setdefault("pathValues", {})[param_name] = ref_expr
            elif loc == "query":
                consumer_step.setdefault("query", {})[param_name] = ref_expr
            else:
                if not isinstance(consumer_step.get("body"), dict):
                    consumer_step["body"] = {}
                consumer_step["body"][param_name] = bound_val

            wires.append({
                "fromStep": matched_idx + 1,
                "toStep": j + 1,
                "variable": var_name,
                "pointer": matched_rf["pointer"],
                "targetLocation": loc,
                "targetField": param_name,
            })

    return wired_steps, wires


def step_template_from_endpoint(endpoint: dict[str, Any]) -> dict[str, Any]:
    path_values, query, headers = resolved_params(endpoint)
    schema = (endpoint.get("body") or {}).get("schema", {})
    return {
        "endpointId": endpoint["id"],
        "name": endpoint.get("summary") or endpoint["path"],
        "method": endpoint["method"],
        "path": endpoint["path"],
        "pathValues": path_values,
        "query": query,
        "headers": headers,
        "body": sample_value(schema) if schema else None,
        "expectedStatus": positive_status(endpoint),
        "captures": [],
        "assertions": [],
    }


def build_flow_draft(
    endpoints: list[dict[str, Any]],
    *,
    target_endpoint_id: str | None = None,
    endpoint_ids: list[str] | None = None,
    include_prerequisites: bool = True,
    name: str | None = None,
    spec_types: dict[int, str] | None = None,
) -> dict[str, Any]:
    """Synthesize a wired flow draft from either a target endpoint (auto-backtracking prerequisites) or a list of endpoints."""
    ep_by_id = {ep["id"]: ep for ep in endpoints}
    selected_ids: list[str] = []

    if target_endpoint_id:
        if target_endpoint_id not in ep_by_id:
            raise ValueError("目标接口不存在")
        if include_prerequisites:
            graph = analyze_project_dependencies(endpoints, [], spec_types)
            data_in: dict[str, list[dict[str, Any]]] = {}
            for edge in graph["edges"]:
                if edge["kind"] == "data":
                    data_in.setdefault(edge["to"], []).append(edge)
            login_ep = ep_by_id.get(graph["loginEndpointId"]) if graph.get("loginEndpointId") else None
            selected_ids = _backtrack_prerequisites(target_endpoint_id, ep_by_id, data_in, login_ep, max_steps=12)
        else:
            selected_ids = [target_endpoint_id]
    elif endpoint_ids:
        selected_ids = [eid for eid in endpoint_ids if eid in ep_by_id]
        if include_prerequisites and selected_ids:
            login_ep = next(
                (ep for ep in endpoints if not ep.get("security") and is_login_route(ep["method"], ep["path"])),
                None,
            )
            if (
                login_ep
                and login_ep["id"] not in selected_ids
                and any(ep_by_id[eid].get("security") for eid in selected_ids)
            ):
                selected_ids.insert(0, login_ep["id"])
    else:
        raise ValueError("请指定目标接口或接口列表")

    if not selected_ids:
        raise ValueError("未找到可用的接口定义")

    raw_steps = [step_template_from_endpoint(ep_by_id[eid]) for eid in selected_ids]
    wired_steps, wires = auto_wire_steps(raw_steps, ep_by_id)
    target_ep = ep_by_id[selected_ids[-1]]
    draft_name = (name or "").strip() or f"{target_ep.get('summary') or target_ep['path']} - 自动编排流程"
    draft_desc = f"由依赖图谱自动编排（{len(wired_steps)} 步，已自动串联 {len(wires)} 处变量传递）"
    return {
        "name": draft_name[:120],
        "description": draft_desc,
        "endpointIds": selected_ids,
        "steps": wired_steps,
        "wires": wires,
    }
