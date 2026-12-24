"""Generic API response assertion engine: JSONPath, HTTP headers, latency, and JSON Schema."""
from __future__ import annotations

import re
from typing import Any

VALID_ASSERTION_TYPES = {"jsonpath", "header", "latency_ms", "schema"}
VALID_OPERATORS = {
    "eq", "neq", "contains", "not_contains", "exists", "not_exists",
    "gt", "gte", "lt", "lte", "regex", "type", "len_eq", "len_gte", "len_lte",
}

_TOKEN_RE = re.compile(
    r"""
    \.\s*(?P<dot>[A-Za-z_][A-Za-z0-9_\-]*)
    |\[\s*(?P<wildcard>\*)\s*\]
    |\[\s*(?P<index>-?\d+)\s*\]
    |\[\s*'(?P<sq>[^']*)'\s*\]
    |\[\s*"(?P<dq>[^"]*)"\s*\]
    """,
    re.VERBOSE,
)


def parse_jsonpath(expr: str) -> list[tuple[str, Any]]:
    """Parse a standard JSONPath expression starting with `$` into traversal tokens."""
    cleaned = (expr or "").strip()
    if not cleaned or not cleaned.startswith("$"):
        raise ValueError(f"JSONPath 必须以 $ 开头：{expr}")
    pos = 1
    tokens: list[tuple[str, Any]] = []
    while pos < len(cleaned):
        match = _TOKEN_RE.match(cleaned, pos)
        if not match:
            raise ValueError(f"无效的 JSONPath 片段：{cleaned[pos:]}")
        pos = match.end()
        if match.group("dot") is not None:
            tokens.append(("key", match.group("dot")))
        elif match.group("wildcard") is not None:
            tokens.append(("wildcard", None))
        elif match.group("index") is not None:
            tokens.append(("index", int(match.group("index"))))
        elif match.group("sq") is not None:
            tokens.append(("key", match.group("sq")))
        elif match.group("dq") is not None:
            tokens.append(("key", match.group("dq")))
    return tokens


def extract_jsonpath(data: Any, expr: str) -> tuple[bool, Any]:
    """Evaluate a JSONPath expression against parsed JSON data.

    Returns (found, value). When wildcard `[*]` is used, returns (True, list_of_matches)
    if at least one element matched, or (False, None) otherwise.
    """
    tokens = parse_jsonpath(expr)
    has_wildcard = any(kind == "wildcard" for kind, _ in tokens)
    nodes = [data]
    for kind, arg in tokens:
        next_nodes: list[Any] = []
        for node in nodes:
            if kind == "key":
                if isinstance(node, dict) and arg in node:
                    next_nodes.append(node[arg])
            elif kind == "index":
                if isinstance(node, list) and -len(node) <= arg < len(node):
                    next_nodes.append(node[arg])
            elif kind == "wildcard":
                if isinstance(node, list):
                    next_nodes.extend(node)
                elif isinstance(node, dict):
                    next_nodes.extend(node.values())
        nodes = next_nodes
        if not nodes:
            return False, None
    if has_wildcard:
        return True, nodes
    return True, nodes[0]


