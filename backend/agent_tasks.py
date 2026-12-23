"""Durable task metadata. Runtime credentials and raw requests stay out of this journal."""
import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .project_memory import PRIVATE_VALUE
from .pytest_harness.variables import request_variable_names
from .pytest_harness.recovery import AUTOMATIC_RETEST_POLICY, READ_METHODS, step_recovery
from .shop_flow import output_names


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: int = Field(ge=0)
    environmentId: str
    caseId: str | None = None
    suiteId: str | None = None
    sessionRevision: str = Field(default='', max_length=64)


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: int = Field(ge=0)


class Retry(Decision):
    sessionRevision: str = Field(default='', max_length=64)


class Approval(Decision):
    reviewedRetry: bool = Field(default=False, strict=True)
    auth: dict[str, str] = Field(default_factory=dict)
    secretVariables: dict[str, str] = Field(default_factory=dict)
    settings: dict[str, int] = Field(default_factory=dict)
    sessionRevision: str = Field(default='', max_length=64)


def init(connection):
    if getattr(connection, 'is_postgres', False):
        return
    connection.executescript('''
        CREATE TABLE IF NOT EXISTS agent_tasks (
            id TEXT PRIMARY KEY, request_id TEXT UNIQUE, goal TEXT NOT NULL, intent TEXT NOT NULL,
            batch_id TEXT UNIQUE, proposal_json TEXT, state TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 0,
            run_id TEXT UNIQUE, approved_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agent_task_retries (
            parent_id TEXT PRIMARY KEY, child_id TEXT UNIQUE NOT NULL, attempt INTEGER NOT NULL,
            environment_id TEXT NOT NULL, case_ids_json TEXT NOT NULL, uncertain_count INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agent_task_plans (
            task_id TEXT NOT NULL, version INTEGER NOT NULL, selection_json TEXT NOT NULL,
            fingerprint TEXT NOT NULL, preview_json TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(task_id, version)
        );
        CREATE TABLE IF NOT EXISTS agent_task_events (
            id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, version INTEGER NOT NULL,
            stage TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS task_events_by_task ON agent_task_events(task_id, id);
        CREATE INDEX IF NOT EXISTS task_recency ON agent_tasks(updated_at DESC);
    ''')

    columns = {column[1] for column in connection.execute('PRAGMA table_info(agent_tasks)')}
    if 'request_hash' not in columns:
        connection.execute('ALTER TABLE agent_tasks ADD COLUMN request_hash TEXT')
    if 'worker_pid' not in columns:
        connection.execute('ALTER TABLE agent_tasks ADD COLUMN worker_pid INTEGER')


def checkpoint_results(directory, run_id, cases):
    if not directory or not run_id or not re.fullmatch('[0-9a-f]{12}', run_id):
        return []
    results = []
    path = directory / 'runs' / run_id / 'progress.jsonl'
    try:
        with path.open('rb') as stream:
            for case, line in zip(cases, stream):
                item = json.loads(line)
                if (not isinstance(item, dict) or item.get('id') != case['id'] or
                        item.get('outcome') not in ('passed', 'failed')):
                    break
                results.append(item)
    except (OSError, ValueError):
        pass
    return results


