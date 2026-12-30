"""Dual-dialect SQLAlchemy 2.0 engine & compatibility connection (PostgreSQL + SQLite)."""
from __future__ import annotations

import re
import threading
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.pool import NullPool

from .models import metadata

_ENGINE_LOCK = threading.Lock()
_ENGINES: dict[str, Engine] = {}
_BEGIN_RE = re.compile(r"^\s*BEGIN(?:\s+(?:IMMEDIATE|DEFERRED|EXCLUSIVE))?\s*;?\s*$", re.IGNORECASE)
_SAVEPOINT_RE = re.compile(
    r"^\s*(?:SAVEPOINT|ROLLBACK\s+TO(?:\s+SAVEPOINT)?|RELEASE(?:\s+SAVEPOINT)?)\s+[A-Za-z_][A-Za-z0-9_]*\s*;?\s*$",
    re.IGNORECASE,
)


def normalize_database_url(database_url: str | None = None, sqlite_path: Path | None = None) -> str:
    url = (database_url or "").strip()
    if url:
        if url.startswith("postgres://"):
            return "postgresql+psycopg://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):
            return "postgresql+psycopg://" + url[len("postgresql://"):]
        return url
    if sqlite_path is None:
        raise ValueError("Either database_url or sqlite_path must be provided")
    resolved = Path(sqlite_path).resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{resolved}"


def get_engine(database_url: str | None = None, sqlite_path: Path | None = None) -> Engine:
    url = normalize_database_url(database_url, sqlite_path)
    with _ENGINE_LOCK:
        engine = _ENGINES.get(url)
        if engine is not None:
            return engine
        if url.startswith("sqlite:///"):
            # NullPool avoids holding file locks open across temp dirs in tests while remaining fast locally.
            engine = create_engine(url, poolclass=NullPool, connect_args={"timeout": 30})

            @event.listens_for(engine, "connect")
            def _on_sqlite_connect(dbapi_connection, _record):
                # Disable pysqlite implicit transactions so SQLAlchemy emits exact BEGIN / BEGIN IMMEDIATE.
                dbapi_connection.isolation_level = None
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA busy_timeout = 30000")
                cursor.close()

            @event.listens_for(engine, "begin")
            def _on_sqlite_begin(conn):
                mode = conn.info.pop("sqlite_begin_mode", "BEGIN")
                conn.exec_driver_sql(mode)
        else:
            engine = create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=20)
        _ENGINES[url] = engine
        return engine


def _translate_qmarks(sql: str) -> tuple[str, int]:
    """Convert positional `?` placeholders to SQLAlchemy `:p0, :p1, ...`, ignoring string literals."""
    out: list[str] = []
    count = 0
    in_single = False
    in_double = False
    i = 0
    length = len(sql)
    while i < length:
        ch = sql[i]
        if ch == "'" and not in_double:
            out.append(ch)
            if in_single and i + 1 < length and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            out.append(ch)
            if in_double and i + 1 < length and sql[i + 1] == '"':
                out.append('"')
                i += 2
                continue
            in_double = not in_double
        elif ch == "?" and not in_single and not in_double:
            out.append(f":p{count}")
            count += 1
        else:
            out.append(ch)
        i += 1
    return "".join(out), count


def contains_pattern(query: str) -> str:
    """Escape LIKE wildcards for portable case-insensitive substring matching."""
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class CompatRow:
    """Row adapter matching sqlite3.Row: column/index lookup, dict(row), and value iteration."""

    __slots__ = ("_keys", "_values", "_index")

    def __init__(self, keys: Sequence[str], values: Sequence[Any]):
        self._keys = tuple(keys)
        self._values = tuple(values)
        self._index = {key: idx for idx, key in enumerate(self._keys)}

    def __getitem__(self, key: str | int | slice) -> Any:
        if isinstance(key, (int, slice)):
            return self._values[key]
        return self._values[self._index[key]]

    def __iter__(self) -> Iterator[Any]:
        return iter(self._values)

    def __contains__(self, key: object) -> bool:
        return key in self._index

    def __len__(self) -> int:
        return len(self._values)

    def keys(self) -> tuple[str, ...]:
        return self._keys

    def __repr__(self) -> str:
        return f"CompatRow({dict(zip(self._keys, self._values))!r})"