def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def validate_json_schema(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validate JSON data against a practical subset of JSON Schema Draft 7 / OpenAPI 3."""
    if not isinstance(schema, dict):
        return [f"{path}: Schema 必须为对象"]
    errors: list[str] = []

    if value is None:
        if schema.get("nullable") or schema.get("type") == "null" or (
            isinstance(schema.get("type"), list) and "null" in schema["type"]
        ):
            return []
        if "type" in schema:
            return [f"{path}: 值为 null，预期类型 {schema['type']}"]
        return []

    expected_type = schema.get("type")
    if expected_type is not None:
        allowed = expected_type if isinstance(expected_type, list) else [expected_type]
        actual_type = _json_type_name(value)
        matched_type = actual_type in allowed or (actual_type == "integer" and "number" in allowed)
        if not matched_type:
            return [f"{path}: 类型为 {actual_type}，预期 {'/'.join(str(t) for t in allowed)}"]

    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: 值为 {value!r}，预期固定值 {schema['const']!r}")
    if "enum" in schema and isinstance(schema["enum"], list) and value not in schema["enum"]:
        errors.append(f"{path}: 值为 {value!r}，不在枚举 {schema['enum']!r} 中")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} 小于最小值 {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} 大于最大值 {schema['maximum']}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            errors.append(f"{path}: 字符串长度 {len(value)} 小于 {schema['minLength']}")
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            errors.append(f"{path}: 字符串长度 {len(value)} 大于 {schema['maxLength']}")
        if "pattern" in schema and not re.search(str(schema["pattern"]), value):
            errors.append(f"{path}: 不匹配正则 {schema['pattern']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < int(schema["minItems"]):
            errors.append(f"{path}: 数组长度 {len(value)} 小于 {schema['minItems']}")
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            errors.append(f"{path}: 数组长度 {len(value)} 大于 {schema['maxItems']}")
        if isinstance(schema.get("items"), dict):
            for idx, item in enumerate(value[:100]):
                errors.extend(validate_json_schema(item, schema["items"], f"{path}[{idx}]"))

    if isinstance(value, dict):
        for req in schema.get("required") or []:
            if req not in value:
                errors.append(f"{path}: 缺少必填字段 {req}")
        for key, prop_schema in (schema.get("properties") or {}).items():
            if key in value and isinstance(prop_schema, dict):
                errors.extend(validate_json_schema(value[key], prop_schema, f"{path}.{key}"))

    return errors


def _compare(operator: str, found: bool, actual: Any, expected: Any) -> tuple[bool, str]:
    if operator == "exists":
        return found, "" if found else "目标路径不存在"
    if operator == "not_exists":
        return (not found), "" if not found else f"目标路径不应存在，但实际值为 {actual!r}"
    if not found:
        return False, "目标路径不存在"

    if operator == "eq":
        ok = actual == expected or (
            not isinstance(actual, bool)
            and not isinstance(expected, bool)
            and str(actual) == str(expected)
            and isinstance(actual, (int, float))
            and isinstance(expected, (int, float))
        )
        return ok, "" if ok else f"实际值 {actual!r} != 预期值 {expected!r}"
    if operator == "neq":
        ok = actual != expected
        return ok, "" if ok else f"实际值不应等于 {expected!r}"
    if operator == "contains":
        if isinstance(actual, str):
            ok = str(expected) in actual
        elif isinstance(actual, (list, tuple, set, dict)):
            ok = expected in actual
        else:
            ok = False
        return ok, "" if ok else f"实际值 {actual!r} 不包含 {expected!r}"
    if operator == "not_contains":
        if isinstance(actual, str):
            ok = str(expected) not in actual
        elif isinstance(actual, (list, tuple, set, dict)):
            ok = expected not in actual
        else:
            ok = True
        return ok, "" if ok else f"实际值 {actual!r} 不应包含 {expected!r}"
    if operator in {"gt", "gte", "lt", "lte"}:
        try:
            if isinstance(actual, bool) or isinstance(expected, bool):
                raise TypeError
            a_num, e_num = float(actual), float(expected)
        except (TypeError, ValueError):
            return False, f"无法进行数值比较：{actual!r} vs {expected!r}"
        ops = {"gt": a_num > e_num, "gte": a_num >= e_num, "lt": a_num < e_num, "lte": a_num <= e_num}
        ok = ops[operator]
        sym = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[operator]
        return ok, "" if ok else f"实际值 {actual} 不满足 {sym} {expected}"
    if operator == "regex":
        try:
            ok = bool(re.search(str(expected), str(actual)))
        except re.error as exc:
            return False, f"正则表达式无效：{exc}"
        return ok, "" if ok else f"实际值 {actual!r} 不匹配正则 {expected!r}"
    if operator == "type":
        actual_type = _json_type_name(actual)
        expected_type = str(expected).strip().lower()
        ok = actual_type == expected_type or (actual_type == "integer" and expected_type == "number")
        return ok, "" if ok else f"实际类型 {actual_type} != 预期类型 {expected_type}"
    if operator in {"len_eq", "len_gte", "len_lte"}:
        if not isinstance(actual, (str, list, dict, tuple)):
            return False, f"实际值类型 {_json_type_name(actual)} 不支持长度断言"
        length = len(actual)
        try:
            target_len = int(expected)
        except (TypeError, ValueError):
            return False, f"长度阈值必须为整数：{expected!r}"
        ok = (
            length == target_len
            if operator == "len_eq"
            else length >= target_len
            if operator == "len_gte"
            else length <= target_len
        )
        return ok, "" if ok else f"实际长度 {length} 不满足 {operator} {target_len}"
    return False, f"不支持的断言运算符：{operator}"


def validate_assertions_payload(raw_assertions: Any) -> list[dict[str, Any]]:
    """Validate and normalize a list of assertion definitions submitted through the API."""
    if raw_assertions is None:
        return []
    if not isinstance(raw_assertions, list):
        raise ValueError("assertions 必须为列表")
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_assertions[:50], start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx} 条断言格式无效")
        kind = str(item.get("type") or "").strip().lower()
        if kind not in VALID_ASSERTION_TYPES:
            raise ValueError(f"第 {idx} 条断言类型不支持：{kind}")
        target = str(item.get("target") or item.get("path") or "").strip()
        operator = str(item.get("operator") or ("lte" if kind == "latency_ms" else "eq")).strip().lower()
        expected = item.get("expected")
        if kind == "jsonpath":
            parse_jsonpath(target)
            if operator not in VALID_OPERATORS:
                raise ValueError(f"第 {idx} 条断言运算符不支持：{operator}")
        elif kind == "header":
            if not target:
                raise ValueError(f"第 {idx} 条响应头断言缺少 Header 名称")
            if operator not in {"eq", "neq", "contains", "not_contains", "exists", "not_exists", "regex"}:
                raise ValueError(f"第 {idx} 条响应头断言运算符不支持：{operator}")
        elif kind == "latency_ms":
            operator = "lt" if operator == "lt" else "lte"
            try:
                expected = float(expected)
                if expected <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError(f"第 {idx} 条耗时断言阈值必须为大于 0 的毫秒数") from None
            target = "durationMs"
        elif kind == "schema":
            if not isinstance(expected, dict):
                raise ValueError(f"第 {idx} 条 Schema 断言的 expected 必须为 JSON Schema 对象")
            operator = "matches"
            target = target or "$"
            if target != "$":
                parse_jsonpath(target)
        entry: dict[str, Any] = {
            "type": kind,
            "target": target,
            "operator": operator,
            "expected": expected,
        }
        if item.get("description"):
            entry["description"] = str(item["description"]).strip()[:200]
        normalized.append(entry)
    return normalized


def evaluate_assertions(
    response,
    duration_ms: float,
    assertions: list[dict[str, Any]] | None,
) -> tuple[bool, list[dict[str, Any]], list[str]]:
    """Run all configured assertions against an HTTP response and timing."""
    if not assertions:
        return True, [], []

    parsed_json: Any = None
    json_loaded = False
    json_error: str | None = None

    def _get_json():
        nonlocal parsed_json, json_loaded, json_error
        if not json_loaded:
            json_loaded = True
            try:
                parsed_json = response.json()
            except Exception:
                json_error = "响应正文不是有效 JSON"
        return parsed_json, json_error

    results: list[dict[str, Any]] = []
    failure_messages: list[str] = []

    for rule in assertions:
        kind = str(rule.get("type") or "").lower()
        target = str(rule.get("target") or "")
        operator = str(rule.get("operator") or "eq").lower()
        expected = rule.get("expected")
        desc = rule.get("description") or ""
        passed = False
        actual: Any = None
        message = ""

        if kind == "latency_ms":
            actual = duration_ms
            passed, message = _compare(operator if operator in {"lt", "lte"} else "lte", True, duration_ms, expected)
            if not passed:
                message = f"响应耗时 {duration_ms}ms 超过阈值 {expected}ms"
        elif kind == "header":
            headers_ci = {k.lower(): v for k, v in (response.headers or {}).items()}
            found = target.lower() in headers_ci
            actual = headers_ci.get(target.lower())
            passed, message = _compare(operator, found, actual, expected)
            if not passed:
                message = f"Header[{target}] {message}"
        elif kind == "jsonpath":
            data, err = _get_json()
            if err:
                passed, message = False, f"JSONPath({target}) 失败：{err}"
            else:
                try:
                    found, actual = extract_jsonpath(data, target)
                    passed, message = _compare(operator, found, actual, expected)
                    if not passed:
                        message = f"JSONPath({target}) {message}"
                except ValueError as exc:
                    passed, message = False, str(exc)
        elif kind == "schema":
            data, err = _get_json()
            if err:
                passed, message = False, f"Schema 校验失败：{err}"
            else:
                scope_target = target or "$"
                if scope_target != "$":
                    found, scoped = extract_jsonpath(data, scope_target)
                    if not found:
                        passed, message = False, f"Schema 校验目标路径 {scope_target} 不存在"
                    else:
                        actual = _json_type_name(scoped)
                        schema_errors = validate_json_schema(scoped, expected if isinstance(expected, dict) else {}, scope_target)
                        passed = not schema_errors
                        message = "；".join(schema_errors[:3])
                else:
                    actual = _json_type_name(data)
                    schema_errors = validate_json_schema(data, expected if isinstance(expected, dict) else {}, "$")
                    passed = not schema_errors
                    message = "；".join(schema_errors[:3])
        else:
            passed, message = False, f"未知断言类型：{kind}"

        record = {
            "type": kind,
            "target": target,
            "operator": operator,
            "expected": expected,
            "actual": actual,
            "passed": passed,
            "message": message or "通过",
        }
        if desc:
            record["description"] = desc
        results.append(record)
        if not passed:
            failure_messages.append(desc + "：" + message if desc else message)

    return len(failure_messages) == 0, results, failure_messages
