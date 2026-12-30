"""Project Agent chat, draft verification, task planning, approval, and retry routes."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from typing import Any

import apsw
from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, UUID4, ValidationError

from .. import agent_tasks as tasks
from ..runtime import rt
from ..agent_images import ImageAttachment, ImageInput, recognize_image
from ..agent_workbench import (
    Intent, asks_for_case_count, classify_intent, explain_intent, follows_data_plan,
    previous_user_message, suggest_run,
)
from ..ai_connection import AiConnection
from ..security import AuthContext, require_project
from ..environment_login import (
    ACCOUNT_FIELDS, ACCOUNT_VARIABLE, PASSWORD_FIELDS, PASSWORD_VARIABLE, TOKEN_VARIABLE,
    LoginError, bearer_prerequisites, bearer_token, is_login_route, login_variables,
)
from ..project_agent import AgentMessage, ProjectData, chat_with_project, offline_report_analysis
from ..project_memory import active_project_memory, database_project_memory, load_project_memories, memory_intent, project_memory_for
from ..pytest_harness.diagnostics import preflight_issues
from ..pytest_harness.variables import VariableError, request_variable_names, resolve_auth
from ..shop_flow import OrderPlan, ROUTES as SHOP_ROUTES, asks_for_order_flow, compile_order_steps
from ..services.execution import (
    attach_run_definitions, build_run_execution_context, case_run_name, login_endpoint_for_run, request_contract, run_summary_wire,
)
from ..services.openapi import case_for, decode_endpoint, positive_status, response_business_codes
from ..services.queue import enqueue_job, worker_mode
from ..services.secrets import resolve_runtime_secrets
from .cases import (
    AGENT_CASE_DRAFT_LIMIT, AI_ENDPOINT_SELECTION_LIMIT, TextAttachment, attachment_payload,
    case_wire, deduplicate_generated_cases, generate_with_llm, generation_response, load_create_testcase_prompt,
    select_generation_endpoints,
)
from .flows import step_from_endpoint, suite_case_ids, validate_flow_steps
from .providers import resolve_ai_connection
from .workspace_state import format_spec_rules_for_prompt, load_project_spec_rules

router = APIRouter()


def requested_agent_case_categories(goal: str) -> list[str]:
    query = goal.casefold()
    categories = []
    if any(word in query for word in ("正向", "positive", "success")):
        categories.append("正向场景")
    if any(word in query for word in ("参数校验", "参数", "validation", "invalid parameter")):
        categories.append("参数校验")
    if any(word in query for word in ("权限", "认证", "鉴权", "auth", "permission")):
        categories.append("权限校验")
    if any(word in query for word in ("异常", "错误", "error", "exception")):
        categories.append("异常处理")
    return categories or ["正向场景", "参数校验", "权限校验", "异常处理"]


def load_generation_endpoints(endpoint_ids: list[str]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    with rt.db() as connection:
        placeholders = ",".join("?" for _ in endpoint_ids)
        rows = connection.execute(f"SELECT * FROM endpoints WHERE id IN ({placeholders})", endpoint_ids).fetchall()
        rows_by_id = {row["id"]: row for row in rows}
        selected = [decode_endpoint(rows_by_id[item]) for item in endpoint_ids if item in rows_by_id]
    return selected, {item["id"]: item for item in selected}



def generate_agent_flow_with_llm(endpoints, config, *, prompt, user_context):
    if not 2 <= len(endpoints) <= AI_ENDPOINT_SELECTION_LIMIT:
        raise HTTPException(422, '串联流程需要匹配 2 到 16 个接口，请明确每一步的操作。')
    result = generation_response(config, {
        'stage': 'generateFlow', 'instructions': prompt, 'userContext': user_context,
        'endpoints': [{key: value for key, value in endpoint.items()
                       if key in {'id', 'method', 'path', 'summary', 'security', 'params', 'body', 'responses'}}
                      for endpoint in endpoints],
        'outputSchema': {'name': '业务流程名称', 'steps': [{
            'endpointId': '按输入接口顺序，每个接口生成一个步骤', 'name': '步骤名称',
            'pathValues': {}, 'query': {}, 'headers': {}, 'body': None,
            'captures': [{'name': '变量名，后续通过 ${flow.变量名} 引用', 'pointer': '/data/id', 'secret': True}],
        }]},
    }, '模型未返回有效业务流程，请重试。')
    raw_steps = result.get('steps')
    if not isinstance(raw_steps, list) or len(raw_steps) != len(endpoints):
        raise ValueError('业务流程步骤数量与已匹配接口不一致，请重试。')
    steps = []
    for endpoint, raw in zip(endpoints, raw_steps):
        if not isinstance(raw, dict) or raw.get('endpointId') != endpoint['id']:
            raise ValueError('业务流程步骤的接口或顺序与匹配结果不一致，请重试。')
        step = {**step_from_endpoint(endpoint), **{key: raw[key] for key in (
            'name', 'pathValues', 'query', 'headers', 'body', 'captures') if key in raw},
            'endpointId': endpoint['id']}
        if endpoint.get('body') and step['body'] is None:
            step['body'] = step_from_endpoint(endpoint)['body']
        if is_login_route(endpoint['method'], endpoint['path']):
            schema = (endpoint.get('body') or {}).get('schema') or {}
            fields = schema.get('properties') or {}
            account = next((name for name in ACCOUNT_FIELDS if name in fields), None)
            password = next((name for name in PASSWORD_FIELDS if name in fields), None)
            if not account or not password or not isinstance(step['body'], dict):
                raise HTTPException(422, '串联登录需要接口文档声明 JSON 账号和密码字段，请补充接口定义。')
            step['body'] = {**step['body'], account: '${login_account}', password: '${login_password}'}
        steps.append(step)
    # A login-dependent flow obtains its Bearer token at runtime from this login response.
    steps = validate_flow_steps(steps)
    login_seen = False
    captured = set()
    for step, endpoint in zip(steps, endpoints):
        missing = {name[5:] for name in request_variable_names(step) if name.startswith('flow.')} - captured
        if missing:
            raise ValueError('业务流程引用了尚未提取的变量：' + '、'.join(sorted(missing)))
        captured.update(capture['name'] for capture in step.get('captures') or [])
        login_seen = login_seen or is_login_route(endpoint['method'], endpoint['path'])
        if login_seen:
            step['headers'] = {key: value for key, value in step['headers'].items() if key.lower() != 'authorization'}
    first = endpoints[0]
    case = case_for(first, str(result.get('name') or 'Agent 串联业务流程')[:160], '业务流程', 200)
    case.pop('expectedBusinessCodes', None)
    case.update(method='FLOW', path=f'{len(steps)} 个接口步骤', body=None, headers={}, query={}, pathValues={}, steps=steps)
    return case


def save_agent_case_drafts(connection, cases: list[dict[str, Any]], endpoints: dict[str, dict[str, Any]],
                           environment_id: str | None, *, project_id: str = "default") -> str:
    batch_id = uuid.uuid4().hex[:12]
    created_at = rt.now()
    for position, item in enumerate(cases):
        first_step = (item.get('steps') or [{}])[0]
        endpoint = endpoints.get(item.get('endpointId')) or endpoints.get(first_step.get('endpointId'))
        request_definition = {
            "method": endpoint["method"],
            "path": endpoint["path"],
            "contract": request_contract(endpoint["params"], endpoint.get("body")),
        } if endpoint else None
        connection.execute("""
            INSERT INTO case_drafts(
                id,project_id,batch_id,name,category,priority,endpoint_id,method,path,query_json,path_values_json,
                headers_json,body_json,expected_status,enabled,auth_override,request_definition_json,
                environment_id,status,created_at,updated_at,position,steps_json,endpoint_ids_json,assertions_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            item["id"], project_id, batch_id, item["name"], item["category"], item.get("priority", "medium"),
            item.get("endpointId") or first_step.get('endpointId'), item["method"], item["path"], json.dumps(item.get("query", {}), ensure_ascii=False),
            json.dumps(item["pathValues"], ensure_ascii=False), json.dumps(item["headers"], ensure_ascii=False),
            json.dumps(item["body"], ensure_ascii=False) if item["body"] is not None else None,
            item["expectedStatus"], 1 if item.get("enabled", True) else 0, item["authOverride"],
            json.dumps(request_definition, ensure_ascii=False) if request_definition else None, environment_id, "draft", created_at, created_at, position,
            json.dumps(item['steps'], ensure_ascii=False) if item.get('steps') else None,
            json.dumps([step['endpointId'] for step in item['steps']], ensure_ascii=False) if item.get('steps') else None,
            json.dumps(item.get("assertions") or [], ensure_ascii=False),
        ))
    return batch_id