class CompatCursor:
    """Cursor-like wrapper over a SQLAlchemy Result with sqlite3-compatible fetch helpers."""

    def __init__(self, result: Any):
        self._result = result
        self.rowcount = result.rowcount if result is not None else -1
        self.lastrowid = getattr(result, "lastrowid", None)
        self._keys = tuple(result.keys()) if result is not None and result.returns_rows else ()

    def _wrap(self, row: Any) -> CompatRow | None:
        if row is None:
            return None
        return CompatRow(self._keys, tuple(row))

    def fetchone(self) -> CompatRow | None:
        if self._result is None or not self._result.returns_rows:
            return None
        return self._wrap(self._result.fetchone())

    def fetchall(self) -> list[CompatRow]:
        if self._result is None or not self._result.returns_rows:
            return []
        return [CompatRow(self._keys, tuple(row)) for row in self._result.fetchall()]

    def __iter__(self) -> Iterator[CompatRow]:
        return iter(self.fetchall())


class CompatConnection:
    """SQLAlchemy-backed connection with sqlite3-compatible transaction and query API."""

    def __init__(self, engine: Engine):
        self._engine = engine
        self.dialect = engine.dialect.name
        self._sa_conn = engine.connect()
        self._closed = False

    @property
    def is_postgres(self) -> bool:
        return self.dialect == "postgresql"

    @property
    def is_sqlite(self) -> bool:
        return self.dialect == "sqlite"

    def __enter__(self) -> CompatConnection:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        try:
            if exc_type is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.close()

    def commit(self) -> None:
        if not self._closed and self._sa_conn.in_transaction():
            self._sa_conn.commit()

    def rollback(self) -> None:
        if not self._closed and self._sa_conn.in_transaction():
            self._sa_conn.rollback()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._sa_conn.close()

    def execute(self, statement: Any, params: Sequence[Any] | Mapping[str, Any] | None = None) -> CompatCursor:
        if not isinstance(statement, str):
            result = self._sa_conn.execute(statement, params or {})
            return CompatCursor(result)

        if _BEGIN_RE.match(statement):
            if not self._sa_conn.in_transaction():
                if self.is_sqlite and "IMMEDIATE" in statement.upper():
                    self._sa_conn.info["sqlite_begin_mode"] = "BEGIN IMMEDIATE"
                self._sa_conn.begin()
            return CompatCursor(None)

        if _SAVEPOINT_RE.match(statement):
            if not self._sa_conn.in_transaction():
                self._sa_conn.begin()
            self._sa_conn.exec_driver_sql(statement)
            return CompatCursor(None)

        if params is None:
            result = self._sa_conn.execute(text(statement))
        elif isinstance(params, Mapping):
            result = self._sa_conn.execute(text(statement), dict(params))
        else:
            translated, count = _translate_qmarks(statement)
            values = tuple(params)
            if count != len(values):
                raise ValueError(f"Expected {count} SQL parameters, got {len(values)}")
            bound = {f"p{i}": value for i, value in enumerate(values)}
            result = self._sa_conn.execute(text(translated), bound)
        return CompatCursor(result)

    def executemany(self, statement: str, seq_of_params: Iterable[Sequence[Any] | Mapping[str, Any]]) -> CompatCursor:
        rows = list(seq_of_params)
        if not rows:
            return CompatCursor(None)
        if isinstance(rows[0], Mapping):
            result = self._sa_conn.execute(text(statement), [dict(item) for item in rows])
            return CompatCursor(result)
        translated, count = _translate_qmarks(statement)
        bound = []
        for item in rows:
            values = tuple(item)
            if count != len(values):
                raise ValueError(f"Expected {count} SQL parameters, got {len(values)}")
            bound.append({f"p{i}": value for i, value in enumerate(values)})
        result = self._sa_conn.execute(text(translated), bound)
        return CompatCursor(result)

    def executescript(self, script: str) -> None:
        if self.is_sqlite:
            # Flush any pending SQLAlchemy transaction before running DDL script on SQLite.
            if self._sa_conn.in_transaction():
                self._sa_conn.commit()
            raw = self._sa_conn.connection.driver_connection
            raw.executescript(script)
            return
        for chunk in script.split(";"):
            stmt = chunk.strip()
            if stmt:
                self._sa_conn.exec_driver_sql(stmt)

    def iterdump(self) -> Iterator[str]:
        if not self.is_sqlite:
            raise NotImplementedError("iterdump is only supported on SQLite connections")
        return self._sa_conn.connection.driver_connection.iterdump()

    @property
    def for_update(self) -> str:
        return " FOR UPDATE" if self.is_postgres else ""


