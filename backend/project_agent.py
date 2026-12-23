from __future__ import annotations

import json
import re
from contextlib import closing
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .db import contains_pattern
from .project_memory import memory_intent
from .pytest_harness.variables import VARIABLE_NAME


PROJECT_PROMPT_PATH = Path(__file__).with_name('prompts') / 'project_agent.md'
MAX_PROJECT_LOOKUPS = 2


def load_project_prompt() -> str:
    try:
        prompt = PROJECT_PROMPT_PATH.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError):
        raise ValueError('无法读取项目对话提示词，请检查 backend/prompts/project_agent.md。') from None
    if not prompt:
        raise ValueError('项目对话提示词为空，请检查 backend/prompts/project_agent.md。')
    return prompt


class AgentMessage(BaseModel):
    role: Literal['user', 'assistant']
    text: str = Field(max_length=4000)


class ModelAction(BaseModel):
    type: Literal['reply', 'lookup', 'propose_run', 'search_memory', 'manage_memory']
    text: str = Field(default='', max_length=6000)
    collection: Literal['cases', 'suites', 'flows', 'endpoints', 'environments', 'reports'] | None = None
    query: str = Field(default='', max_length=200)
    assetRefs: list[str] = Field(default_factory=list, max_length=100)
    environmentRefs: list[str] = Field(default_factory=list, max_length=100)
    memoryOperation: Literal['create', 'delete'] | None = None
    memoryId: str | None = Field(default=None, max_length=36)


LEADING_REASONING = re.compile(r'^(?:<think>.*?</think>\s*)+', re.IGNORECASE | re.DOTALL)
JSON_FENCE = re.compile(r'```(?:json\b)?\s*(\{.*?\})\s*```', re.IGNORECASE | re.DOTALL)
REPORT_ID = re.compile(r'\b[0-9a-f]{12}\b', re.IGNORECASE)
DSML_TAG = r'[｜|]DSML[｜|]\s*'
DSML_MARKER = re.compile(rf'</?{DSML_TAG}')
DSML_LOOKUP = re.compile(
    rf'<{DSML_TAG}(?P<wrapper>function_calls|calls)>\s*<{DSML_TAG}invoke\s+name="lookup">'
    rf'(?P<parameters>.*?)\\?</{DSML_TAG}invoke>\s*\\?</{DSML_TAG}(?P=wrapper)>',
    re.DOTALL,
)
DSML_PARAMETER = re.compile(
    rf'\s*<{DSML_TAG}parameter\s+name="(collection|query)"\s+string="(?:true|false)">'
    rf'(.*?)\\?</{DSML_TAG}parameter>\s*',
    re.DOTALL,
)


def report_ids_in_text(text):
    return list(dict.fromkeys(item.lower() for item in REPORT_ID.findall(text)))


def read_dsml_report_lookup(text):
    # Only accept a single, read-only report lookup with an unambiguous report ID.
    if not (lookup := DSML_LOOKUP.fullmatch(text)):
        raise ValueError('Unsupported model tool markup')
    parameters = lookup['parameters']
    pairs = DSML_PARAMETER.findall(parameters)
    arguments = dict(pairs)
    if len(pairs) != 2 or arguments.keys() != {'collection', 'query'} or DSML_PARAMETER.sub('', parameters).strip():
        raise ValueError('Invalid report lookup parameters')
    collection, query = arguments['collection'].strip(), arguments['query']
    report_ids = report_ids_in_text(query)
    if (not re.fullmatch(r'reports|\[\s*"reports"\s*\]', collection) or len(report_ids) != 1
            or DSML_MARKER.search(query)):
        raise ValueError('Invalid report lookup')
    return ModelAction(type='lookup', collection='reports', query=report_ids[0])


def read_model_action(content: str) -> ModelAction:
    text = LEADING_REASONING.sub('', content.strip()).strip()
    if not text or text.lower().startswith(('<think>', '</think>')):
        raise ValueError('Missing final answer')

    fenced = JSON_FENCE.fullmatch(text)
    if fenced or text.startswith('{') or re.match(r'^```json\b', text, flags=re.IGNORECASE):
        payload = json.loads(fenced[1] if fenced else text)
        if isinstance(payload, dict) and payload.keys() == {'answer'}:
            payload = {'type': 'reply', 'text': payload['answer']}
        action = ModelAction.model_validate(payload)
    elif DSML_MARKER.search(text):
        action = read_dsml_report_lookup(text)
    else:
        action = ModelAction(type='reply', text=text)

    if ((action.type == 'reply' and not action.text.strip()) or DSML_MARKER.search(action.text)
            or (action.type == 'lookup' and action.collection is None)):
        raise ValueError('Incomplete model action')
    return action