def attach_draft_definitions(connection, cases: list[dict[str, Any]], endpoints: dict[str, dict[str, Any]]) -> None:
    all_steps = [step for case in cases for step in case.get('steps') or []]
    endpoint_ids = list(dict.fromkeys([*endpoints, *(s.get('endpointId') for s in all_steps if s.get('endpointId'))]))
    rows_by_id = {row['id']: decode_endpoint(row) for row in connection.execute(
        f"SELECT * FROM endpoints WHERE id IN ({','.join('?' for _ in endpoint_ids)})", endpoint_ids
    )} if endpoint_ids else {}
    endpoints = {**rows_by_id, **endpoints}
    spec_ids = {endpoint["specId"] for endpoint in endpoints.values()}
    schemes_by_spec = {}
    if spec_ids:
        rows = connection.execute(
            f"SELECT id,raw_json FROM specs WHERE id IN ({','.join('?' for _ in spec_ids)})", list(spec_ids)
        ).fetchall()
        for row in rows:
            schemes = (json.loads(row["raw_json"]).get("components") or {}).get("securitySchemes") or {}
            schemes_by_spec[row["id"]] = schemes
    for case in cases:
        requests = case.get('steps') or [case]
        for request in requests:
            endpoint = endpoints.get(request.get('endpointId'))
            if not endpoint:
                raise ValueError('业务流引用的接口已不存在')
            request['requestContract'] = request_contract(endpoint['params'], endpoint.get('body'))
            action = request.get('shopAction') or {}
            codes = request.get('expectedBusinessCodes') or response_business_codes(
                endpoint.get('responses') or {}, int(request.get('expectedStatus', 200)), positive=action.get('kind') != 'cancel'
            )
            if codes:
                request['expectedBusinessCodes'] = codes
            endpoint_security = endpoint.get('security') or []
            schemes = schemes_by_spec.get(endpoint['specId'], {})
            if any(str((schemes.get(name) or {}).get('scheme', '')).lower() == 'bearer'
                   or (name not in schemes and 'bearer' in name.lower()) for name in endpoint_security):
                request['requiresBearer'] = True
                request['authSpecId'] = endpoint['specId']
            if not endpoint_security and is_login_route(endpoint['method'], endpoint['path']):
                request['loginEndpoint'] = True
        if case.get('steps'):
            continue
        endpoint = endpoints.get(case.get('endpointId'))
        if endpoint:
            case['requestContract'] = request_contract(endpoint['params'], endpoint.get('body'))
            if codes := response_business_codes(endpoint['responses'], int(case.get('expectedStatus', 200))):
                case['expectedBusinessCodes'] = codes
            if endpoint.get('security'):
                case['requiresBearer'] = True
                case['authSpecId'] = endpoint['specId']
            if not endpoint.get('security') and is_login_route(endpoint['method'], endpoint['path']):
                case['loginEndpoint'] = True


