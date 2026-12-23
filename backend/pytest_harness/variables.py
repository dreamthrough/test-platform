import json
import re


VARIABLE_NAME = re.compile(r"[^\W\d][\w.-]*")
PLACEHOLDER = re.compile(r"\$\{(" + VARIABLE_NAME.pattern + r")\}")
REQUEST_FIELDS = {"path", "pathValues", "query", "headers", "body"}
AUTH_FIELDS = {
    "basic": {"username", "password"},
    "bearer": {"token"},
    "api_key_header": {"apiKey", "apiKeyName"},
    "api_key_query": {"apiKey", "apiKeyName"},
    "oauth2": {"tokenUrl", "clientId", "clientSecret", "scope"},
}


class VariableError(ValueError):
    pass


def _placeholder_names(value):
    if isinstance(value, str):
        yield from PLACEHOLDER.findall(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _placeholder_names(key)
            yield from _placeholder_names(item)
    elif isinstance(value, list):
        for item in value:
            yield from _placeholder_names(item)


def request_variable_names(request):
    return {name for key, value in request.items() if key in REQUEST_FIELDS for name in _placeholder_names(value)}


def substitute(value, variables, preserve_type=False, *, defer_unknown=False):
    if isinstance(value, str):
        def lookup(name):
            if name not in variables:
                if defer_unknown:
                    return "${" + name + "}"
                if name.startswith("flow."):
                    raise VariableError(f"流程变量尚未提取：{name}")
                raise VariableError(f"当前环境未配置变量：{name}")
            return variables[name]

        exact = PLACEHOLDER.fullmatch(value)
        if exact and preserve_type:
            return lookup(exact[1])
        if exact and variables.get(exact[1], "") is None:
            return None

        def replace(match):
            result = lookup(match[1])
            return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)

        return PLACEHOLDER.sub(replace, value)
    if isinstance(value, list):
        return [substitute(item, variables, preserve_type, defer_unknown=defer_unknown) for item in value]
    if isinstance(value, dict):
        return {substitute(key, variables, defer_unknown=defer_unknown) or key:
                substitute(item, variables, preserve_type, defer_unknown=defer_unknown) for key, item in value.items()}
    return value


def resolve_case(case, variables, *, defer_unknown=False):
    result = {key: substitute(value, variables, key == "body", defer_unknown=defer_unknown)
              if key in REQUEST_FIELDS else value for key, value in case.items()}
    if result.get("path") is None:
        result["path"] = ""
    return result


def response_value(payload, pointer):
    for field in pointer.split("/")[1:]:
        key = field.replace("~1", "/").replace("~0", "~")
        if isinstance(payload, list) and re.fullmatch(r"0|[1-9][0-9]*", key):
            payload = payload[int(key)]
        elif isinstance(payload, dict):
            payload = payload[key]
        else:
            raise KeyError(pointer)
    return payload


def resolve_auth(auth, variables):
    fields = AUTH_FIELDS.get(auth.get("mode"), ())
    return {key: substitute(value, variables) if key in fields else value for key, value in auth.items()}
