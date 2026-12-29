"""SQLAlchemy Core schema definitions shared by PostgreSQL (Alembic) and SQLite."""
from __future__ import annotations

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    Text,
    func,
)

metadata = MetaData()

users = Table(
    "users",
    metadata,
    Column("id", Text, primary_key=True),
    Column("username", Text, nullable=False),
    Column("email", Text, nullable=True),
    Column("display_name", Text, nullable=False),
    Column("password_hash", Text, nullable=False),
    Column("role", Text, nullable=False, server_default="member"),
    Column("is_active", Integer, nullable=False, server_default="1"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("users_username_lower_uq", func.lower(users.c.username), unique=True)
Index(
    "users_email_lower_uq",
    func.lower(users.c.email),
    unique=True,
    sqlite_where=users.c.email.is_not(None),
    postgresql_where=users.c.email.is_not(None),
)

projects = Table(
    "projects",
    metadata,
    Column("id", Text, primary_key=True),
    Column("slug", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("description", Text, nullable=False, server_default=""),
    Column("business_line", Text, nullable=False, server_default=""),
    Column("color", Text, nullable=False, server_default="#1d4ed8"),
    Column("archived_at", Text, nullable=True),
    Column("created_by", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("projects_slug_lower_uq", func.lower(projects.c.slug), unique=True)

project_members = Table(
    "project_members",
    metadata,
    Column("project_id", Text, ForeignKey("projects.id"), primary_key=True),
    Column("user_id", Text, ForeignKey("users.id"), primary_key=True),
    Column("role", Text, nullable=False, server_default="qa"),
    Column("created_at", Text, nullable=False),
)
Index("project_members_by_user", project_members.c.user_id)

api_tokens = Table(
    "api_tokens",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, ForeignKey("projects.id"), nullable=False),
    Column("user_id", Text, nullable=True),
    Column("name", Text, nullable=False),
    Column("token_prefix", Text, nullable=False),
    Column("token_hash", Text, unique=True, nullable=False),
    Column("scopes_json", Text, nullable=False, server_default='["read","run"]'),
    Column("expires_at", Text, nullable=True),
    Column("last_used_at", Text, nullable=True),
    Column("revoked_at", Text, nullable=True),
    Column("created_at", Text, nullable=False),
)
Index("api_tokens_by_project", api_tokens.c.project_id)

specs = Table(
    "specs",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("title", Text, nullable=False),
    Column("source_label", Text, nullable=False),
    Column("source_type", Text, nullable=False),
    Column("imported_at", Text, nullable=False),
    Column("raw_json", Text, nullable=False),
    Column("source_format", Text, nullable=True),
    Column("source_url", Text, nullable=True),
    Column("raw_document", LargeBinary, nullable=True),
    Column("content_sha256", Text, nullable=True),
    Column("content_size", Integer, nullable=True),
)

endpoints = Table(
    "endpoints",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("spec_id", Integer, nullable=False),
    Column("method", Text, nullable=False),
    Column("path", Text, nullable=False),
    Column("summary", Text, nullable=False),
    Column("operation_id", Text, nullable=True),
    Column("tags_json", Text, nullable=False),
    Column("security_json", Text, nullable=False),
    Column("params_json", Text, nullable=False),
    Column("body_json", Text, nullable=True),
    Column("responses_json", Text, nullable=False),
    Column("raw_definition_json", Text, nullable=True),
)

spec_endpoints = Table(
    "spec_endpoints",
    metadata,
    Column("spec_id", Integer, primary_key=True),
    Column("endpoint_id", Text, primary_key=True),
)

environments = Table(
    "environments",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("name", Text, nullable=False),
    Column("base_url", Text, nullable=False, server_default=""),
    Column("auth_type", Text, nullable=False, server_default="bearer"),
    Column("is_active", Integer, nullable=False, server_default="0"),
    Column("variables_json", Text, nullable=False, server_default="[]"),
    Column("health_json", Text, nullable=True),
    Column("env_tier", Text, nullable=False, server_default="test"),
    Column("updated_at", Text, nullable=True),
)
Index(
    "active_environment_by_project",
    environments.c.project_id,
    environments.c.is_active,
    unique=True,
    sqlite_where=environments.c.is_active == 1,
    postgresql_where=environments.c.is_active == 1,
)

cases = Table(
    "cases",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("name", Text, nullable=False),
    Column("category", Text, nullable=False),
    Column(
        "priority",
        Text,
        CheckConstraint("priority IN ('important', 'high', 'medium', 'low')", name="ck_cases_priority"),
        nullable=False,
        server_default="medium",
    ),
    Column("endpoint_id", Text, nullable=True),
    Column("method", Text, nullable=False),
    Column("path", Text, nullable=False),
    Column("query_json", Text, nullable=False),
    Column("path_values_json", Text, nullable=False, server_default="{}"),
    Column("headers_json", Text, nullable=False),
    Column("body_json", Text, nullable=True),
    Column("expected_status", Integer, nullable=False),
    Column("enabled", Integer, nullable=False, server_default="1"),
    Column("auth_override", Text, nullable=True),
    Column("request_definition_json", Text, nullable=True),
    Column("steps_json", Text, nullable=True),
    Column("assertions_json", Text, nullable=False, server_default="[]"),
    Column("environment_id", Text, ForeignKey("environments.id"), nullable=True),
    Column("updated_at", Text, nullable=True),
)

case_drafts = Table(
    "case_drafts",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("batch_id", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("category", Text, nullable=False),
    Column(
        "priority",
        Text,
        CheckConstraint("priority IN ('important', 'high', 'medium', 'low')", name="ck_cases_priority"),
        nullable=False,
        server_default="medium",
    ),
    Column("endpoint_id", Text, nullable=True),
    Column("method", Text, nullable=False),
    Column("path", Text, nullable=False),
    Column("query_json", Text, nullable=False),
    Column("path_values_json", Text, nullable=False, server_default="{}"),
    Column("headers_json", Text, nullable=False),
    Column("body_json", Text, nullable=True),
    Column("expected_status", Integer, nullable=False),
    Column("enabled", Integer, nullable=False, server_default="1"),
    Column("auth_override", Text, nullable=True),
    Column("request_definition_json", Text, nullable=True),
    Column("environment_id", Text, nullable=True),
    Column("status", Text, nullable=False, server_default="draft"),
    Column("run_id", Text, nullable=True),
    Column("promoted_case_id", Text, nullable=True),
    Column("failure_reason", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    Column("position", Integer, nullable=False, server_default="0"),
    Column("steps_json", Text, nullable=True),
    Column("assertions_json", Text, nullable=False, server_default="[]"),
    Column("endpoint_ids_json", Text, nullable=True),
)
Index("case_drafts_by_batch", case_drafts.c.batch_id)
Index("case_drafts_by_status", case_drafts.c.status)

datasets = Table(
    "datasets",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("name", Text, nullable=False),
    Column("source", Text, nullable=False),
    Column("rows_json", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)

flows = Table(
    "flows",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("name", Text, nullable=False),
    Column("description", Text, nullable=False, server_default=""),
    Column("endpoint_ids_json", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    Column("case_id", Text, nullable=False),
)

suites = Table(
    "suites",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("name", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("description", Text, nullable=False),
    Column("setup_recipe_id", Text, nullable=True),
    Column("teardown_recipe_id", Text, nullable=True),
    Column("updated_at", Text, nullable=False),
)
Index("suites_project_name_lower_uq", suites.c.project_id, func.lower(suites.c.name), unique=True)

suite_cases = Table(
    "suite_cases",
    metadata,
    Column("suite_id", Text, ForeignKey("suites.id"), primary_key=True),
    Column("case_id", Text, ForeignKey("cases.id"), primary_key=True),
    Column("position", Integer, nullable=False),
)
Index("suite_cases_by_case", suite_cases.c.case_id)

runs = Table(
    "runs",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("created_by", Text, nullable=True),
    Column("status", Text, nullable=False),
    Column("case_total", Integer, nullable=False),
    Column("pass_count", Integer, nullable=False, server_default="0"),
    Column("fail_count", Integer, nullable=False, server_default="0"),
    Column("skipped_count", Integer, nullable=False, server_default="0"),
    Column("environment_name", Text, nullable=False),
    Column("started_at", Text, nullable=False),
    Column("finished_at", Text, nullable=True),
    Column("results_json", Text, nullable=False, server_default="[]"),
    Column("error", Text, nullable=True),
    Column("name", Text, nullable=False, server_default="接口回归计划"),
    Column("kind", Text, nullable=False, server_default="cases"),
    Column("allure_status", Text, nullable=False, server_default="pending"),
    Column("allure_error", Text, nullable=True),
    Column("context_json", Text, nullable=True),
)

agent_tasks = Table(
    "agent_tasks",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("created_by", Text, nullable=True),
    Column("request_id", Text, unique=True, nullable=True),
    Column("request_hash", Text, nullable=True),
    Column("goal", Text, nullable=False),
    Column("intent", Text, nullable=False),
    Column("batch_id", Text, unique=True, nullable=True),
    Column("proposal_json", Text, nullable=True),
    Column("state", Text, nullable=False),
    Column("version", Integer, nullable=False, server_default="0"),
    Column("run_id", Text, unique=True, nullable=True),
    Column("approved_at", Text, nullable=True),
    Column("worker_pid", Integer, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("task_recency", agent_tasks.c.updated_at.desc())

agent_task_retries = Table(
    "agent_task_retries",
    metadata,
    Column("parent_id", Text, primary_key=True),
    Column("child_id", Text, unique=True, nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("environment_id", Text, nullable=False),
    Column("case_ids_json", Text, nullable=False),
    Column("uncertain_count", Integer, nullable=False),
)

agent_task_plans = Table(
    "agent_task_plans",
    metadata,
    Column("task_id", Text, primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("selection_json", Text, nullable=False),
    Column("fingerprint", Text, nullable=False),
    Column("preview_json", Text, nullable=False),
    Column("created_at", Text, nullable=False),
)

agent_task_events = Table(
    "agent_task_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("task_id", Text, nullable=False),
    Column("version", Integer, nullable=False),
    Column("stage", Text, nullable=False),
    Column("message", Text, nullable=False),
    Column("created_at", Text, nullable=False),
)
Index("task_events_by_task", agent_task_events.c.task_id, agent_task_events.c.id)

environment_secrets = Table(
    "environment_secrets",
    metadata,
    Column("environment_id", Text, ForeignKey("environments.id"), primary_key=True),
    Column("kind", Text, primary_key=True),
    Column("key_name", Text, primary_key=True),
    Column("ciphertext", Text, nullable=False),
    Column("updated_by", Text, nullable=True),
    Column("updated_at", Text, nullable=False),
)

ai_providers = Table(
    "ai_providers",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=True),
    Column("name", Text, nullable=False),
    Column("base_url", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("api_key_ciphertext", Text, nullable=False),
    Column("is_default", Integer, nullable=False, server_default="0"),
    Column("created_by", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("ai_providers_by_project", ai_providers.c.project_id)

project_spec_rules = Table(
    "project_spec_rules",
    metadata,
    Column("project_id", Text, primary_key=True),
    Column("rules_json", Text, nullable=False),
    Column("sections_json", Text, nullable=False),
    Column("updated_by", Text, nullable=True),
    Column("updated_at", Text, nullable=False),
)

agent_conversations = Table(
    "agent_conversations",
    metadata,
    Column("project_id", Text, primary_key=True),
    Column("user_id", Text, primary_key=True),
    Column("turns_json", Text, nullable=False, server_default="[]"),
    Column("updated_at", Text, nullable=False),
)

agent_memories = Table(
    "agent_memories",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("scope", Text, nullable=False),
    Column("memory_key", Text, nullable=False),
    Column("content", Text, nullable=False),
    Column("embedding_json", Text, nullable=False),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("agent_memories_scope_key_uq", agent_memories.c.scope, agent_memories.c.memory_key, unique=True)
Index("agent_memories_by_scope", agent_memories.c.scope)

job_queue = Table(
    "job_queue",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("environment_id", Text, nullable=False),
    Column("run_id", Text, unique=True, nullable=False),
    Column("task_id", Text, nullable=True),
    Column("batch_id", Text, nullable=True),
    Column("status", Text, nullable=False, server_default="queued"),
    Column("payload_ciphertext", Text, nullable=True),
    Column("worker_id", Text, nullable=True),
    Column("lease_expires_at", Text, nullable=True),
    Column("error", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("started_at", Text, nullable=True),
    Column("finished_at", Text, nullable=True),
)
Index("job_queue_status_created", job_queue.c.status, job_queue.c.created_at)
Index("job_queue_env_status", job_queue.c.environment_id, job_queue.c.status)

test_plans = Table(
    "test_plans",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("name", Text, nullable=False),
    Column("description", Text, nullable=False, server_default=""),
    Column("environment_id", Text, ForeignKey("environments.id"), nullable=False),
    Column("target_type", Text, nullable=False),
    Column("target_ids_json", Text, nullable=False),
    Column("cron_expr", Text, nullable=True),
    Column("timezone", Text, nullable=False, server_default="Asia/Shanghai"),
    Column("enabled", Integer, nullable=False, server_default="1"),
    Column("concurrency_policy", Text, nullable=False, server_default="skip"),
    Column("pass_rate_threshold", Integer, nullable=False, server_default="100"),
    Column("notify_channel", Text, nullable=False, server_default="none"),
    Column("notify_on", Text, nullable=False, server_default="failure"),
    Column("notify_webhook_ciphertext", Text, nullable=True),
    Column("setup_recipe_id", Text, nullable=True),
    Column("teardown_recipe_id", Text, nullable=True),
    Column("last_triggered_at", Text, nullable=True),
    Column("created_by", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("test_plans_by_project", test_plans.c.project_id)
Index("test_plans_cron_enabled", test_plans.c.enabled, test_plans.c.cron_expr)

plan_triggers = Table(
    "plan_triggers",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("plan_id", Text, ForeignKey("test_plans.id"), nullable=False),
    Column("trigger_type", Text, nullable=False),
    Column("trigger_key", Text, unique=True, nullable=True),
    Column("run_id", Text, nullable=True),
    Column("status", Text, nullable=False, server_default="triggered"),
    Column("message", Text, nullable=True),
    Column("triggered_by", Text, nullable=True),
    Column("metadata_json", Text, nullable=False, server_default="{}"),
    Column("notified_at", Text, nullable=True),
    Column("notify_error", Text, nullable=True),
    Column("created_at", Text, nullable=False),
)
Index("plan_triggers_by_plan", plan_triggers.c.plan_id, plan_triggers.c.created_at)
Index("plan_triggers_by_run", plan_triggers.c.run_id)

spec_diffs = Table(
    "spec_diffs",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("spec_id", Integer, ForeignKey("specs.id"), nullable=False),
    Column("previous_spec_id", Integer, nullable=True),
    Column("title", Text, nullable=False),
    Column("source_label", Text, nullable=False, server_default=""),
    Column("added_count", Integer, nullable=False, server_default="0"),
    Column("removed_count", Integer, nullable=False, server_default="0"),
    Column("changed_count", Integer, nullable=False, server_default="0"),
    Column("breaking_count", Integer, nullable=False, server_default="0"),
    Column("impacted_case_count", Integer, nullable=False, server_default="0"),
    Column("diff_json", Text, nullable=False),
    Column("impacted_cases_json", Text, nullable=False, server_default="[]"),
    Column("created_at", Text, nullable=False),
)
Index("spec_diffs_by_project", spec_diffs.c.project_id, spec_diffs.c.created_at)

healing_proposals = Table(
    "healing_proposals",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("run_id", Text, nullable=False),
    Column("case_id", Text, nullable=False),
    Column("case_name", Text, nullable=False),
    Column("classification", Text, nullable=False),
    Column("confidence", Text, nullable=False, server_default="medium"),
    Column("summary", Text, nullable=False),
    Column("reasoning", Text, nullable=False, server_default=""),
    Column("patch_json", Text, nullable=False),
    Column("before_json", Text, nullable=False),
    Column("after_json", Text, nullable=False),
    Column("status", Text, nullable=False, server_default="pending"),
    Column("verification_run_id", Text, nullable=True),
    Column("created_by", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("healing_proposals_by_project", healing_proposals.c.project_id, healing_proposals.c.created_at)
Index("healing_proposals_by_run", healing_proposals.c.run_id)

data_recipes = Table(
    "data_recipes",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("name", Text, nullable=False),
    Column("description", Text, nullable=False, server_default=""),
    Column("kind", Text, nullable=False),  # 'setup' | 'teardown'
    Column("environment_id", Text, nullable=True),
    Column("steps_json", Text, nullable=False, server_default="[]"),
    Column("enabled", Integer, nullable=False, server_default="1"),
    Column("created_by", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("data_recipes_by_project", data_recipes.c.project_id, data_recipes.c.kind)

project_docs = Table(
    "project_docs",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("title", Text, nullable=False),
    Column("doc_type", Text, nullable=False, server_default="prd"),  # prd | business_rule | architecture | api_note | other
    Column("source_name", Text, nullable=False, server_default=""),
    Column("content_text", Text, nullable=False, server_default=""),
    Column("summary", Text, nullable=False, server_default=""),
    Column("char_count", Integer, nullable=False, server_default="0"),
    Column("content_sha256", Text, nullable=False, server_default=""),
    Column("created_by", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("project_docs_by_project", project_docs.c.project_id, project_docs.c.updated_at)
Index("project_docs_by_hash", project_docs.c.project_id, project_docs.c.content_sha256)

llm_usage = Table(
    "llm_usage",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("model", Text, nullable=False, server_default=""),
    Column("stage", Text, nullable=False, server_default="chat"),
    Column("prompt_chars", Integer, nullable=False, server_default="0"),
    Column("completion_chars", Integer, nullable=False, server_default="0"),
    Column("est_tokens", Integer, nullable=False, server_default="0"),
    Column("latency_ms", Integer, nullable=False, server_default="0"),
    Column("ok", Integer, nullable=False, server_default="1"),
    Column("created_at", Text, nullable=False),
)
Index("llm_usage_by_project", llm_usage.c.project_id, llm_usage.c.created_at)

project_doc_chunks = Table(
    "project_doc_chunks",
    metadata,
    Column("id", Text, primary_key=True),
    Column("doc_id", Text, nullable=False),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("chunk_index", Integer, nullable=False),
    Column("heading", Text, nullable=False, server_default=""),
    Column("content_text", Text, nullable=False, server_default=""),
    Column("char_count", Integer, nullable=False, server_default="0"),
    Column("created_at", Text, nullable=False),
)
Index("project_doc_chunks_by_doc", project_doc_chunks.c.doc_id, project_doc_chunks.c.chunk_index)
Index("project_doc_chunks_by_project", project_doc_chunks.c.project_id, project_doc_chunks.c.doc_id)

defects = Table(
    "defects",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("title", Text, nullable=False),
    Column("severity", Text, nullable=False, server_default="major"),  # blocker | critical | major | minor
    Column("status", Text, nullable=False, server_default="open"),  # open | confirmed | in_progress | resolved | closed | wontfix
    Column("run_id", Text, nullable=True),
    Column("case_id", Text, nullable=True),
    Column("case_name", Text, nullable=False, server_default=""),
    Column("endpoint_path", Text, nullable=False, server_default=""),
    Column("method", Text, nullable=False, server_default=""),
    Column("environment_name", Text, nullable=False, server_default=""),
    Column("summary", Text, nullable=False, server_default=""),
    Column("evidence_json", Text, nullable=False, server_default="{}"),
    Column("verification_run_id", Text, nullable=True),
    Column("created_by", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("defects_by_project", defects.c.project_id, defects.c.status, defects.c.created_at)
Index("defects_by_run", defects.c.run_id)

ui_pages = Table(
    "ui_pages",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("name", Text, nullable=False),
    Column("url_path", Text, nullable=False, server_default="/"),
    Column("description", Text, nullable=False, server_default=""),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("ui_pages_by_project", ui_pages.c.project_id)

ui_elements = Table(
    "ui_elements",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("page_id", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("locator_type", Text, nullable=False, server_default="css"),  # css | xpath | text | role | testid
    Column("locator_value", Text, nullable=False),
    Column("fallback_locators_json", Text, nullable=False, server_default="[]"),
    Column("description", Text, nullable=False, server_default=""),
    Column("updated_at", Text, nullable=False),
)
Index("ui_elements_by_page", ui_elements.c.project_id, ui_elements.c.page_id)

ui_cases = Table(
    "ui_cases",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("name", Text, nullable=False),
    Column("description", Text, nullable=False, server_default=""),
    Column("start_url", Text, nullable=False, server_default=""),
    Column("steps_json", Text, nullable=False, server_default="[]"),
    Column("tags_json", Text, nullable=False, server_default="[]"),
    Column("enabled", Integer, nullable=False, server_default="1"),
    Column("last_status", Text, nullable=True),
    Column("last_run_id", Text, nullable=True),
    Column("created_by", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("ui_cases_by_project", ui_cases.c.project_id, ui_cases.c.updated_at)

ui_runs = Table(
    "ui_runs",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, nullable=False, server_default="default"),
    Column("case_id", Text, nullable=False),
    Column("case_name", Text, nullable=False),
    Column("environment_name", Text, nullable=False, server_default=""),
    Column("base_url", Text, nullable=False, server_default=""),
    Column("status", Text, nullable=False, server_default="queued"),  # queued | running | passed | failed | error | unavailable
    Column("step_results_json", Text, nullable=False, server_default="[]"),
    Column("diagnostics_json", Text, nullable=False, server_default="{}"),
    Column("healed_count", Integer, nullable=False, server_default="0"),
    Column("duration_ms", Integer, nullable=False, server_default="0"),
    Column("error", Text, nullable=True),
    Column("started_at", Text, nullable=False),
    Column("finished_at", Text, nullable=True),
)
Index("ui_runs_by_project", ui_runs.c.project_id, ui_runs.c.started_at)
Index("ui_runs_by_case", ui_runs.c.case_id)