def recover_interrupted(conn, finalize_drafts=None, directory=None):
    """Reconcile dead workers on this local server without replaying any HTTP requests."""
    conn.execute('BEGIN IMMEDIATE')
    rows = conn.execute("""SELECT t.*, r.status AS run_status FROM agent_tasks t LEFT JOIN runs r ON t.run_id=r.id
                           WHERE t.state IN ('running','queued','approved')""").fetchall()
    for row in rows:
        if row['worker_pid']:
            try:
                os.kill(row['worker_pid'], 0)
            except ProcessLookupError:
                pass
            except PermissionError:
                continue
            else:
                continue
        run_status = row['run_status']
        if run_status in ('queued', 'running') and (stored := plan_row(conn, row)):
            cases = json.loads(stored['preview_json'])['cases']
            results = checkpoint_results(directory, row['run_id'], cases)
            if results:
                passed = sum(r['outcome'] == 'passed' for r in results)
                if len(results) == len(cases):
                    run_status = 'passed' if passed == len(cases) else 'failed'
                conn.execute('''UPDATE runs SET results_json=?,pass_count=?,fail_count=?,status=?,finished_at=?,
                                allure_status='unavailable' WHERE id=?''', (json.dumps(results), passed,
                                len(results) - passed, run_status, timestamp(), row['run_id']))
        if run_status in ('passed', 'failed', 'error'):
            state = 'error' if run_status == 'error' else 'completed'
            message = '已恢复原报告，未重新执行'
        else:
            state = 'interrupted'
            message = '执行服务中断，结果未知。请核对原运行及业务数据，未自动重试。'
            conn.execute("""UPDATE runs SET status='error', error=?, finished_at=?, allure_status='unavailable'
                            WHERE id=? AND status IN ('queued','running')""", (message, timestamp(), row['run_id']))
        if row['batch_id']:
            if finalize_drafts:
                conn.execute('SAVEPOINT finalize')
                try:
                    finalize_drafts(conn, row['batch_id'], row['run_id'], partial=state == 'interrupted')
                except Exception:
                    conn.execute('ROLLBACK TO finalize')
                conn.execute('RELEASE finalize')
            changed = conn.execute("""UPDATE case_drafts SET status='interrupted', failure_reason=?, updated_at=?
                                      WHERE batch_id=? AND status='running'""",
                                   ('执行或入库中断，请核对原报告', timestamp(), row['batch_id']))
            if changed.rowcount:
                state = 'interrupted'
                message += ' 草稿入库状态待核对。'
        event(conn, row['id'], state, message)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def safe_title(text):
    if PRIVATE_VALUE.search(text) or re.search('(?i)token|secret|test[-_ ]?key|://|[a-zA-Z0-9_-]{32,}', text):
        return '已隐藏可能包含敏感信息的内容'
    return text[:200]


def get(conn, task_id, *, for_update=False, project_id=None):
    suffix = getattr(conn, 'for_update', '') if for_update else ''
    if project_id is not None:
        row = conn.execute(f'SELECT * FROM agent_tasks WHERE id=? AND project_id=?{suffix}', (task_id, project_id)).fetchone()
    else:
        row = conn.execute(f'SELECT * FROM agent_tasks WHERE id=?{suffix}', (task_id,)).fetchone()
    if not row:
        raise HTTPException(404, '任务不存在')
    return row


def event(conn, task_id, stage, message):
    at = timestamp()
    conn.execute('UPDATE agent_tasks SET state=?, updated_at=? WHERE id=?', (stage, at, task_id))
    conn.execute('''INSERT INTO agent_task_events(task_id,version,stage,message,created_at)
                    SELECT id,version,?,?,? FROM agent_tasks WHERE id=?''', (stage, message, at, task_id))


def create(conn, goal, request_id, *, batch_id=None, proposal=None, request_hash=None, project_id='default', created_by=None):
    task_id = uuid.uuid4().hex[:16]
    at = timestamp()
    state = 'draft' if batch_id else 'selecting'
    conn.execute('''INSERT INTO agent_tasks(id,project_id,created_by,request_id,request_hash,goal,intent,batch_id,proposal_json,state,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''', (task_id, project_id, created_by, request_id, request_hash, safe_title(goal),
                    'verify_drafts' if batch_id else 'run_existing', batch_id,
                    json.dumps(proposal) if proposal else None, state, at, at))
    event(conn, task_id, state, '已保存草稿，尚未验证' if batch_id else '已匹配已有资产，等待选择范围')
    return task_id


def check_version(row, version):
    if row['version'] != version:
        raise HTTPException(409, '计划版本已变更，请刷新并核对最新计划')


def plan_row(conn, task):
    return conn.execute('SELECT * FROM agent_task_plans WHERE task_id=? AND version=?',
                        (task['id'], task['version'])).fetchone()


def save_plan(conn, row, selection, preview, fingerprint):
    version = row['version'] + 1
    conn.execute('INSERT INTO agent_task_plans VALUES(?,?,?,?,?,?)',
                 (row['id'], version, selection.model_dump_json(), fingerprint,
                  json.dumps(preview, ensure_ascii=False), timestamp()))
    conn.execute('UPDATE agent_tasks SET version=? WHERE id=?', (version, row['id']))
    event(conn, row['id'], 'ready', '已生成计划，等待确认')


