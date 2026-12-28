from __future__ import annotations

import json
import re
from contextlib import closing
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .db import contains_pattern
from .project_memory import memory_intent
from .pytest_harness.assertions import _compare as compare_assertion_value
from .pytest_harness.variables import VARIABLE_NAME

SENSITIVE_PAYLOAD_MARKERS = (
    'password', 'passwd', 'token', 'secret', 'authorization',
    'api_key', 'apikey', 'cookie', 'credential', 'signature',
)


def _safe_agent_payload(value, *, depth: int = 0):
    if depth > 4:
        return '...'
    if isinstance(value, dict):
        cleaned = {}
        for k, v in list(value.items())[:25]:
            key_str = str(k)[:80]
            if any(marker in key_str.lower() for marker in SENSITIVE_PAYLOAD_MARKERS):
                cleaned[key_str] = '[已脱敏]'
            else:
                cleaned[key_str] = _safe_agent_payload(v, depth=depth + 1)
        return cleaned
    if isinstance(value, list):
        return [_safe_agent_payload(item, depth=depth + 1) for item in value[:10]]
    if isinstance(value, str):
        return value[:240]
    return value


def _diagnose_failed_assertion(assertion: dict, preview: dict) -> dict:
    a_type = str(assertion.get('type', ''))[:32]
    target = str(assertion.get('target', ''))[:120]
    operator = str(assertion.get('operator', ''))[:32]
    expected = assertion.get('expected')
    entry = {
        'type': a_type,
        'target': target,
        'operator': operator,
        'expected': _safe_agent_payload(expected),
        'message': str(assertion.get('message', ''))[:240],
    }
    if assertion.get('actual') is not None:
        entry['actual'] = _safe_agent_payload(assertion.get('actual'))
    if a_type == 'jsonpath' and target.startswith('$.') and '.' not in target[2:] and isinstance(preview, dict):
        leaf = target[2:]
        data_obj = preview.get('data')
        if isinstance(data_obj, dict) and leaf in data_obj and leaf not in preview:
            candidate_val = data_obj[leaf]
            cand_ok, cand_msg = compare_assertion_value(operator, True, candidate_val, expected)
            entry['candidatePath'] = f'$.data.{leaf}'
            entry['candidateActual'] = (
                '[已脱敏]'
                if any(marker in leaf.lower() for marker in SENSITIVE_PAYLOAD_MARKERS)
                else _safe_agent_payload(candidate_val)
            )
            entry['candidatePassed'] = cand_ok
            if not cand_ok and cand_msg:
                entry['candidateMessage'] = cand_msg[:240]
    return entry


