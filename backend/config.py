"""Centralized runtime settings for both local development and team deployments."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_origins(raw: str | None) -> list[str]:
    if not raw or not raw.strip():
        return ["http://localhost:5173", "http://127.0.0.1:5173"]
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    root_dir: Path
    data_dir: Path
    database_url: str
    cors_origins: list[str]
    platform_secret_key: str
    local_cli_enabled: bool
    max_concurrent_runs: int
    max_concurrent_runs_per_env: int
    worker_mode: str
    worker_lease_seconds: int
    allure_command: str
    auth_required: bool
    session_ttl_hours: int
    cookie_secure: bool
    bootstrap_admin_username: str
    bootstrap_admin_password: str
    bootstrap_admin_email: str

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith(("postgresql://", "postgresql+", "postgres://"))

    @property
    def default_sqlite_path(self) -> Path:
        return self.data_dir / "agent.sqlite3"


def load_settings() -> Settings:
    data_dir = Path(os.environ.get("INTERFACE_TEST_DATA_DIR") or os.environ.get("DATA_DIR") or (ROOT / ".local"))
    database_url = (os.environ.get("DATABASE_URL") or "").strip()
    is_pg = database_url.startswith(("postgresql://", "postgresql+", "postgres://"))
    try:
        max_runs = max(1, min(32, int(os.environ.get("MAX_CONCURRENT_RUNS", "4"))))
    except ValueError:
        max_runs = 4
    try:
        max_per_env = max(1, min(16, int(os.environ.get("MAX_CONCURRENT_RUNS_PER_ENV", "2"))))
    except ValueError:
        max_per_env = 2
    try:
        lease_seconds = max(30, min(3600, int(os.environ.get("WORKER_LEASE_SECONDS", "180"))))
    except ValueError:
        lease_seconds = 180
    raw_worker_mode = (os.environ.get("WORKER_MODE") or "").strip().lower()
    worker_mode = raw_worker_mode if raw_worker_mode in {"inline", "external"} else ("external" if is_pg else "inline")
    try:
        session_ttl = max(1, min(24 * 30, int(os.environ.get("SESSION_TTL_HOURS", "168"))))
    except ValueError:
        session_ttl = 168
    return Settings(
        root_dir=ROOT,
        data_dir=data_dir,
        database_url=database_url,
        cors_origins=_parse_origins(os.environ.get("CORS_ORIGINS")),
        platform_secret_key=os.environ.get("PLATFORM_SECRET_KEY", "").strip(),
        local_cli_enabled=_parse_bool(os.environ.get("LOCAL_CLI_ENABLED"), default=not is_pg),
        max_concurrent_runs=max_runs,
        max_concurrent_runs_per_env=max_per_env,
        worker_mode=worker_mode,
        worker_lease_seconds=lease_seconds,
        allure_command=os.environ.get("ALLURE_COMMAND", "").strip(),
        auth_required=_parse_bool(os.environ.get("AUTH_REQUIRED"), default=is_pg),
        session_ttl_hours=session_ttl,
        cookie_secure=_parse_bool(os.environ.get("COOKIE_SECURE"), default=False),
        bootstrap_admin_username=os.environ.get("ADMIN_USERNAME", "").strip(),
        bootstrap_admin_password=os.environ.get("ADMIN_PASSWORD", "").strip(),
        bootstrap_admin_email=os.environ.get("ADMIN_EMAIL", "").strip(),
    )
