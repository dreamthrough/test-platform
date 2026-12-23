import re
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs, quote, quote_plus, urlsplit

from .variables import request_variable_names, resolve_case


class MissingFieldsError(ValueError):
    def __init__(self, fields):
        super().__init__("请求未发送：缺少必填字段")
        self.fields = fields


def is_empty(value):
    return value is None or value == [] or (isinstance(value, str) and not value.strip())


def missing_body_fields(schema, value, path="body"):
    if not isinstance(schema, dict):
        return
    for part in schema.get("allOf") or []:
        yield from missing_body_fields(part, value, path)
    variants = [part for part in (schema.get("oneOf") or schema.get("anyOf") or [])
                if isinstance(part, dict) and (value is None or part.get("type") != "null")]
    if variants:
        yield from min((list(missing_body_fields(part, value, path)) for part in variants), key=len)
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        for key in dict.fromkeys([*(schema.get("required") or []), *properties]):
            field_path = f"{path}.{key}"
            field_schema = properties.get(key) or {}
            if isinstance(field_schema, dict) and field_schema.get("readOnly"):
                continue
            field_value = value.get(key)
            if key in required and is_empty(field_value):
                yield field_path
            elif key in value:
                yield from missing_body_fields(field_schema, field_value, field_path)
    elif isinstance(value, list):
        items = schema.get("items")
        for index, item in enumerate(value):
            item_path = f"{path}[{index}]"
            if is_empty(item) and isinstance(items, dict) and items.get("type") in ("integer", "number", "object", "string", "boolean") and not items.get("nullable"):
                yield item_path
            else:
                yield from missing_body_fields(items, item, item_path)


def needs_required_check(step):
    return int(step.get("expectedStatus", 200)) < 400


def deferred_auth_fields(step, auth, *, may_have_flow_token=False):
    if step.get("authOverride") == "none":
        return set()
    mode = auth.get("mode")
    fields = set()
    if may_have_flow_token or (mode == "bearer" and auth.get("token")) or mode == "basic" or (
            mode == "oauth2" and auth.get("tokenUrl") and auth.get("clientId")):
        fields.add(("header", "authorization"))
    if mode == "api_key_header" and auth.get("apiKey"):
        fields.add(("header", (auth.get("apiKeyName") or "X-API-Key").lower()))
    if mode == "api_key_query" and auth.get("apiKey"):
        fields.add(("query", auth.get("apiKeyName") or "api_key"))
    return fields


def missing_request_fields(step, path, query, headers, *, deferred=(), defer_cookies=False):
    contract = step.get("requestContract") or {}
    route = urlsplit(path)
    embedded_query = parse_qs(route.query, keep_blank_values=True)
    headers = {key.lower(): value for key, value in headers.items()}
    cookies = SimpleCookie()
    if headers.get("cookie"):
        try:
            cookies.load(headers["cookie"])
        except CookieError:
            pass
    missing = []
    params = contract.get("params", [])
    declared_paths = {param["name"] for param in params if param["in"] == "path"}
    path_values = step.get("pathValues") or {}
    missing.extend(f"path.{name}" for name in re.findall(r"(?<!\$)\{([^{}]+)\}", urlsplit(step["path"]).path)
                   if name not in declared_paths and is_empty(path_values.get(name)))
    for param in params:
        name, location = param["name"], param["in"]
        if (location, name.lower() if location == "header" else name) in deferred:
            continue
        if location == "path":
            placeholder = "{" + name + "}"
            absent = placeholder in urlsplit(step["path"]).path and is_empty(path_values.get(name))
        elif location == "query":
            absent = is_empty(query.get(name)) and all(is_empty(item) for item in embedded_query.get(name, []))
        elif location == "header":
            absent = is_empty(headers.get(name.lower()))
        elif location == "cookie":
            absent = not defer_cookies and (name not in cookies or is_empty(cookies[name].value))
        else:
            continue
        if absent:
            missing.append(f"{location}.{name}")

    body = contract.get("body") or {}
    value = step.get("body")
    if body.get("required") and is_empty(value):
        missing.extend(list(missing_body_fields(body.get("schema"), {})) or ["body"])
    else:
        missing.extend(missing_body_fields(body.get("schema"), value))
    return list(dict.fromkeys(missing))


def preflight_issues(cases, variables, auth, *, check_single_variables=False):
    issues = []
    for case in cases:
        steps = case.get("steps") or []
        for index, step in enumerate(steps or [case], 1):
            if step.get('shopAction'):
                continue
            # Environment values must be ready before a flow starts; response captures are resolved as it runs.
            missing_variables = []
            if steps or check_single_variables:
                missing_variables = sorted(name for name in request_variable_names(step)
                                           if not (steps and name.startswith("flow.")) and name not in variables)
            fields = []
            if needs_required_check(step):
                resolved = resolve_case(step, variables, defer_unknown=True)
                fields = missing_request_fields(
                    resolved, resolved["path"], resolved.get("query") or {}, resolved.get("headers") or {},
                    deferred=deferred_auth_fields(resolved, {} if case.get("authOverride") == "none" else auth,
                                                  may_have_flow_token=bool(steps and index > 1)),
                    defer_cookies=True,
                )
            if fields or missing_variables:
                issue = {"caseName": case["name"], "fields": fields}
                if steps:
                    issue.update(stepIndex=index, stepName=step.get("name") or step["path"])
                if missing_variables:
                    issue["missingVariables"] = missing_variables
                issues.append(issue)
    return issues


def response_diagnostics(payload):
    # The caller supplies the redacted response preview. Only retain messages and field paths.
    if not isinstance(payload, dict):
        return {}
    result = {}
    message = next((payload[key].strip() for key in ("message", "msg", "detail")
                    if isinstance(payload.get(key), str) and payload[key].strip()), None)
    if message:
        result["responseMessage"] = message

    fields = []

    def add_field(field, message):
        if isinstance(field, str) and isinstance(message, str) and field and message.strip():
            entry = {"field": field[:200], "message": message.strip()}
            if entry not in fields:
                fields.append(entry)

    def field_errors(errors):
        if isinstance(errors, dict):
            for field, messages in errors.items():
                for message in messages if isinstance(messages, list) else [messages]:
                    add_field(field, message)
        elif isinstance(errors, list):
            for error in errors:
                if not isinstance(error, dict):
                    continue
                field = error.get("loc", error.get("field"))
                if isinstance(field, list) and all(isinstance(part, (str, int)) for part in field):
                    field = re.sub(r"\.(\d+)(?=\.|$)", r"[\1]", ".".join(map(str, field)))
                add_field(field, error.get("msg", error.get("message")))

    data = payload.get("data")
    for errors in (payload.get("detail"), payload.get("errors"), data.get("errors") if isinstance(data, dict) else None):
        field_errors(errors)
    if fields:
        result["fieldErrors"] = fields[:20]
    return result


def redact_text(text, secrets):
    variants = set()
    for secret in secrets:
        if secret:
            value = str(secret)
            variants.update((value, quote(value, safe=""), quote_plus(value)))
    for value in sorted(variants, key=len, reverse=True):
        text = text.replace(value, "[已脱敏]")
    return text


def response_business_code(response):
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    for key in ("code", "errCode", "errorCode"):
        value = payload.get(key)
        if isinstance(value, (int, str)) and not isinstance(value, bool) and str(value).strip():
            return value
    return None