PROJECT_PROMPT_PATH = Path(__file__).with_name('prompts') / 'project_agent.md'
MAX_PROJECT_LOOKUPS = 5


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
    type: Literal['reply', 'lookup', 'propose_run', 'search_memory', 'manage_memory', 'call_tool', 'propose_tool']
    text: str = Field(default='', max_length=6000)
    collection: Literal['cases', 'suites', 'flows', 'endpoints', 'environments', 'reports'] | None = None
    query: str = Field(default='', max_length=200)
    assetRefs: list[str] = Field(default_factory=list, max_length=100)
    environmentRefs: list[str] = Field(default_factory=list, max_length=100)
    memoryOperation: Literal['create', 'delete'] | None = None
    memoryId: str | None = Field(default=None, max_length=36)
    toolName: str = Field(default='', max_length=80)
    toolArgs: dict = Field(default_factory=dict)
    reason: str = Field(default='', max_length=400)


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
        if action.type in instruction['actions'] and (allow_lookup or action.type not in ('lookup', 'search_memory', 'call_tool')):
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
            # Latest failure summaries stay compact; explicit report lookups include sanitized request/response payloads.
            report = reports[0]
            results = matched[0][1]
            failures = [item for item in results if item.get('outcome') in ('failed', 'error')]
            case_limit, step_limit = (5, 5) if failed_only else (25, 15)
            include_payload = not failed_only
            report['results'] = [
                self.result(item, step_limit, include_payload=include_payload)
                for item in (failures or results)[:case_limit]
            ]
            report['resultCount'] = len(results)
            report['resultSummaries'] = []
            for index, item in enumerate(results[:case_limit], 1):
                summary = self.result(item, step_limit, include_payload=False)
                for key in ('steps', 'stepSummaries', 'omittedStepCount', 'omittedDiagnosticStepCount'):
                    summary.pop(key, None)
                report['resultSummaries'].append({'index': index, **summary})
            report['omittedResultCount'] = max(0, len(results) - case_limit)
            report['resultsAreFailureSubset'] = bool(failures)
            report['omittedDiagnosticResultCount'] = max(0, len(failures or results) - case_limit)
        return reports

    @classmethod
    def result(cls, item, step_limit, *, include_payload: bool = False):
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
        if field_errors := item.get('fieldErrors'):
            cleaned_errors = [
                {'field': str(err.get('field', ''))[:120], 'message': str(err.get('message', ''))[:200]}
                for err in field_errors[:10] if isinstance(err, dict)
            ]
            if cleaned_errors:
                result['fieldErrors'] = cleaned_errors
        preview = item.get('responsePreview') if isinstance(item.get('responsePreview'), dict) else {}
        if assertions := item.get('assertionResults'):
            failed_assertions = [
                _diagnose_failed_assertion(a, preview)
                for a in assertions if isinstance(a, dict) and not a.get('passed')
            ][:15]
            if failed_assertions:
                result['failedAssertions'] = failed_assertions
        if include_payload and item.get('outcome') in ('failed', 'error'):
            req = item.get('requestDetails')
            if isinstance(req, dict):
                if req.get('body') is not None:
                    result['requestBody'] = _safe_agent_payload(req['body'])
                if req.get('query'):
                    result['requestQuery'] = _safe_agent_payload(req['query'])
            if preview:
                result['responsePreview'] = _safe_agent_payload(preview)
                top_keys = [str(k)[:60] for k in list(preview.keys())[:20]]
                structure: dict[str, list[str]] = {'keys': top_keys}
                if isinstance(preview.get('data'), dict):
                    structure['dataKeys'] = [str(k)[:60] for k in list(preview['data'].keys())[:30]]
                result['responseStructure'] = structure
        if isinstance(message := item.get('message'), str):
            variable = message.removeprefix('当前环境未配置变量：')
            if variable != message and len(variable) <= 120 and VARIABLE_NAME.fullmatch(variable):
                result['missingEnvironmentVariable'] = variable
            elif message in ('pytest 未返回结果', '执行超过 120 秒限制', '执行请求失败，请检查用例配置'):
                result['message'] = message
        if step_limit and (steps := item.get('steps')):
            failures = [step for step in steps if step.get('outcome') in ('failed', 'error')]
            result['stepCount'] = len(steps)
            result['steps'] = [cls.result(step, step_limit=0, include_payload=include_payload) for step in (failures or steps)[:step_limit]]
            result['stepSummaries'] = [
                {'index': index, **cls.result(step, step_limit=0, include_payload=False)}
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


def offline_report_analysis(connection, project_id: str, goal: str, *, project_memories: list[str] | None = None) -> dict:
    """Produce a structured local root-cause report analysis when no external LLM is configured."""
    ids = report_ids_in_text(goal)
    row = None
    if ids:
        row = connection.execute(
            'SELECT * FROM runs WHERE project_id=? AND lower(id)=lower(?)',
            (project_id, ids[0]),
        ).fetchone()
    if row is None:
        row = connection.execute(
            "SELECT * FROM runs WHERE project_id=? AND status IN ('failed', 'error') ORDER BY started_at DESC, id DESC LIMIT 1",
            (project_id,),
        ).fetchone()
    if row is None:
        row = connection.execute(
            'SELECT * FROM runs WHERE project_id=? ORDER BY started_at DESC, id DESC LIMIT 1',
            (project_id,),
        ).fetchone()
    if row is None:
        return {'answer': '当前项目暂无可分析的测试报告。请先执行用例，或在右上角「接入 AI」配置模型后再试。'}

    run_id = row['id']
    try:
        results = json.loads(row['results_json'] or '[]')
    except (TypeError, ValueError):
        results = []
    failures = [item for item in results if isinstance(item, dict) and item.get('outcome') in ('failed', 'error')]

    status_label = '通过' if row['status'] == 'passed' else '失败' if row['status'] == 'failed' else str(row['status'])
    lines = [
        f"报告 `{run_id}`（{row['name']}）执行结果：**{status_label}**（环境：{row['environment_name']}，通过 {row['pass_count']} / 共 {row['case_total']} 条，失败 {row['fail_count']} 条）。"
    ]
    if not failures:
        lines.append('本次执行未发现失败用例。如需进一步分析耗时趋势或覆盖盲区，可在右上角「接入 AI」配置模型后提问。')
        return {'answer': '\n'.join(lines), 'reportIds': [run_id]}

    suggestions: list[str] = []
    memory_candidates: list[str] = []
    offline_pending_tools: list[dict] = []
    lines.append('\n**失败原因定位：**')
    for idx, item in enumerate(failures[:8], 1):
        name = item.get('name') or item.get('path') or f'用例 {idx}'
        method = item.get('method') or ''
        path = str(item.get('path') or '').split('?', 1)[0]
        reasons: list[str] = []
        actual_status = item.get('actualStatus')
        expected_status = item.get('expectedStatus')
        if actual_status is not None and expected_status is not None and actual_status != expected_status:
            reasons.append(f'HTTP 状态码不符：实际 {actual_status}，预期 {expected_status}')
            memory_candidates.append(f'接口 {method} {path} 在「{name}」场景实际返回 HTTP {actual_status}（预期 {expected_status}），编写用例需核对状态码契约。')
            if actual_status in (401, 403):
                suggestions.append('检查测试环境中的鉴权配置（Bearer Token / 账号密码）是否有效或已过期。')
            elif actual_status >= 500:
                suggestions.append('目标服务返回 5xx 异常，请结合服务端日志排查接口本身故障。')
        actual_code = item.get('actualBusinessCode')
        expected_codes = item.get('expectedBusinessCodes') or []
        if expected_codes and (actual_code is None or str(actual_code) not in [str(c) for c in expected_codes]):
            reasons.append(f'业务码不符：实际 {actual_code if actual_code is not None else "未返回"}，预期 {" / ".join(map(str, expected_codes))}')
            memory_candidates.append(f'接口 {method} {path} 在「{name}」场景返回业务码 {actual_code}（预期 {" / ".join(map(str, expected_codes))}），需核对业务码断言。')
        if missing := item.get('missingFields'):
            reasons.append('缺少必填字段：' + '、'.join(map(str, missing[:10])))
            suggestions.append('在用例编辑器中补齐缺失的必填参数或环境变量。')
        if field_errors := item.get('fieldErrors'):
            formatted_fe = '；'.join(f"{e.get('field')}：{e.get('message')}" for e in field_errors[:5] if isinstance(e, dict))
            if formatted_fe:
                reasons.append(f'字段校验失败：{formatted_fe}')
        preview = item.get('responsePreview') if isinstance(item.get('responsePreview'), dict) else {}
        req_body = (item.get('requestDetails') or {}).get('body') if isinstance(item.get('requestDetails'), dict) else None
        case_id_for_item = str(item.get('id') or '').strip()
        assertion_fixes: dict[str, str] = {}
        for assertion in item.get('assertionResults') or []:
            if not isinstance(assertion, dict) or assertion.get('passed'):
                continue
            diag = _diagnose_failed_assertion(assertion, preview)
            a_type = diag['type']
            target = diag['target']
            msg = diag['message'] or '断言未通过'
            reasons.append(f'自定义断言失败 [{a_type}] `{target}`：{msg}')
            if 'candidatePath' in diag:
                cand_path = diag['candidatePath']
                cand_actual = diag.get('candidateActual')
                leaf = target[2:]
                req_val = req_body.get(leaf) if isinstance(req_body, dict) and leaf in req_body else None
                memory_candidates.insert(
                    0,
                    f'接口 {method} {path} 响应业务字段位于 $.data.* 下（如 {cand_path}），非根路径 {target}，编写 JSONPath 断言时应使用 $.data.<字段名>。',
                )
                if diag.get('candidatePassed'):
                    assertion_fixes[target] = cand_path
                    suggestions.append(
                        f'用例「{name}」中的断言路径 `{target}` 在响应顶层不存在；实际字段位于 `{cand_path}`（值为 `{cand_actual}`，已满足当前断言规则），仅需将断言路径改为 `{cand_path}`。'
                    )
                else:
                    req_hint = f'（请求体中传入的 `{leaf}` 也是 `{req_val}`）' if req_val is not None else ''
                    suggestions.append(
                        f'用例「{name}」中的断言 `{target}` 同时存在路径与值两处问题：字段位于 `{cand_path}`，且实际返回值为 `{cand_actual}`{req_hint}，与预期 `{diag.get("expected")}` 不符；需将断言路径改为 `{cand_path}`，并同步修改请求体参数或断言预期值。'
                    )
        if assertion_fixes and case_id_for_item:
            case_row = connection.execute(
                'SELECT assertions_json FROM cases WHERE id=? AND project_id=?',
                (case_id_for_item, project_id),
            ).fetchone()
            if case_row:
                orig_assertions = json.loads(case_row['assertions_json'] or '[]')
                patched_assertions = []
                changed_pairs = []
                for a in orig_assertions:
                    if isinstance(a, dict) and a.get('type') == 'jsonpath':
                        cur_target = str(a.get('target') or a.get('path') or '')
                        if cur_target in assertion_fixes:
                            new_target = assertion_fixes[cur_target]
                            patched_assertions.append({**{k: v for k, v in a.items() if k != 'path'}, 'target': new_target})
                            changed_pairs.append(f'{cur_target} → {new_target}')
                            continue
                    patched_assertions.append(a)
                if changed_pairs:
                    offline_pending_tools.append({
                        'id': f'fix-{case_id_for_item}',
                        'tool': 'case_update',
                        'risk': 'write',
                        'reason': f'修正用例「{name}」响应包裹断言路径：' + '、'.join(changed_pairs),
                        'arguments': {
                            'caseId': case_id_for_item,
                            'assertions': patched_assertions,
                        },
                        'changedFields': ['assertions'],
                    })
        if not reasons:
            steps = [s for s in (item.get('steps') or []) if isinstance(s, dict) and s.get('outcome') in ('failed', 'error')]
            if steps:
                first_step = steps[0]
                reasons.append(f"失败步骤「{first_step.get('name', '步骤')}」：{first_step.get('message') or '执行未通过'}")
            elif item.get('message'):
                reasons.append(str(item['message']))
            else:
                reasons.append('执行未通过，请查看报告详情中的请求与响应数据')
        lines.append(f'{idx}. **{name}**（`{method} {path}`）\n   - ' + '\n   - '.join(reasons))

    if not suggestions:
        suggestions.append('核对用例预期状态码、业务码与自定义断言规则是否与接口实际返回结构一致，修正后在报告页点击「重新执行」验证。')
    lines.append('\n**修复建议：**')
    for tip in dict.fromkeys(suggestions):
        lines.append(f'- {tip}')
    if project_memories:
        matched_memories = [
            m for m in project_memories
            if any(k in m for k in ('$.data', '断言', '错误码', '去重'))
            or any((item.get('path') or '') in m for item in failures if item.get('path'))
        ]
        if matched_memories:
            lines.append('\n**参考项目记忆：**')
            for note in matched_memories[:3]:
                lines.append(f'- {note}')
    lines.append('\n（以上为本地结构化规则诊断；如需更深入的 AI 归因分析，可在右上角「接入 AI」配置模型。）')
    reply: dict = {'answer': '\n'.join(lines), 'reportIds': [run_id]}
    if memory_candidates:
        reply['memorySuggestion'] = memory_candidates[0][:300]
    if offline_pending_tools:
        reply['pendingToolCalls'] = offline_pending_tools
    return reply


def _derive_memory_suggestion(answer: str, report_ids: list[str]) -> str | None:
    if not report_ids or not answer:
        return None
    if '$.data.' in answer:
        return '本项目接口响应业务字段位于 $.data.* 下（非根路径），编写 JSONPath 断言时应使用 $.data.<字段名>。'
    for line in answer.splitlines():
        cleaned = re.sub(r'^[\s\-*•\d.、]+', '', line).strip()
        if any(k in cleaned for k in ('建议', '应改为', '应使用', '需要', '改为')) and 12 <= len(cleaned) <= 240:
            return cleaned
    return None


def chat_with_project(
    message,
    history,
    attachment,
    project,
    ask,
    *,
    project_memory,
    memory_scope='local-api',
    allow_run=False,
    project_memories: list[str] | None = None,
    project_id: str = 'default',
    user_id: str = 'agent',
):
    from .agent_tools import ToolContext, ToolError, export_tools, get_tool, invoke_tool

    intent = memory_intent(message)
    read_tools = export_tools('generic', risk='read')
    write_tools = [t for t in export_tools('generic', risk='write') if t['name'] == 'case_update']
    tool_trace: list[dict] = []
    pending_tool_calls: list[dict] = []
    instruction = {
        'instructions': load_project_prompt(),
        'actions': {
            'reply': {'type': 'reply', 'text': '答复正文'},
            'lookup': {'type': 'lookup', 'collection': list(CATALOG) + ['reports'], 'query': '名称片段、报告 ID、状态或空字符串'},
            'propose_run': {'type': 'propose_run', 'text': '说明候选或请用户手动选择',
                            'assetRefs': ['项目数据提供的用例或套件 ref'], 'environmentRefs': ['项目数据提供的环境 id']},
            'search_memory': {'type': 'search_memory', 'query': '简短关键词；空字符串列出最近的记忆'},
            'call_tool': {'type': 'call_tool', 'toolName': '只读工具名（见 availableTools）', 'toolArgs': {}},
            'propose_tool': {'type': 'propose_tool', 'toolName': 'case_update', 'toolArgs': {}, 'reason': '说明修改原因与影响', 'text': '向用户解释分析结论与待确认修改'},
        },
        'availableTools': {
            'read': [{'name': t['name'], 'description': t['description'], 'parameters': t['parameters']} for t in read_tools],
            'confirmWrite': [{'name': t['name'], 'description': t['description'], 'parameters': t['parameters']} for t in write_tools],
        },
        'currentProject': project.snapshot(),
        'history': [item.model_dump() for item in history],
        'message': message,
        'lookupResults': [],
        'toolResults': [],
        'memoryResults': [],
    }
    if project_memories:
        instruction['projectMemories'] = [str(m)[:500] for m in project_memories[:20] if str(m).strip()]
    try:
        from .routers.docs import load_project_docs_summary
        from .runtime import rt as _rt
        from .services.knowledge import search_doc_chunks
        with _rt.db() as _conn:
            doc_chunks = search_doc_chunks(_conn, project_id, goal, limit=5) if goal else []
            doc_summaries = load_project_docs_summary(_conn, project_id, limit=6)
        if doc_chunks:
            instruction['projectDocChunks'] = doc_chunks
        if doc_summaries:
            instruction['projectDocs'] = doc_summaries
    except Exception:
        pass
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
        if action.type == 'call_tool':
            tname = action.toolName.strip()
            spec = get_tool(tname)
            if not spec or spec.risk != 'read':
                tool_trace.append({'tool': tname or 'unknown', 'ok': False, 'summary': '仅允许自动执行只读工具'})
                instruction['toolResults'].append({'tool': tname, 'error': 'only_read_tools_allowed'})
                continue
            try:
                res = invoke_tool(tname, action.toolArgs, ToolContext(project_id=project_id, user_id=user_id))
                tool_trace.append({'tool': tname, 'ok': True, 'summary': f'已调用 {tname}'})
                instruction['toolResults'].append({'tool': tname, 'result': res})
            except ToolError as exc:
                tool_trace.append({'tool': tname, 'ok': False, 'summary': exc.message[:120]})
                instruction['toolResults'].append({'tool': tname, 'error': exc.message})
            continue
        if action.type == 'propose_tool':
            tname = action.toolName.strip()
            spec = get_tool(tname)
            if spec and spec.name == 'case_update':
                changed_fields = sorted(k for k in (action.toolArgs or {}).keys() if k != 'caseId')
                pending_tool_calls.append({
                    'id': f'prop-{len(pending_tool_calls) + 1}-{tname}',
                    'tool': tname,
                    'risk': spec.risk,
                    'reason': action.reason.strip() or f'建议应用 {tname} 修改',
                    'arguments': action.toolArgs or {},
                    'changedFields': changed_fields,
                })
                tool_trace.append({'tool': tname, 'ok': True, 'summary': f'已生成待确认修改（{", ".join(changed_fields) or "参数"}）'})
            answer_text = action.text.strip() or action.reason.strip() or '已生成待确认的工具修改建议，请核对后点击确认应用。'
            return {
                **agent_reply(project, answer_text),
                **({'toolTrace': tool_trace} if tool_trace else {}),
                **({'pendingToolCalls': pending_tool_calls} if pending_tool_calls else {}),
            }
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
            return {
                **agent_reply(project, action.text.strip()),
                **({'toolTrace': tool_trace} if tool_trace else {}),
                **({'pendingToolCalls': pending_tool_calls} if pending_tool_calls else {}),
            }
        if action.type == 'propose_run':
            proposal = project.validate_run(action.assetRefs, action.environmentRefs)
            answer = action.text.strip() or '请核对测试范围。'
            if not proposal['candidateKeys']:
                answer = '当前没有匹配的执行项，可以手动选择已有套件或用例。'
            return {
                **agent_reply(project, answer),
                'run': proposal,
                **({'toolTrace': tool_trace} if tool_trace else {}),
            }
        break
    raise ValueError('模型未完成项目查询，请缩小问题范围后重试')


def agent_reply(project, answer):
    report_ids = project.report_ids_in(answer)
    suggestion = _derive_memory_suggestion(answer, report_ids)
    return {
        'answer': answer,
        **({'reportIds': report_ids} if report_ids else {}),
        **({'memorySuggestion': suggestion} if suggestion else {}),
    }