def step_summary(step):
    method = step['method'].upper()
    captures = [item['name'] for item in step.get('captures') or []]
    if action := step.get('shopAction'):
        captures += output_names(action)
    inputs = sorted('[敏感变量]' if re.search('(?i)password|token|secret|key|credential|cookie', name) else name
                    for name in request_variable_names(step))
    recovery = step_recovery(step)
    result = {'method': method, 'path': step['path'].partition('?')[0][:250],
            'name': safe_title(step.get('name') or ''), 'expectedStatus': step['expectedStatus'],
            'businessCodes': step.get('expectedBusinessCodes') or [],
            'inputs': inputs, 'outputs': ['[敏感变量]' if re.search('(?i)password|token|secret|key', name) else name for name in captures],
            'write': method not in READ_METHODS}
    if recovery:
        result['recovery'] = recovery
    return result


def preview(env, cases, excluded, name, automatic_login, source, session_revision):
    url = urlsplit(env['base_url'])
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise HTTPException(422, '请先在环境管理配置有效的 Base URL')
    scope = [{'id': case['id'], 'name': safe_title(case['name']), 'flow': bool(case.get('steps')),
              'steps': [step_summary(step) for step in case.get('steps') or [case]]} for case in cases]
    plan = {'name': safe_title(name), 'environmentId': env['id'], 'environmentName': safe_title(env['name']),
            'target': url.scheme + '://' + url.netloc, 'authType': env['auth_type'],
            'cases': scope, 'excluded': excluded, 'mayLogin': isinstance(automatic_login, tuple), 'tokenRequired': automatic_login == 'token_required',
            'writeCount': sum(step['write'] for case in scope for step in case['steps'])}
    plan['automaticRetest'] = dict(AUTOMATIC_RETEST_POLICY)
    # The digest covers the resolved contracts and values, not just IDs or second-resolution timestamps.
    audit = [dict(env), cases, plan, automatic_login, source, session_revision]
    return plan, hashlib.sha256(json.dumps(audit, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def evidence(results):
    for index, case in enumerate(results, 1):
        for step_index, step in enumerate(case.get('steps') or [case], 1):
            if step.get('outcome') not in ('failed', 'error'):
                continue
            return {'caseIndex': index, 'caseName': safe_title(case.get('name') or ''),
                    'stepIndex': step_index if case.get('steps') else None,
                    'stepName': safe_title(step.get('name') or ''),
                    'skipped': sum(s.get('outcome') == 'skipped' for s in case.get('steps') or []),
                    **{k: step[k] for k in ('expectedStatus', 'actualStatus', 'expectedBusinessCodes',
                                           'actualBusinessCode', 'preflightBlocked') if k in step}}
    return None


def retry_link(conn, task_id):
    return conn.execute("""SELECT r.*, t.run_id AS parent_run FROM agent_task_retries r
                           JOIN agent_tasks t ON t.id=r.parent_id WHERE r.child_id=?""", (task_id,)).fetchone()


def retry_scope(row, plan, run, results):
    # Never infer identity from a name, report position or current suite membership.
    if row['state'] not in ('completed', 'error', 'interrupted') or run['status'] not in ('failed', 'error'):
        return [], 0
    ids = [item['id'] for item in plan['cases']]
    outcomes = {item.get('id'): item.get('outcome') for item in results}
    if len(outcomes) != len(results) or not outcomes.keys() <= set(ids):
        return [], 0
    selected = [key for key in ids if outcomes.get(key) in ('failed', 'error', None)]
    unknown = sum(outcomes.get(key) != 'failed' for key in selected)
    return selected, unknown


def copy_retry_drafts(conn, parent, ids):
    batch_id = uuid.uuid4().hex[:12]
    created = timestamp()
    copies = []
    for position, original in enumerate(ids):
        new_id = uuid.uuid4().hex[:12]
        inserted = conn.execute("""INSERT INTO case_drafts(
            id,project_id,batch_id,name,category,priority,endpoint_id,method,path,query_json,path_values_json,
            headers_json,body_json,expected_status,enabled,auth_override,request_definition_json,
            environment_id,created_at,updated_at,position,steps_json,endpoint_ids_json)
            SELECT ?,project_id,?,name,category,priority,endpoint_id,method,path,query_json,path_values_json,
            headers_json,body_json,expected_status,enabled,auth_override,request_definition_json,
            environment_id,?,?,?,steps_json,endpoint_ids_json FROM case_drafts
            WHERE id=? AND batch_id=? AND run_id=? AND status IN ('failed','interrupted')
            AND promoted_case_id IS NULL""", (new_id, batch_id, created, created, position, original,
                                                parent['batch_id'], parent['run_id']))
        if inserted.rowcount != 1:
            raise HTTPException(409, '原草稿状态已变化，请先核对草稿库')
        copies.append(new_id)
    return batch_id, copies


def create_retry(conn, parent):
    stored = plan_row(conn, parent)
    run = conn.execute('SELECT * FROM runs WHERE id=?', (parent['run_id'],)).fetchone()
    if not stored or not run:
        raise HTTPException(409, '缺少原计划或原运行，无法复测')
    plan = json.loads(stored['preview_json'])
    ids, unknown = retry_scope(parent, plan, run, json.loads(run['results_json']))
    if not ids:
        raise HTTPException(409, '未找到可复测的失败项，请核对原报告')
    batch_id = None
    if parent['batch_id']:
        batch_id, ids = copy_retry_drafts(conn, parent, ids)
    child = create(conn, parent['goal'], None, batch_id=batch_id,
                   project_id=parent['project_id'] if 'project_id' in parent else 'default',
                   created_by=parent['created_by'] if 'created_by' in parent else None)
    previous = retry_link(conn, parent['id'])
    attempt = previous['attempt'] + 1 if previous else 2
    conn.execute('INSERT INTO agent_task_retries VALUES(?,?,?,?,?,?)',
                 (parent['id'], child, attempt, plan['environmentId'], json.dumps(ids), unknown))
    event(conn, child, 'draft' if batch_id else 'selecting',
          f"来自报告 {parent['run_id']}，复测 {len(ids)} 条，其中 {unknown} 条结果待核对")
    return child, plan['environmentId']


def summary(row):
    return {'id': row['id'], 'goal': row['goal'], 'intent': row['intent'], 'batchId': row['batch_id'],
            'state': row['state'], 'version': row['version'], 'runId': row['run_id'],
            'approvedAt': row['approved_at'], 'createdAt': row['created_at'], 'updatedAt': row['updated_at']}


def detail(conn, task_id, run_summary, directory=None, *, project_id=None):
    row = get(conn, task_id, project_id=project_id)
    data = summary(row)
    if retry := retry_link(conn, task_id):
        data['retry'] = {'parentId': retry['parent_id'], 'parentRunId': retry['parent_run'],
                         'attempt': retry['attempt'], 'uncertainCount': retry['uncertain_count']}
    child = conn.execute('SELECT child_id FROM agent_task_retries WHERE parent_id=?', (task_id,)).fetchone()
    if child:
        data['nextTaskId'] = child['child_id']
    data['proposal'] = json.loads(row['proposal_json'] or 'null')
    data['events'] = [dict(r) for r in conn.execute('''SELECT version,stage,message,created_at AS at
        FROM agent_task_events WHERE task_id=? ORDER BY id''', (task_id,))]
    if plan := plan_row(conn, row):
        data['plan'] = json.loads(plan['preview_json'])
    if row['batch_id']:
        data['drafts'] = [{'name': safe_title(r['name']), 'status': r['status']} for r in conn.execute(
            'SELECT name,status FROM case_drafts WHERE batch_id=? ORDER BY position ASC, created_at ASC, id ASC', (row['batch_id'],))]
    if row['run_id']:
        run = conn.execute('SELECT * FROM runs WHERE id=?', (row['run_id'],)).fetchone()
        if run:
            data['run'] = run_summary(run)
            data['run'].pop('allureError', None)
            data['run']['environmentName'] = safe_title(run['environment_name'])
            results = json.loads(run['results_json'])
            if row['state'] == 'running' and run['status'] == 'running' and 'plan' in data:
                results = checkpoint_results(directory, row['run_id'], data['plan']['cases']) or results
            if not child and 'plan' in data:
                ids, unknown = retry_scope(row, data['plan'], run, results)
                if ids:
                    data['retryScope'] = {'count': len(ids), 'uncertainCount': unknown}
            data['failure'] = evidence(results)
            recoveries = [step['recovery'] for item in results for step in item.get('steps') or [item]
                          if step.get('recovery')]
            if recoveries:
                data['recoverySummary'] = {'total': len(recoveries),
                                           'passed': sum(r['outcome'] == 'passed' for r in recoveries)}
            data['outcomes'] = [{'name': safe_title(item.get('name') or ''), 'status': item.get('outcome')}
                                for item in results]
    return data