def read_or_recover_action(content, instruction, ask, *, allow_lookup):
    try:
        action = read_model_action(content)
        if action.type == 'propose_run' and action.type not in instruction['actions']:
            return ModelAction(type='reply', text='本轮仅查询或规划，未创建用例，也未发起测试。请补充需要查看的内容。')
        if action.type in instruction['actions'] and (allow_lookup or action.type not in ('lookup', 'search_memory')):
            return action
    except ValueError:
        pass

    # Recovery can only finish the turn with a reply, so it cannot add more queries or propose a run.
    correction = {**instruction, 'outputCorrection': True}
    content = ask(json.dumps(correction, ensure_ascii=False))
    try:
        action = read_model_action(content)
        if action.type == 'reply':
            return action
    except ValueError:
        pass
    raise ValueError('模型没有给出可读取的答复，请重试或切换模型。') from None


CATALOG = {
    'cases': """SELECT 'case:' || id AS ref, name, category, method, enabled, environment_id AS environmentId
                FROM cases WHERE project_id=? AND (lower(name) LIKE lower(?) ESCAPE '\\' OR lower(path) LIKE lower(?) ESCAPE '\\')
                ORDER BY updated_at DESC, name LIMIT ?""",
    'suites': """SELECT 'suite:' || s.id AS ref, s.name, s.kind,
                 (SELECT COUNT(*) FROM suite_cases WHERE suite_id=s.id) AS caseCount
                 FROM suites s WHERE s.project_id=? AND (lower(s.name) LIKE lower(?) ESCAPE '\\' OR lower(s.kind) LIKE lower(?) ESCAPE '\\')
                 ORDER BY s.updated_at DESC, s.name LIMIT ?""",
    'flows': """SELECT 'case:' || f.case_id AS ref, f.name, c.enabled, c.steps_json
                FROM flows f JOIN cases c ON c.id=f.case_id
                WHERE f.project_id=? AND (lower(f.name) LIKE lower(?) ESCAPE '\\' OR lower(c.name) LIKE lower(?) ESCAPE '\\')
                ORDER BY f.updated_at DESC, f.name LIMIT ?""",
    'endpoints': """SELECT id, summary AS name, method, substr(path, 1, 160) AS path
                    FROM endpoints WHERE project_id=? AND (lower(summary) LIKE lower(?) ESCAPE '\\' OR lower(path) LIKE lower(?) ESCAPE '\\')
                    ORDER BY summary, id LIMIT ?""",
    'environments': """SELECT id, name, is_active AS active, CASE WHEN base_url <> '' THEN 1 ELSE 0 END AS configured
                       FROM environments WHERE project_id=? AND (lower(name) LIKE lower(?) ESCAPE '\\' OR lower(id) LIKE lower(?) ESCAPE '\\')
                       ORDER BY is_active DESC, name LIMIT ?""",
}
TABLES = (*CATALOG, 'runs', 'case_drafts')