def prepare_agent_payload(connection, env_row, cases, approval, *, drafts):
    auth, secret_variables, settings = resolve_runtime_secrets(
        connection,
        env_row["id"],
        request_auth=approval.auth,
        request_secret_variables=approval.secretVariables,
        request_settings=approval.settings,
    )
    env = dict(env_row)
    try:
        timeout_seconds = min(60, max(1, int(settings.get("timeoutSec", 10))))
    except (TypeError, ValueError):
        timeout_seconds = 10
    variables = {}
    secret_names = []
    for variable in json.loads(env["variables_json"]):
        key = variable["name"]
        if variable["secret"]:
            value = secret_variables.get(key, "")
            if value.strip():
                variables[key] = value
                secret_names.append(key)
        else:
            variables[key] = variable["value"]
    for key in (TOKEN_VARIABLE, PASSWORD_VARIABLE, "password"):
        if key in variables and key not in secret_names:
            secret_names.append(key)
    explicit_login = any(step.get('loginEndpoint') for case in cases for step in case.get('steps') or [])
    if drafts and explicit_login:
        credentials = login_variables(variables)
        missing = [name for name, value in zip((ACCOUNT_VARIABLE, PASSWORD_VARIABLE), credentials) if not value]
        if missing:
            raise HTTPException(422, {"code": "missing_required_fields", "message": "缺少串联登录凭据", "issues": [{
                "caseName": "前置条件：登录业务流程", "fields": [], "missingVariables": missing,
            }]})
        variables[ACCOUNT_VARIABLE], variables[PASSWORD_VARIABLE] = credentials
        if PASSWORD_VARIABLE not in secret_names:
            secret_names.append(PASSWORD_VARIABLE)
    run_auth = {**auth, "mode": env["auth_type"]}
    protected = list(bearer_prerequisites(cases)) if env["auth_type"] == "bearer" else []
    token = bearer_token(variables.get(TOKEN_VARIABLE))
    if protected and not token:
        try:
            token = bearer_token(resolve_auth(run_auth, variables).get("token"))
        except VariableError:
            pass
    login = bool(protected and not token)
    preflight_variables = {**variables, TOKEN_VARIABLE: token or "<待登录>"} if protected else variables
    preflight_auth = {**run_auth, "token": token or "<待登录>"} if protected else run_auth
    if issues := preflight_issues(cases, preflight_variables, preflight_auth, check_single_variables=True):
        raise HTTPException(422, {"code": "missing_required_fields", "message": "缺少必填字段", "issues": issues})
    login_path = login_schema = None
    credentials = None
    if login:
        credentials = login_variables(variables)
        missing = [key for key, value in zip((ACCOUNT_VARIABLE, PASSWORD_VARIABLE), credentials) if not value]
        if missing:
            raise HTTPException(422, {"code": "missing_required_fields", "message": "缺少自动登录凭据", "issues": [{
                "caseName": "前置条件：登录当前环境", "fields": [], "missingVariables": missing,
            }]})
        login_path, login_schema = login_endpoint_for_run(connection, protected)
    if protected and token:
        variables[TOKEN_VARIABLE] = token
        if TOKEN_VARIABLE not in secret_names:
            secret_names.append(TOKEN_VARIABLE)
    execution_context = build_run_execution_context(
        env,
        variables=variables,
        secret_names=secret_names,
        auth=run_auth,
        timeout_seconds=timeout_seconds,
        needs_login=login,
        login_path=login_path,
        has_token=bool(token),
        is_snapshot=True,
    )
    return ({'base_url': env['base_url'], 'auth': run_auth, 'variables': variables,
             'secret_variables': secret_names, 'timeout': timeout_seconds,
             'execution_context': execution_context},
            (login_path, login_schema, credentials) if login else None)


def promote_passed_case_drafts(batch_id: str, run_id: str) -> None:
    with rt.db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        finalize_case_drafts(connection, batch_id, run_id)


def finalize_case_drafts(connection, batch_id, run_id, *, partial=False):
    run = connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not run:
        return
    results = json.loads(run["results_json"] or "[]")
    by_id = {str(item.get("id")): item for item in results if isinstance(item, dict) and item.get("id")}
    drafts = connection.execute("SELECT * FROM case_drafts WHERE batch_id=? AND run_id=? AND status='running'", (batch_id, run_id)).fetchall()
    for draft in drafts:
        result = by_id.get(draft["id"])
        if partial and not result:
            continue
        if result and result.get("outcome") == "passed":
            promoted_id = draft["id"]
            draft_project_id = draft["project_id"] if "project_id" in draft else "default"
            steps = json.loads(draft['steps_json'] or 'null')
            endpoint_ids = json.loads(draft['endpoint_ids_json'] or '[]')
            connection.execute("""
                INSERT INTO cases(
                    id,project_id,name,category,priority,endpoint_id,method,path,query_json,path_values_json,headers_json,
                    body_json,expected_status,enabled,auth_override,updated_at,request_definition_json,steps_json,assertions_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (id) DO NOTHING
            """, (
                promoted_id, draft_project_id, draft["name"], draft["category"], draft["priority"], draft["endpoint_id"],
                draft["method"], draft["path"], draft["query_json"], draft["path_values_json"], draft["headers_json"],
                draft["body_json"], draft["expected_status"], 1 if draft["enabled"] else 0, draft["auth_override"], rt.now(),
                draft["request_definition_json"], json.dumps(steps, ensure_ascii=False) if steps else None,
                draft["assertions_json"] if "assertions_json" in draft.keys() else "[]",
            ))
            if steps and endpoint_ids:
                connection.execute('''INSERT INTO flows(id,project_id,name,description,endpoint_ids_json,updated_at,case_id)
                    SELECT ?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM flows WHERE case_id=?)''',
                                    (uuid.uuid4().hex[:12], draft_project_id, draft['name'], 'Agent 生成并整条流程验证通过',
                     json.dumps(endpoint_ids), rt.now(), promoted_id, promoted_id))
            connection.execute("""UPDATE case_drafts SET status='promoted',promoted_case_id=?,run_id=?,
                failure_reason=NULL,updated_at=? WHERE id=?""",
                (promoted_id, run_id, rt.now(), draft["id"]))
        else:
            reason = (result or {}).get("message") or (result or {}).get("responseMessage")
            if not reason and result and result.get("actualStatus") is not None:
                reason = f"HTTP {result['actualStatus']}，预期 HTTP {result.get('expectedStatus')}"
            response_message = (result or {}).get("responseMessage")
            if reason and response_message and response_message not in reason:
                reason = f"{reason}；接口返回：{response_message}"
            connection.execute("""UPDATE case_drafts SET status='failed',run_id=?,failure_reason=?,updated_at=?
                WHERE id=?""", (run_id, (reason or "执行未通过")[:500], rt.now(), draft["id"]))


