"""Bearer login for a run, using only credentials from its current environment."""
import os
import re
from urllib.parse import urlsplit

import requests

from .pytest_harness.diagnostics import missing_body_fields

TOKEN_VARIABLE = "access_token"
ACCOUNT_VARIABLE = "login_account"
PASSWORD_VARIABLE = "login_password"
LOGIN_PATH = re.compile(r"/(?:[^/?#]+/)*(?:login|sign-in|signin)/?", re.IGNORECASE)
ACCOUNT_FIELDS = ("account", "username", "email", "phone", "mobile")
PASSWORD_FIELDS = ("password", "passwd")


class LoginError(ValueError):
    pass


def direct_test_session():
    session = requests.Session()
    session.trust_env = False
    session.verify = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE") or True
    return session


def bearer_token(value):
    if isinstance(value, str) and value and all("!" <= char <= "~" for char in value):
        return value
    return None


def response_access_token(response):
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    for fields in (payload, payload.get("data")):
        if not isinstance(fields, dict):
            continue
        token_type = fields.get("tokenType", fields.get("token_type", "Bearer"))
        if not isinstance(token_type, str) or token_type.lower() != "bearer":
            continue
        for key in ("access_token", "accessToken"):
            if token := bearer_token(fields.get(key)):
                return token
    return None


def is_login_route(method, path):
    return (method == "POST" and LOGIN_PATH.fullmatch(path) is not None
            and not any(c in path for c in "{}%\\\x00\r\n") and not {".", ".."}.intersection(path.split("/")))


def needs_environment_token(step):
    if not step.get("requiresBearer") or step.get("authOverride") == "none" or step.get("expectedStatus") in (401, 403):
        return False
    explicit = next((value for key, value in (step.get("headers") or {}).items()
                     if key.lower() == "authorization" and isinstance(value, str) and value.strip()), "")
    return not explicit or "${access_token}" in explicit


def bearer_prerequisites(cases):
    for case in cases:
        if case.get("authOverride") == "none":
            continue
        login_precedes = False
        for step in case.get("steps") or [case]:
            if needs_environment_token(step) and not login_precedes:
                yield step
            if step.get("loginEndpoint") and 200 <= step["expectedStatus"] < 300:
                login_precedes = True


def login_variables(variables):
    def get(*names):
        return next((value for name in names if isinstance(value := variables.get(name), str) and value.strip()), None)
    return get(ACCOUNT_VARIABLE, "account", "username", "email", "phone", "mobile"), get(PASSWORD_VARIABLE, "password")


def login_for_token(base_url, path, schema, credentials, timeout):
    url = urlsplit(base_url)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment or not is_login_route("POST", path):
        raise LoginError("自动登录未执行：请检查环境 Base URL 和登录接口定义")
    properties = schema.get("properties") or {}
    account_field = next((key for key in ACCOUNT_FIELDS if key in properties), None)
    password_field = next((key for key in PASSWORD_FIELDS if key in properties), None)
    if not account_field or not password_field:
        raise LoginError("自动登录未执行：登录接口需要声明 JSON 账号和密码字段")
    body = {account_field: credentials[0], password_field: credentials[1]}
    if fields := list(missing_body_fields(schema, body)):
        raise LoginError("自动登录未执行：登录接口缺少必填字段 " + '、'.join(fields))
    try:
        with direct_test_session() as session:
            response = session.post(base_url.rstrip("/") + "/" + path.lstrip("/"), json=body, timeout=timeout, allow_redirects=False)
    except requests.RequestException:
        raise LoginError("自动登录失败：登录接口无法连接或响应超时") from None
    if not 200 <= response.status_code < 300:
        raise LoginError(f"自动登录失败：登录接口返回 HTTP {response.status_code}，请检查环境中的测试账号和密码")
    if not (token := response_access_token(response)):
        raise LoginError("自动登录失败：登录响应中没有 Bearer access_token")
    return token