class ProjectData:
    def __init__(self, connect, report_summary, project_id: str = 'default'):
        self.connect = connect
        self.report_summary = report_summary
        self.project_id = project_id

    def snapshot(self):
        with closing(self.connect()) as connection:
            counts = {
                table: connection.execute(f'SELECT COUNT(*) FROM {table} WHERE project_id=?', (self.project_id,)).fetchone()[0]
                for table in TABLES
            }
            counts['enabledCases'] = connection.execute(
                'SELECT COUNT(*) FROM cases WHERE project_id=? AND enabled=1', (self.project_id,)
            ).fetchone()[0]
            latest_failed = self.reports(connection, '', 1, details=True, failed_only=True)
            return {
                'counts': counts,
                **{kind: self.catalog(connection, kind, '', size, project_id=self.project_id)
                   for kind, size in [('environments', 20), ('suites', 30), ('cases', 30), ('flows', 15)]},
                'recentReports': self.reports(connection, '', 5),
                'latestFailedReport': latest_failed[0] if latest_failed else None,
            }

    @staticmethod
    def catalog(connection, collection, query, limit=25, *, project_id: str = 'default'):
        pattern = contains_pattern(query)
        rows = []
        for row in connection.execute(CATALOG[collection], (project_id, pattern, pattern, limit)):
            item = {key: value[:160] if key == 'name' and isinstance(value, str) else value for key, value in dict(row).items()}
            if collection == 'flows':
                steps_raw = item.pop('steps_json', None)
                try:
                    steps = json.loads(steps_raw) if steps_raw else []
                except (TypeError, ValueError):
                    steps = []
                item['stepCount'] = len(steps) if isinstance(steps, list) else 0
            rows.append(item)
        return rows

    def reports(self, connection, query, limit, *, details=False, failed_only=False):
        q = query.strip().lower()
        rows = connection.execute("""
            SELECT id, status, name, kind, case_total, pass_count, fail_count, skipped_count, environment_name,
                   started_at, finished_at, results_json
            FROM runs
            WHERE project_id=? AND (? = 0 OR status IN ('failed', 'error'))
            ORDER BY CASE WHEN lower(id) = lower(?) THEN 0 ELSE 1 END, started_at DESC, id DESC
            LIMIT 200
        """, (self.project_id, 1 if failed_only else 0, query)).fetchall()
        matched = []
        for row in rows:
            raw_results = row['results_json'] or '[]'
            try:
                parsed = json.loads(raw_results)
            except (TypeError, ValueError):
                parsed = []
            first = parsed[0] if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict) else {}
            first_name = first.get('name')
            first_method = first.get('method')
            if q and not any(
                q in str(candidate or '').lower()
                for candidate in (row['id'], row['name'], first_name, row['environment_name'], row['status'])
            ):
                continue
            matched.append((row, parsed, first_name, first_method))
            if len(matched) >= limit:
                break
        reports = [self.report_summary(row, first_name, first_method) for row, _parsed, first_name, first_method in matched]
        if details and reports:
            # Return diagnostic fields only. Request data, raw responses and credentials stay local.
            report = reports[0]
            results = matched[0][1]
            failures = [item for item in results if item.get('outcome') in ('failed', 'error')]
            case_limit, step_limit = (5, 5) if failed_only else (25, 15)
            report['results'] = [self.result(item, step_limit) for item in (failures or results)[:case_limit]]
            report['resultCount'] = len(results)
            report['resultSummaries'] = []
            for index, item in enumerate(results[:case_limit], 1):
                summary = self.result(item, step_limit)
                for key in ('steps', 'stepSummaries', 'omittedStepCount', 'omittedDiagnosticStepCount'):
                    summary.pop(key, None)
                report['resultSummaries'].append({'index': index, **summary})
            report['omittedResultCount'] = max(0, len(results) - case_limit)
            report['resultsAreFailureSubset'] = bool(failures)
            report['omittedDiagnosticResultCount'] = max(0, len(failures or results) - case_limit)
        return reports

    @classmethod
    def result(cls, item, step_limit):
        result = {key: item[key] for key in ('id', 'name', 'outcome', 'method', 'expectedStatus', 'actualStatus',
                                             'expectedBusinessCodes', 'actualBusinessCode', 'durationMs', 'preflightBlocked') if key in item}
        if isinstance(path := item.get('path'), str):
            result['path'] = path.split('?', 1)[0][:160]
        if recovery := item.get('recovery'):
            # Only send compact, structured evidence. Never copy request data or exception text.
            attempts = recovery.get('attempts') or []
            result['recovery'] = {
                'outcome': recovery.get('outcome'), 'attemptCount': len(attempts),
                'changedSku': any('skuId' in attempt for attempt in attempts[1:]),
                'attempts': [{key: value for key, value in attempt.items()
                              if key in ('attempt', 'status', 'businessCode') and type(value) is int}
                             | ({'networkError': True} if attempt.get('error') else {}) for attempt in attempts[:4]],
            }
        if missing := item.get('missingFields'):
            result['missingFields'] = [field[:120] for field in missing[:20] if isinstance(field, str)]
        if isinstance(message := item.get('message'), str):
            variable = message.removeprefix('当前环境未配置变量：')
            if variable != message and len(variable) <= 120 and VARIABLE_NAME.fullmatch(variable):
                result['missingEnvironmentVariable'] = variable
            elif message in ('pytest 未返回结果', '执行超过 120 秒限制', '执行请求失败，请检查用例配置'):
                result['message'] = message
        if step_limit and (steps := item.get('steps')):
            failures = [step for step in steps if step.get('outcome') in ('failed', 'error')]
            result['stepCount'] = len(steps)
            result['steps'] = [cls.result(step, step_limit=0) for step in (failures or steps)[:step_limit]]
            result['stepSummaries'] = [
                {'index': index, **cls.result(step, step_limit=0)}
                for index, step in enumerate(steps[:step_limit], 1)
            ]
            result['omittedStepCount'] = max(0, len(steps) - step_limit)
            result['omittedDiagnosticStepCount'] = max(0, len(failures or steps) - step_limit)
        return result

    def lookup(self, collection, query):
        with closing(self.connect()) as connection:
            if collection == 'reports':
                ids = report_ids_in_text(query)
                return self.reports(connection, ids[0] if len(ids) == 1 else query, 12, details=True)
            return self.catalog(connection, collection, query, project_id=self.project_id)

    def report_ids_in(self, text):
        candidates = report_ids_in_text(text)
        if not candidates:
            return []
        placeholders = ','.join('?' for _ in candidates)
        with closing(self.connect()) as connection:
            known = {
                row[0]
                for row in connection.execute(
                    f'SELECT id FROM runs WHERE project_id=? AND id IN ({placeholders})',
                    [self.project_id, *candidates],
                )
            }
        return [candidate for candidate in candidates if candidate in known]

    def validate_run(self, asset_refs, environment_refs):
        valid_assets = []
        with closing(self.connect()) as connection:
            for ref in dict.fromkeys(asset_refs):
                kind, _, asset_id = ref.partition(':')
                if kind == 'case' and connection.execute(
                    'SELECT 1 FROM cases WHERE id=? AND project_id=? AND enabled=1', (asset_id, self.project_id)
                ).fetchone():
                    valid_assets.append(ref)
                if kind == 'suite' and connection.execute(
                    'SELECT 1 FROM suites WHERE id=? AND project_id=?', (asset_id, self.project_id)
                ).fetchone():
                    valid_assets.append(ref)
            valid_environments = [
                env_id
                for env_id in dict.fromkeys(environment_refs)
                if connection.execute(
                    'SELECT 1 FROM environments WHERE id=? AND project_id=?', (env_id, self.project_id)
                ).fetchone()
            ]
        return {'candidateKeys': valid_assets, 'environmentIds': valid_environments}