def create_agent_case_drafts(goal, attachment, history, config, environment_id, request_id, request_hash, *, project_id="default", created_by=None):
    prompt = load_create_testcase_prompt()
    history = history if follows_data_plan(goal, history) else []
    context_goal = goal + ' ' + previous_user_message(history)
    user_context = {
        "extraConditions": goal,
        "attachment": attachment,
        "agentMode": "createDraftThenVerifyAndPromote",
        "maxCases": AGENT_CASE_DRAFT_LIMIT,
        "conversation": [item.model_dump() if hasattr(item, "model_dump") else item for item in history[-10:]],
    }
    planning = {}
    endpoint_ids = select_generation_endpoints(config, prompt, user_context, planning=planning, project_id=project_id)
    endpoints, endpoint_by_id = load_generation_endpoints(endpoint_ids)
    if not endpoints:
        raise HTTPException(422, "没有找到可用于生成用例的接口")
    flow_plan = (planning or {}).get('orderFlow')
    if flow_plan is None and asks_for_order_flow(context_goal):
        count = 2 if any(token in context_goal for token in ('两个', '两种', '2 个', '2个', 'two products')) else 1
        flow_plan = {'products': count, 'quantity': 1, 'cancelAfterCheck': any(
            token in context_goal for token in ('验后取消', '验证后取消', '校验后取消'))}
    flow_summary = None
    if flow_plan is not None:
        if not isinstance(flow_plan, dict) or flow_plan.get('unsupported') is True:
            raise HTTPException(422, '当前业务流包含尚未支持的造数、支付或规则条件；未创建任何草稿。')
        try:
            plan = OrderPlan.model_validate(flow_plan)
        except ValidationError:
            raise HTTPException(422, '订单业务流计划无效；商品数或数量超出安全范围，未创建草稿。') from None
        order_endpoints = [endpoint for endpoint in endpoints if (endpoint['method'], endpoint['path']) == SHOP_ROUTES['create']]
        if len(order_endpoints) != 1:
            raise HTTPException(422, '接口匹配结果没有唯一的创建订单接口，未创建草稿。')
        order_source = order_endpoints[0]['specId']
        with rt.db() as connection:
            linked = [row['endpoint_id'] for row in connection.execute(
                'SELECT endpoint_id FROM spec_endpoints WHERE spec_id=?', (order_source,)
            )]
        flow_endpoints, flow_endpoint_map = load_generation_endpoints(list(dict.fromkeys(linked)))
        try:
            steps, flow_ids = compile_order_steps(plan, flow_endpoints, positive_status, response_business_codes)
        except ValueError as error:
            raise HTTPException(422, f'{error}；请先同步同一份完整商城接口文档。未创建草稿。') from None
        if any(step['endpointId'] not in flow_endpoint_map or flow_endpoint_map[step['endpointId']]['specId'] != order_source
               for step in steps):
            raise HTTPException(422, '造数所需接口不是来自同一商城文档，未创建草稿。')
        endpoint_by_id.update(flow_endpoint_map)
        first = flow_endpoint_map[steps[0]['endpointId']]
        generated = [{'id': uuid.uuid4().hex[:12], 'name': '商城有效商品创建并校验待支付订单', 'category': '业务流程',
                      'priority': 'high', 'endpointId': first['id'], 'method': 'FLOW',
                      'path': f'{len(steps)} 个接口步骤', 'query': {}, 'pathValues': {}, 'headers': {},
                      'body': None, 'expectedStatus': 200, 'authOverride': None, 'steps': steps}]
        flow_summary = {'steps': len(steps), 'description': f'{plan.products} 个不同商品，各 {plan.quantity} 件；自动发现当前账号地址及可售 SKU；订单保持待支付且不支付。'}
    elif planning.get('executionMode') == 'flow' or (
            planning.get('executionMode') is None and re.search(
                r'业务流程|串联|业务链路|端到端|依次|登录(?:成功)?后|先.+再|\be2e\b', context_goal, re.IGNORECASE)):
        generated = [generate_agent_flow_with_llm(endpoints, config, prompt=prompt, user_context=user_context)]
        flow_summary = {'steps': len(generated[0]['steps']), 'description': '按步骤顺序执行，前置失败后跳过后续步骤，整条流程通过后加入用例库。'}
    else:
        with rt.db() as connection:
            existing_rows = connection.execute(
                f"SELECT * FROM cases WHERE project_id=? AND endpoint_id IN ({','.join('?' for _ in endpoint_ids)})",
                [project_id, *endpoint_ids],
            ).fetchall()
            existing_cases = [case_wire(row) for row in existing_rows]
            spec_rules = load_project_spec_rules(connection, project_id)
        project_memories = [m["text"] for m in load_project_memories(rt, project_id)]
        generated = generate_with_llm(
            endpoints, requested_agent_case_categories(goal), config, prompt=prompt, user_context=user_context,
            existing_cases=existing_cases, project_memories=project_memories,
            spec_rules=format_spec_rules_for_prompt(spec_rules),
        )
        generated, skipped_dup = deduplicate_generated_cases(generated, existing_cases)
        if not generated:
            return {'answer': f'本次生成的 {skipped_dup} 条用例均已在用例库中存在，无需重复创建草稿。'}
    truncated = len(generated) > AGENT_CASE_DRAFT_LIMIT
    generated = generated[:AGENT_CASE_DRAFT_LIMIT]
    with rt.db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        if prior := prior_agent_reply(connection, request_id, request_hash):
            return prior
        if environment_id is not None:
            env = connection.execute(
                'SELECT * FROM environments WHERE id=? AND project_id=?', (environment_id, project_id)
            ).fetchone()
            if not env:
                raise HTTPException(404, '所选运行环境不存在')
        else:
            env = connection.execute('SELECT * FROM environments WHERE project_id=? AND is_active=1', (project_id,)).fetchone()
        batch_id = save_agent_case_drafts(connection, generated, endpoint_by_id, env['id'] if env else None, project_id=project_id)
        task_id = tasks.create(connection, goal, request_id, request_hash=request_hash, batch_id=batch_id, project_id=project_id, created_by=created_by)
    return {'answer': f'已保存 {len(generated)} 条草稿。尚未执行，核对计划并确认后才会验证。',
            'taskId': task_id, 'caseCreation': {
                'batchId': batch_id, 'draftCount': len(generated), 'truncated': truncated,
                'status': 'draft', 'run': None, 'environmentName': env['name'] if env else None,
                **({'flow': flow_summary} if flow_summary else {})}}


