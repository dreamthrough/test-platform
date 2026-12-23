"""One-shot idempotent data migration from local SQLite (.local/agent.sqlite3) to PostgreSQL."""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from sqlalchemy import inspect, text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.db.engine import ensure_schema, get_engine, normalize_database_url
from backend.db.models import metadata

# Topological order respecting foreign key dependencies.
TABLE_ORDER = (
    "users",
    "projects",
    "project_members",
    "api_tokens",
    "specs",
    "spec_diffs",
    "endpoints",
    "spec_endpoints",
    "environments",
    "environment_secrets",
    "ai_providers",
    "project_spec_rules",
    "agent_conversations",
    "agent_memories",
    "cases",
    "case_drafts",
    "datasets",
    "data_recipes",
    "flows",
    "suites",
    "suite_cases",
    "runs",
    "healing_proposals",
    "test_plans",
    "plan_triggers",
    "job_queue",
    "agent_tasks",
    "agent_task_retries",
    "agent_task_plans",
    "agent_task_events",
)

SERIAL_TABLES = ("specs", "agent_task_events", "agent_memories")


def migrate(sqlite_path: Path, target_url: str) -> dict[str, int]:
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite file not found: {sqlite_path}")
    normalized_url = normalize_database_url(database_url=target_url)
    target_engine = get_engine(database_url=normalized_url)
    ensure_schema(target_engine)

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row
    copied: dict[str, int] = {}
    try:
        src_tables = {
            row[0]
            for row in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        target_inspector = inspect(target_engine)
        with target_engine.begin() as dst:
            for table_name in TABLE_ORDER:
                if table_name not in src_tables or table_name not in metadata.tables:
                    copied[table_name] = 0
                    continue
                target_cols = [col["name"] for col in target_inspector.get_columns(table_name)]
                src_cols = {
                    row["name"]
                    for row in src.execute(f"PRAGMA table_info({table_name})").fetchall()
                }
                common = [col for col in target_cols if col in src_cols]
                if not common:
                    copied[table_name] = 0
                    continue
                rows = src.execute(f"SELECT {', '.join(common)} FROM {table_name}").fetchall()
                if not rows:
                    copied[table_name] = 0
                    continue
                placeholders = ", ".join(f":{col}" for col in common)
                col_list = ", ".join(common)
                insert_sql = text(
                    f"INSERT INTO {table_name} ({col_list}) VALUES ({placeholders}) ON CONFLICT DO NOTHING"
                )
                payload = [{col: row[col] for col in common} for row in rows]
                result = dst.execute(insert_sql, payload)
                copied[table_name] = result.rowcount if result.rowcount and result.rowcount > 0 else len(payload)

            if target_engine.dialect.name == "postgresql":
                for table_name in SERIAL_TABLES:
                    dst.execute(
                        text(
                            f"SELECT setval(pg_get_serial_sequence('{table_name}', 'id'), "
                            f"COALESCE((SELECT MAX(id) FROM {table_name}), 1), "
                            f"(SELECT COUNT(*) > 0 FROM {table_name}))"
                        )
                    )
    finally:
        src.close()
    return copied


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate SQLite data into PostgreSQL.")
    parser.add_argument(
        "--sqlite",
        type=Path,
        default=ROOT / ".local" / "agent.sqlite3",
        help="Path to source SQLite database (default: .local/agent.sqlite3)",
    )
    parser.add_argument(
        "--target-url",
        required=True,
        help="Target PostgreSQL URL (e.g. postgresql://user:pass@localhost:5432/interface_test)",
    )
    args = parser.parse_args()
    summary = migrate(args.sqlite, args.target_url)
    for table_name, count in summary.items():
        print(f"{table_name}: {count} rows")


if __name__ == "__main__":
    main()