def chat_with_project(message, history, attachment, project, ask, *, project_memory, memory_scope='local-api', allow_run=False):
    intent = memory_intent(message)
    instruction = {
        'instructions': load_project_prompt(),
        'actions': {
            'reply': {'type': 'reply', 'text': '答复正文'},
            'lookup': {'type': 'lookup', 'collection': list(CATALOG) + ['reports'], 'query': '名称片段、报告 ID、状态或空字符串'},
            'propose_run': {'type': 'propose_run', 'text': '说明候选或请用户手动选择',
                            'assetRefs': ['项目数据提供的用例或套件 ref'], 'environmentRefs': ['项目数据提供的环境 id']},
            'search_memory': {'type': 'search_memory', 'query': '简短关键词；空字符串列出最近的记忆'},
        },
        'currentProject': project.snapshot(),
        'history': [item.model_dump() for item in history],
        'message': message,
        'lookupResults': [],
        'memoryResults': [],
    }
    if not allow_run:
        instruction['actions'].pop('propose_run')
    if intent:
        operation, detail = intent
        instruction['actions']['manage_memory'] = {'type': 'manage_memory', 'memoryOperation': operation}
        if operation == 'delete':
            instruction['actions']['manage_memory']['memoryId'] = '先用 search_memory 查询，原样使用返回的记忆 ID'
    if attachment:
        instruction['attachment'] = attachment
    for remaining in range(MAX_PROJECT_LOOKUPS, -1, -1):
        instruction['remainingLookups'] = remaining
        content = ask(json.dumps(instruction, ensure_ascii=False))
        action = read_or_recover_action(content, instruction, ask, allow_lookup=remaining > 0)
        if action.type == 'lookup':
            rows = project.lookup(action.collection, action.query.strip())
            instruction['lookupResults'].append({'collection': action.collection, 'query': action.query, 'items': rows})
            continue
        if action.type == 'search_memory':
            query = intent[1] if intent and intent[0] == 'delete' else action.query.strip()
            items = project_memory.search(memory_scope, query)
            instruction['memoryResults'].append({'query': query, 'items': items})
            continue
        if action.type == 'manage_memory' and intent:
            if action.memoryOperation == operation == 'create':
                return {'answer': project_memory.remember(memory_scope, detail)}
            if action.memoryOperation == operation == 'delete':
                known_ids = {item['id'] for result in instruction['memoryResults'] for item in result['items']}
                return {'answer': project_memory.forget(memory_scope, action.memoryId if action.memoryId in known_ids else None, detail)}
            return {'answer': '没有修改记忆。请明确说明要记住或忘记什么。'}
        if action.type == 'reply' and action.text.strip():
            return agent_reply(project, action.text.strip())
        if action.type == 'propose_run':
            proposal = project.validate_run(action.assetRefs, action.environmentRefs)
            answer = action.text.strip() or '请核对测试范围。'
            if not proposal['candidateKeys']:
                answer = '当前没有匹配的执行项，可以手动选择已有套件或用例。'
            return {**agent_reply(project, answer), 'run': proposal}
        break
    raise ValueError('模型未完成项目查询，请缩小问题范围后重试')


def agent_reply(project, answer):
    report_ids = project.report_ids_in(answer)
    return {'answer': answer, **({'reportIds': report_ids} if report_ids else {})}