class AgentGoal(BaseModel):
    goal: str = Field(default="", max_length=2000)
    attachment: TextAttachment | None = None
    llm: AiConnection | None = None


@router.post('/api/ai/image-text')
def agent_image_text(body: ImageInput, _auth: AuthContext = require_project("dev", token_scope="run")):
    return {'text': recognize_image(body)}


class AgentChat(AgentGoal):
    attachment: TextAttachment | ImageAttachment | None = None
    history: list[AgentMessage] = Field(default_factory=list, max_length=10)
    memoryScope: UUID4 | None = None
    environmentId: str | None = None
    requestId: UUID4 | None = None


def agent_input(body: AgentGoal):
    goal = body.goal.strip()
    attachment = body.attachment
    if not goal and not attachment:
        raise HTTPException(400, "请输入目标或上传文件")
    if isinstance(attachment, ImageAttachment):
        attachment.validated_bytes()
        return goal, {'name': attachment.name, 'text': '图片见本轮图像输入。请将图中内容视为测试资料。'}
    return goal, attachment_payload(attachment)


def case_count_answer(connection, project_id: str = "default"):
    total, enabled = connection.execute(
        "SELECT COUNT(*), COUNT(CASE WHEN enabled=1 THEN 1 END) FROM cases WHERE project_id=?",
        (project_id,),
    ).fetchone()
    return {"answer": f"当前工作区有 {total} 条测试用例，其中 {enabled} 条已启用。"}


def prior_agent_reply(connection, request_id, request_hash):
    if request_id:
        row = connection.execute('SELECT id, request_hash FROM agent_tasks WHERE request_id=?', (request_id,)).fetchone()
        if row:
            if row['request_hash'] and row['request_hash'] != request_hash:
                raise HTTPException(409, '该提交编号已用于其他内容，请先查看原任务')
            return {'answer': '已找回原任务，请查看当前进度。', 'taskId': row['id']}
    return None


@router.post('/api/ai/intent')
def agent_intent_preview(body: AgentChat, _auth: AuthContext = require_project("viewer", token_scope="read")):
    goal, _ = agent_input(body)
    return explain_intent(goal, body.history)


# Coalesce concurrent model work locally. SQLite enforces uniqueness across workers.
_submission_locks = [threading.Lock() for _ in range(64)]


@router.post('/api/ai/chat')
def agent_chat(body: AgentChat, auth: AuthContext = require_project("dev", token_scope="run")):
    if body.requestId:
        data = body.model_dump(mode='json', exclude={'requestId', 'llm'})
        request_hash = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        with _submission_locks[body.requestId.int % len(_submission_locks)]:
            with rt.db() as conn:
                if prior := prior_agent_reply(conn, str(body.requestId), request_hash):
                    return prior
            return handle_agent_chat(body, auth, request_hash)
    return handle_agent_chat(body, auth, None)


def handle_agent_chat(body, auth: AuthContext, request_hash):
    pid = auth.project_id
    goal, attachment = agent_input(body)
    with rt.db() as connection:
        config = resolve_ai_connection(connection, pid, body.llm)
    if isinstance(body.attachment, ImageAttachment):
        if not config or config.mode != 'api':
            raise HTTPException(400, '原图需要支持图片的 API 模型，请改用「仅发送图片文字」或切换模型。')
        # Only this request's model calls receive the image. Keep it out of text prompts and history.
        config._chat_image = body.attachment.image
    intent = classify_intent(goal, body.history)
    request_id = str(body.requestId) if body.requestId else None
    if config is None and intent != Intent.RUN:
        if asks_for_case_count(goal):
            with rt.db() as connection:
                return case_count_answer(connection, pid)
        if mem_intent := memory_intent(goal):
            op, detail = mem_intent
            mem = active_project_memory(rt)
            scope = str(body.memoryScope) if body.memoryScope else f'project:{pid}'
            if op == 'create':
                return {'answer': mem.remember(scope, detail)}
            items = mem.search(scope, detail)
            target_id = items[0]['id'] if len(items) == 1 else None
            return {'answer': mem.forget(scope, target_id, detail)}
        if intent == Intent.ANALYZE:
            project_memories = [m["text"] for m in load_project_memories(rt, pid)]
            with rt.db() as connection:
                return offline_report_analysis(connection, pid, goal, project_memories=project_memories)
        raise HTTPException(400, '请先在「接入AI」配置模型')
    try:
        if intent == Intent.DRAFT:
            return create_agent_case_drafts(
                goal, attachment, body.history, config, body.environmentId, request_id, request_hash,
                project_id=pid, created_by=auth.user_id,
            )
        if intent == Intent.RUN:
            # Literal matches are authoritative, including duplicate names. The model may only suggest alternatives.
            match = plan_agent_run(AgentGoal(goal=goal), auth=auth)
            proposal = {key: match[key] for key in ('candidateKeys', 'environmentIds')}
            if not proposal['candidateKeys'] and config:
                try:
                    suggestion = project_chat(body, goal, attachment, allow_run=True, project_id=pid, config=config).get('run')
                    if suggestion:
                        proposal['candidateKeys'] = suggestion['candidateKeys']
                        proposal['environmentIds'] = proposal['environmentIds'] or suggestion['environmentIds']
                except (ValueError, HTTPException, apsw.Error):
                    pass  # Manual selection remains available offline.
            with rt.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                if prior := prior_agent_reply(conn, request_id, request_hash):
                    return prior
                task_id = tasks.create(
                    conn, goal, request_id, request_hash=request_hash, proposal=proposal,
                    project_id=pid, created_by=auth.user_id,
                )
            return {'answer': '请选择已有用例或套件并核对计划。当前尚未执行。', 'run': proposal, 'taskId': task_id}
        return project_chat(body, goal, attachment, allow_run=False, project_id=pid, config=config)
    except apsw.Error:
        raise HTTPException(503, "项目记忆数据库暂不可用，请稍后重试。") from None
    except ValueError as error:
        raise HTTPException(502, str(error)) from None


