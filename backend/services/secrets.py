"""Server-side encrypted storage and runtime resolution for environment secrets."""
from __future__ import annotations

from typing import Any

from ..runtime import rt
from ..security.crypto import decrypt_secret, encrypt_secret

AUTH_SECRET_FIELDS = (
    "token",
    "username",
    "password",
    "apiKey",
    "apiKeyName",
    "tokenUrl",
    "clientId",
    "clientSecret",
    "scope",
)


def save_environment_secrets(
    connection,
    environment_id: str,
    *,
    auth_secrets: dict[str, str] | None = None,
    secret_variables: dict[str, str] | None = None,
    timeout_sec: int | None = None,
    clear_auth: bool = False,
    clear_variables: list[str] | tuple[str, ...] = (),
    updated_by: str | None = None,
) -> None:
    ts = rt.now()
    if clear_auth:
        connection.execute(
            "DELETE FROM environment_secrets WHERE environment_id=? AND kind='auth'",
            (environment_id,),
        )
    if auth_secrets:
        for key, value in auth_secrets.items():
            if key not in AUTH_SECRET_FIELDS or value is None:
                continue
            text_val = str(value).strip()
            if not text_val:
                continue
            connection.execute(
                """INSERT INTO environment_secrets(environment_id, kind, key_name, ciphertext, updated_by, updated_at)
                VALUES(?, 'auth', ?, ?, ?, ?)
                ON CONFLICT (environment_id, kind, key_name) DO UPDATE SET
                    ciphertext=excluded.ciphertext,
                    updated_by=excluded.updated_by,
                    updated_at=excluded.updated_at""",
                (environment_id, key, encrypt_secret(text_val), updated_by, ts),
            )
    if timeout_sec is not None:
        clamped = str(min(60, max(1, int(timeout_sec))))
        connection.execute(
            """INSERT INTO environment_secrets(environment_id, kind, key_name, ciphertext, updated_by, updated_at)
            VALUES(?, 'setting', 'timeoutSec', ?, ?, ?)
            ON CONFLICT (environment_id, kind, key_name) DO UPDATE SET
                ciphertext=excluded.ciphertext,
                updated_by=excluded.updated_by,
                updated_at=excluded.updated_at""",
            (environment_id, encrypt_secret(clamped), updated_by, ts),
        )
    for key in clear_variables:
        connection.execute(
            "DELETE FROM environment_secrets WHERE environment_id=? AND kind='variable' AND key_name=?",
            (environment_id, key),
        )
    if secret_variables:
        for key, value in secret_variables.items():
            if value is None:
                continue
            text_val = str(value)
            if not text_val.strip():
                continue
            connection.execute(
                """INSERT INTO environment_secrets(environment_id, kind, key_name, ciphertext, updated_by, updated_at)
                VALUES(?, 'variable', ?, ?, ?, ?)
                ON CONFLICT (environment_id, kind, key_name) DO UPDATE SET
                    ciphertext=excluded.ciphertext,
                    updated_by=excluded.updated_by,
                    updated_at=excluded.updated_at""",
                (environment_id, key, encrypt_secret(text_val), updated_by, ts),
            )


def describe_environment_secrets(connection, environment_id: str) -> dict[str, Any]:
    rows = connection.execute(
        "SELECT kind, key_name, ciphertext FROM environment_secrets WHERE environment_id=?",
        (environment_id,),
    ).fetchall()
    auth_keys: list[str] = []
    var_keys: list[str] = []
    timeout_sec: int | None = None
    for row in rows:
        if row["kind"] == "auth":
            auth_keys.append(row["key_name"])
        elif row["kind"] == "variable":
            var_keys.append(row["key_name"])
        elif row["kind"] == "setting" and row["key_name"] == "timeoutSec":
            try:
                timeout_sec = int(decrypt_secret(row["ciphertext"]))
            except Exception:
                timeout_sec = None
    return {
        "configuredAuthKeys": sorted(auth_keys),
        "configuredSecretVariables": sorted(var_keys),
        "timeoutSec": timeout_sec,
    }


def resolve_runtime_secrets(
    connection,
    environment_id: str,
    *,
    request_auth: dict[str, Any] | None = None,
    request_secret_variables: dict[str, str] | None = None,
    request_settings: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, str], dict[str, Any]]:
    """Load encrypted server-side secrets and overlay any non-empty per-request overrides."""
    auth: dict[str, Any] = {}
    secret_vars: dict[str, str] = {}
    settings: dict[str, Any] = {}
    rows = connection.execute(
        "SELECT kind, key_name, ciphertext FROM environment_secrets WHERE environment_id=?",
        (environment_id,),
    ).fetchall()
    for row in rows:
        value = decrypt_secret(row["ciphertext"])
        if row["kind"] == "auth":
            auth[row["key_name"]] = value
        elif row["kind"] == "variable":
            secret_vars[row["key_name"]] = value
        elif row["kind"] == "setting" and row["key_name"] == "timeoutSec":
            try:
                settings["timeoutSec"] = int(value)
            except ValueError:
                pass
    for key, value in (request_auth or {}).items():
        if value is not None and str(value).strip():
            auth[key] = value
    for key, value in (request_secret_variables or {}).items():
        if value is not None and str(value).strip():
            secret_vars[key] = str(value)
    for key, value in (request_settings or {}).items():
        if value is not None:
            settings[key] = value
    return auth, secret_vars, settings