def open_connection(database_url: str | None = None, sqlite_path: Path | None = None) -> CompatConnection:
    return CompatConnection(get_engine(database_url=database_url, sqlite_path=sqlite_path))


def ensure_schema(engine: Engine) -> None:
    """Create all declared tables and backfill legacy columns idempotently."""
    metadata.create_all(engine)

    # Backfill optional columns that may be absent in pre-existing legacy SQLite databases.
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    additive_columns: dict[str, dict[str, str]] = {
        "projects": {
            "business_line": "TEXT NOT NULL DEFAULT ''",
            "color": "TEXT NOT NULL DEFAULT '#1d4ed8'",
            "archived_at": "TEXT",
        },
        "flows": {
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
            "description": "TEXT NOT NULL DEFAULT ''",
        },
        "runs": {
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
            "created_by": "TEXT",
            "name": "TEXT NOT NULL DEFAULT '接口回归计划'",
            "kind": "TEXT NOT NULL DEFAULT 'cases'",
            "skipped_count": "INTEGER NOT NULL DEFAULT 0",
            "allure_status": "TEXT NOT NULL DEFAULT 'pending'",
            "allure_error": "TEXT",
            "context_json": "TEXT",
        },
        "case_drafts": {
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
            "position": "INTEGER NOT NULL DEFAULT 0",
            "steps_json": "TEXT",
            "assertions_json": "TEXT NOT NULL DEFAULT '[]'",
            "endpoint_ids_json": "TEXT",
        },
        "cases": {
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
            "priority": "TEXT NOT NULL DEFAULT 'medium' CHECK (priority IN ('important', 'high', 'medium', 'low'))",
            "path_values_json": "TEXT NOT NULL DEFAULT '{}'",
            "auth_override": "TEXT",
            "request_definition_json": "TEXT",
            "steps_json": "TEXT",
            "assertions_json": "TEXT NOT NULL DEFAULT '[]'",
            "environment_id": "TEXT",
            "updated_at": "TEXT",
        },
        "environments": {
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
            "variables_json": "TEXT NOT NULL DEFAULT '[]'",
            "health_json": "TEXT",
            "env_tier": "TEXT NOT NULL DEFAULT 'test'",
            "updated_at": "TEXT",
        },
        "ui_runs": {
            "diagnostics_json": "TEXT NOT NULL DEFAULT '{}'",
        },
        "specs": {
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
            "source_format": "TEXT",
            "source_url": "TEXT",
            "raw_document": "BYTEA" if engine.dialect.name == "postgresql" else "BLOB",
            "content_sha256": "TEXT",
            "content_size": "INTEGER",
        },
        "endpoints": {
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
            "raw_definition_json": "TEXT",
        },
        "datasets": {
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
        },
        "suites": {
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
            "setup_recipe_id": "TEXT",
            "teardown_recipe_id": "TEXT",
        },
        "test_plans": {
            "setup_recipe_id": "TEXT",
            "teardown_recipe_id": "TEXT",
        },
        "agent_tasks": {
            "project_id": "TEXT NOT NULL DEFAULT 'default'",
            "created_by": "TEXT",
            "request_hash": "TEXT",
            "worker_pid": "INTEGER",
        },
    }

    with engine.begin() as conn:
        for table_name, columns in additive_columns.items():
            if table_name not in existing_tables:
                continue
            present = {col["name"] for col in inspector.get_columns(table_name)}
            for col_name, col_ddl in columns.items():
                if col_name not in present:
                    conn.exec_driver_sql(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}")
        if "environments" in existing_tables:
            conn.exec_driver_sql("DROP INDEX IF EXISTS active_environment")
            conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS active_environment_by_project "
                "ON environments(project_id, is_active) WHERE is_active = 1"
            )
        if "suites" in existing_tables:
            conn.exec_driver_sql("DROP INDEX IF EXISTS suites_name_lower_uq")
            conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS suites_project_name_lower_uq "
                "ON suites(project_id, lower(name))"
            )
        if "cases" in existing_tables:
            conn.exec_driver_sql(
                "UPDATE cases SET priority='medium' "
                "WHERE priority IS NULL OR priority NOT IN ('important', 'high', 'medium', 'low')"
            )