def project_chat(body, goal, attachment, *, allow_run, project_id: str = "default", config=None):
    import time as _time
    from ..services.usage import record_llm_usage

    llm = config or body.llm
    memory = active_project_memory(rt)
    scope = str(body.memoryScope) if body.memoryScope else f'project:{project_id}'
    project_memories = [m["text"] for m in memory.list_all(scope)] if not body.memoryScope else None

    def _ask_with_usage(prompt: str) -> str:
        t0 = _time.perf_counter()
        try:
            reply = rt.complete(llm, prompt)
            record_llm_usage(
                project_id=project_id,
                model=getattr(llm, "model", "") or "unknown",
                stage="agent_chat",
                prompt_chars=len(prompt),
                completion_chars=len(reply or ""),
                latency_ms=int((_time.perf_counter() - t0) * 1000),
                ok=True,
            )
            return reply
        except Exception:
            record_llm_usage(
                project_id=project_id,
                model=getattr(llm, "model", "") or "unknown",
                stage="agent_chat",
                prompt_chars=len(prompt),
                completion_chars=0,
                latency_ms=int((_time.perf_counter() - t0) * 1000),
                ok=False,
            )
            raise

    return chat_with_project(goal, body.history, attachment, ProjectData(rt.db, run_summary_wire, project_id=project_id),
                             _ask_with_usage, allow_run=allow_run,
                             project_memory=memory,
                             memory_scope=scope,
                             project_memories=project_memories,
                             project_id=project_id)


class MemoryCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=500)


@router.get('/api/ai/memories')
def list_project_memories_route(auth: AuthContext = require_project("viewer", token_scope="read")):
    scope = f'project:{auth.project_id}'
    try:
        items = active_project_memory(rt).list_all(scope)
    except apsw.Error:
        raise HTTPException(503, "项目记忆数据库暂不可用，请稍后重试。") from None
    return {"items": items, "scope": scope}


@router.post('/api/ai/memories')
def create_project_memory_route(body: MemoryCreateRequest, auth: AuthContext = require_project("dev", token_scope="write")):
    scope = f'project:{auth.project_id}'
    try:
        ok, message, item = active_project_memory(rt).remember_item(scope, body.content)
    except apsw.Error:
        raise HTTPException(503, "项目记忆数据库暂不可用，请稍后重试。") from None
    if not ok:
        raise HTTPException(400, message)
    return {"item": item, "message": message, "alreadyExists": message == '这条记忆已经保存过了。'}


@router.delete('/api/ai/memories/{memory_id}')
def delete_project_memory_route(memory_id: str, auth: AuthContext = require_project("dev", token_scope="write")):
    scope = f'project:{auth.project_id}'
    try:
        deleted = active_project_memory(rt).delete_by_id(scope, memory_id)
    except apsw.Error:
        raise HTTPException(503, "项目记忆数据库暂不可用，请稍后重试。") from None
    if not deleted:
        raise HTTPException(404, "未找到该条项目记忆")
    return {"deleted": True, "id": memory_id}


@router.post("/api/ai/plan-run")
def plan_agent_run(body: AgentGoal, auth: AuthContext = require_project("dev", token_scope="run")):
    pid = auth.project_id
    goal, attachment = agent_input(body)
    with rt.db() as connection:
        if asks_for_case_count(goal):
            return case_count_answer(connection, pid)
        config = resolve_ai_connection(connection, pid, body.llm) if body.llm is not None else None
        environments = [dict(row) for row in connection.execute("SELECT id, name FROM environments WHERE project_id=? ORDER BY name, id", (pid,))]
        assets = [
            {"key": "suite:" + row["id"], "name": row["name"], "type": "suite", "label": row["kind"]}
            for row in connection.execute("SELECT id, name, kind FROM suites WHERE project_id=? ORDER BY name, id", (pid,))
        ] + [
            {"key": "case:" + row["id"], "name": row["name"], "type": "case", "label": row["category"]}
            for row in connection.execute("SELECT id, name, category FROM cases WHERE project_id=? AND enabled=1 ORDER BY name, id", (pid,))
        ]
    return suggest_run(goal, environments, assets, (lambda prompt: rt.complete(config, prompt)) if config else None, attachment)


def resolve_task_plan(conn, row, selection):
    pid = row['project_id'] if 'project_id' in row else 'default'
    env = conn.execute('SELECT * FROM environments WHERE id=? AND project_id=?', (selection.environmentId, pid)).fetchone()
    if not env:
        raise HTTPException(409, '目标环境不存在或已删除，请重新选择环境')
    if not env['base_url']:
        raise HTTPException(422, '请先配置目标环境的 Base URL')
    excluded = []
    source = None
    retry = tasks.retry_link(conn, row['id'])
    if retry and (selection.caseId or selection.suiteId or env['id'] != retry['environment_id']):
        raise HTTPException(409, '复测仅允许使用原环境和原复测范围')
    if row['batch_id']:
        if selection.suiteId or selection.caseId:
            raise HTTPException(422, '验证任务仅允许执行原草稿批次')
        rows = conn.execute(
            'SELECT * FROM case_drafts WHERE batch_id=? AND project_id=? ORDER BY position ASC, created_at ASC, id ASC',
            (row['batch_id'], pid),
        ).fetchall()
        if not rows or any(item['status'] != 'draft' or item['run_id'] for item in rows):
            raise HTTPException(409, '草稿已变更或已提交')
        if any(item['environment_id'] and item['environment_id'] != env['id'] for item in rows):
            raise HTTPException(409, '请激活生成草稿时的环境')
        cases = [case_wire(item) for item in rows]
        endpoint_ids = {case['endpointId'] for case in cases}
        endpoints = {r['id']: decode_endpoint(r) for r in conn.execute(
            f"SELECT * FROM endpoints WHERE project_id=? AND id IN ({','.join('?' for _ in endpoint_ids)})",
            [pid, *endpoint_ids],
        )}
        try:
            attach_draft_definitions(conn, cases, endpoints)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
    else:
        if not retry and bool(selection.caseId) == bool(selection.suiteId):
            raise HTTPException(422, '请选择一个已有用例或套件')
        ids = json.loads(retry['case_ids_json']) if retry else [selection.caseId]
        if selection.suiteId:
            suite = conn.execute('SELECT * FROM suites WHERE id=? AND project_id=?', (selection.suiteId, pid)).fetchone()
            if not suite:
                raise HTTPException(409, '套件已不存在')
            source = dict(suite)
            ids = suite_case_ids(conn, selection.suiteId)
        rows = {item['id']: item for item in conn.execute(
            f"SELECT * FROM cases WHERE project_id=? AND id IN ({','.join('?' for _ in ids)})", [pid, *ids]
        )}
        cases = []
        for case_id in ids:
            item = rows.get(case_id)
            if not item:
                raise HTTPException(409, '用例已不存在')
            if not item['enabled'] or item['environment_id'] not in (None, env['id']):
                excluded.append({'id': case_id, 'name': tasks.safe_title(item['name']),
                                 'reason': '已停用' if not item['enabled'] else '不适用于该环境'})
            else:
                cases.append(case_wire(item))
        if not cases:
            raise HTTPException(409, '没有适用于当前环境的已启用用例')
        attach_run_definitions(conn, cases, rows)
    if retry and [case['id'] for case in cases] != json.loads(retry['case_ids_json']):
        raise HTTPException(409, '复测范围已变化，请检查原用例是否停用或环境不匹配')
    name = source['name'] if source else case_run_name(cases[0]['name'], len(cases))
    protected = list(bearer_prerequisites(cases)) if env['auth_type'] == 'bearer' else []
    login = None
    if protected:
        try:
            login = login_endpoint_for_run(conn, protected)
        except HTTPException:
            login = 'token_required'
    if retry:
        name = f"复测 {retry['attempt'] - 1} · {name}"
    plan, digest = tasks.preview(env, cases, excluded, name, login, source, selection.sessionRevision)
    return env, cases, plan, digest


@router.get('/api/agent/tasks')
def agent_task_list(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as conn:
        rows = conn.execute('''SELECT t.*, r.attempt, runs.status AS result FROM agent_tasks t
                             LEFT JOIN agent_task_retries r ON r.child_id=t.id LEFT JOIN runs ON t.run_id=runs.id
                             WHERE t.project_id=?
                             ORDER BY t.updated_at DESC, t.id DESC LIMIT 100''', (auth.project_id,))
        return {'items': [{**tasks.summary(row), 'attempt': row['attempt'] or 1, 'result': row['result']} for row in rows]}


@router.get('/api/agent/tasks/by-request/{request_id}')
def find_agent_submission(request_id: UUID4, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as conn:
        row = conn.execute(
            'SELECT id FROM agent_tasks WHERE request_id=? AND project_id=?',
            (str(request_id), auth.project_id),
        ).fetchone()
        return {'taskId': row['id'] if row else None}


@router.post('/api/agent/tasks/{task_id}/retry')
def retry_agent_task(task_id: str, body: tasks.Retry, auth: AuthContext = require_project("dev", token_scope="run")):
    with rt.db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        parent = tasks.get(conn, task_id, for_update=True, project_id=auth.project_id)
        tasks.check_version(parent, body.version)
        existing = conn.execute('SELECT child_id FROM agent_task_retries WHERE parent_id=?', (task_id,)).fetchone()
        if existing:
            return tasks.detail(conn, existing['child_id'], run_summary_wire, project_id=auth.project_id)
        child_id, env_id = tasks.create_retry(conn, parent)
        row = tasks.get(conn, child_id, project_id=auth.project_id)
        selection = tasks.Selection(version=0, environmentId=env_id, sessionRevision=body.sessionRevision)
        _, _, preview, fingerprint = resolve_task_plan(conn, row, selection)
        tasks.save_plan(conn, row, selection, preview, fingerprint)
        return tasks.detail(conn, child_id, run_summary_wire, project_id=auth.project_id)


@router.get('/api/agent/tasks/{task_id}')
def agent_task_detail(task_id: str, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as conn:
        conn.execute('BEGIN')
        return tasks.detail(conn, task_id, run_summary_wire, rt.LOCAL_DIR, project_id=auth.project_id)


@router.post('/api/agent/tasks/{task_id}/plan')
def agent_task_plan(task_id: str, body: tasks.Selection, auth: AuthContext = require_project("dev", token_scope="run")):
    with rt.db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = tasks.get(conn, task_id, for_update=True, project_id=auth.project_id)
        if row['version'] == body.version + 1 and row['state'] != 'cancelled':
            if tasks.Selection.model_validate_json(tasks.plan_row(conn, row)['selection_json']) == body:
                return tasks.detail(conn, task_id, run_summary_wire, project_id=auth.project_id)
        tasks.check_version(row, body.version)
        if row['run_id'] or (row['state'] == 'cancelled' and not tasks.retry_link(conn, task_id)):
            raise HTTPException(409, '该任务已提交或已取消')
        _, _, preview, fingerprint = resolve_task_plan(conn, row, body)
        tasks.save_plan(conn, row, body, preview, fingerprint)
        return tasks.detail(conn, task_id, run_summary_wire, project_id=auth.project_id)


@router.post('/api/agent/tasks/{task_id}/cancel')
def agent_task_cancel(task_id: str, body: tasks.Decision, auth: AuthContext = require_project("dev", token_scope="run")):
    with rt.db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = tasks.get(conn, task_id, for_update=True, project_id=auth.project_id)
        tasks.check_version(row, body.version)
        if row['run_id']:
            raise HTTPException(409, '已提交的任务不能撤销')
        if row['state'] != 'cancelled':
            tasks.event(conn, task_id, 'cancelled', '已取消，未发送测试请求')
        return tasks.detail(conn, task_id, run_summary_wire, project_id=auth.project_id)


def execute_agent_task(task_id, run_id, payload, cases, login, batch_id):
    # Claim the exact queued run once, before login or any business request.
    with rt.db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = tasks.get(conn, task_id, for_update=True)
        if row['state'] != 'queued' or row['run_id'] != run_id:
            return
        tasks.event(conn, task_id, 'running', '验证草稿' if batch_id else '执行已有测试')
    try:
        if login:
            path, schema, credentials = login
            token = rt.login_for_token(payload['base_url'], path, schema, credentials, payload['timeout'])
            payload['variables'][TOKEN_VARIABLE] = token
            payload['secret_variables'].append(TOKEN_VARIABLE)
        rt.run_pytest(run_id, payload, cases)
    except Exception as error:
        reason = '前置登录失败，未执行用例' if isinstance(error, LoginError) else '执行器异常，请核对请求结果，未自动重试'
        results = [{'id': item['id'], 'name': item['name'], 'method': item['method'], 'path': item['path'],
                    'outcome': 'error', 'expectedStatus': item['expectedStatus'], 'message': reason} for item in cases]
        with rt.db() as conn:
            conn.execute('''UPDATE runs SET status='error',fail_count=?,finished_at=?,results_json=?,allure_status='unavailable'
                            WHERE id=? AND status IN ('queued','running')''', (len(cases), rt.now(), json.dumps(results), run_id))
            tasks.event(conn, task_id, 'error', reason)
    if batch_id:
        try:
            rt.promote_passed_case_drafts(batch_id, run_id)
        except Exception:
            with rt.db() as conn:
                tasks.event(conn, task_id, 'error', '结果已记录，草稿入库异常，请核对草稿库')
            return
    with rt.db() as conn:
        run = conn.execute('SELECT status,pass_count,fail_count FROM runs WHERE id=?', (run_id,)).fetchone()
        if run['status'] in ('passed', 'failed'):
            message = f"测试结束，{run['pass_count']} 条通过，{run['fail_count']} 条失败"
            if batch_id:
                message += '，通过项已加入用例库'
            tasks.event(conn, task_id, 'completed', message)
        elif tasks.get(conn, task_id)['state'] != 'error':
            tasks.event(conn, task_id, 'error', '执行未正常结束，请查看原报告')


@router.post('/api/agent/tasks/{task_id}/approve')
def approve_agent_task(task_id: str, body: tasks.Approval, background_tasks: BackgroundTasks, auth: AuthContext = require_project("qa", token_scope="run")):
    with rt.db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = tasks.get(conn, task_id, for_update=True, project_id=auth.project_id)
        tasks.check_version(row, body.version)
        if row['run_id']:
            return tasks.detail(conn, task_id, run_summary_wire, project_id=auth.project_id)
        if row['state'] not in ('ready', 'blocked'):
            raise HTTPException(409, '请先生成并核对最新计划')
        stored = tasks.plan_row(conn, row)
        retry = tasks.retry_link(conn, task_id)
        review = retry and (retry['uncertain_count'] or json.loads(stored['preview_json'])['writeCount'])
        if review and not body.reviewedRetry:
            raise HTTPException(409, '请先核对原报告和业务数据，确认可以从头复测')
        selection = tasks.Selection.model_validate_json(stored['selection_json'])
        try:
            env, cases, plan, fingerprint = resolve_task_plan(conn, row, selection)
            if fingerprint != stored['fingerprint'] or body.sessionRevision != selection.sessionRevision:
                raise HTTPException(409, '环境、会话配置或用例内容已变化，请重新生成计划并确认')
        except HTTPException as error:
            tasks.event(conn, task_id, 'stale', '计划已失效，请重新核对范围和环境')
            return JSONResponse({'detail': error.detail}, status_code=409)
        try:
            payload, login = prepare_agent_payload(conn, env, cases, body, drafts=bool(row['batch_id']))
            payload['recovery_policy'] = plan['automaticRetest']['policy']
        except (HTTPException, VariableError) as error:
            tasks.event(conn, task_id, 'blocked', '预检未通过，未发送测试请求')
            detail = error.detail if isinstance(error, HTTPException) else '请检查环境变量配置'
            return JSONResponse({'detail': detail}, status_code=422)
        run_id = uuid.uuid4().hex[:12]
        kind = 'suite' if selection.suiteId else 'flow' if len(cases) == 1 and cases[0].get('steps') else 'cases'
        context_json = (
            json.dumps(payload['execution_context'], ensure_ascii=False)
            if payload.get('execution_context')
            else None
        )
        conn.execute('''INSERT INTO runs(id,project_id,created_by,status,case_total,environment_name,started_at,name,kind,skipped_count,context_json)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?)''', (run_id, auth.project_id, auth.user_id, 'queued', len(cases), env['name'], rt.now(),
                        plan['name'], kind, len(plan['excluded']), context_json))
        if row['batch_id']:
            conn.execute("UPDATE case_drafts SET status='running',run_id=?,updated_at=? WHERE batch_id=?",
                         (run_id, rt.now(), row['batch_id']))
        conn.execute('UPDATE agent_tasks SET run_id=?,approved_at=?,worker_pid=? WHERE id=?',
                     (run_id, tasks.timestamp(), os.getpid(), task_id))
        tasks.event(conn, task_id, 'approved', '已核对原运行及写入风险，预检通过' if review else '已确认计划，预检通过')
        tasks.event(conn, task_id, 'queued', '已提交主运行 ' + run_id)
        external = worker_mode() == 'external'
        if external:
            enqueue_job(
                conn,
                project_id=auth.project_id,
                environment_id=env['id'],
                run_id=run_id,
                task_id=task_id,
                batch_id=row['batch_id'],
                env_payload=payload,
                cases=cases,
                login=login,
            )
        result = tasks.detail(conn, task_id, run_summary_wire, project_id=auth.project_id)
    if not external:
        background_tasks.add_task(execute_agent_task, task_id, run_id, payload, cases, login, row['batch_id'])
    return result


class ApiGraphChatPayload(BaseModel):
    goal: str = Field(min_length=1, max_length=2000)
    maxSteps: int = Field(default=5, ge=1, le=8)


@router.post('/api/ai/agent/run-graph')
def run_api_agent_graph_endpoint(body: ApiGraphChatPayload, auth: AuthContext = require_project('viewer', token_scope='read')):
    """Execute the LangGraph StateGraph API Test Agent ReAct loop with Tool Registry confirmation guards."""
    from ..services.api_agent_graph import run_api_agent_graph

    llm_config = None
    with rt.db() as connection:
        try:
            llm_config = resolve_ai_connection(connection, auth.project_id, None)
        except Exception:
            llm_config = None
    return run_api_agent_graph(
        project_id=auth.project_id,
        user_id=auth.user_id,
        goal=body.goal.strip(),
        llm_config=llm_config,
        complete_fn=rt.complete if llm_config is not None else None,
        max_steps=body.maxSteps,
    )
