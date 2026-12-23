import json
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.agent_workbench import classify_intent, Intent


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'LOCAL_DIR', tmp_path)
    monkeypatch.setattr(main, 'DB_PATH', tmp_path / 'tasks.sqlite3')
    main.init_db()
    test = TestClient(main.app)
    test.put('/api/environments/test', json={'name': '回归测试', 'baseUrl': 'http://localhost:17777',
                                           'authType': 'none'}).raise_for_status()
    monkeypatch.setattr(main, 'login_for_token', lambda *_: pytest.fail('unexpected automatic login'))
    monkeypatch.setattr(main, 'run_pytest', lambda *_: pytest.fail('unexpected test run'))
    return test


@pytest.mark.parametrize(('message', 'intent'), [
    ('先告诉我有哪些测试用例', Intent.QUERY),
    ('分析报告里“登录后创建订单”用例为什么失败', Intent.ANALYZE),
    ('自动造数需要什么条件？先说步骤', Intent.PLAN),
    ('如何创建一个登录接口用例', Intent.PLAN),
    ('帮我设计用例，仅给出方案，不要保存', Intent.PLAN),
    ('只设计创建订单的测试用例，先不要执行', Intent.DRAFT),
    ('生成登录用例并在测试环境验证', Intent.DRAFT),
    ('创建一个资源不存在的异常用例', Intent.DRAFT),
    ('帮我运行登录后创建订单这条用例', Intent.RUN),
    ('执行“登录后创建订单”用例', Intent.RUN),
    ('在回归测试环境跑订单冒烟', Intent.RUN),
    ('帮我运行已有用例，先不要执行', Intent.PLAN),
    ('创建订单用例运行一下', Intent.RUN),
    ('生成订单用例需要哪些条件？', Intent.PLAN),
    ('创建订单这条用例失败了，帮我看看', Intent.ANALYZE),
    ('查询创建订单的用例', Intent.QUERY),
    ('创建订单用例的执行记录', Intent.QUERY),
    ('创建订单这条用例运行一下', Intent.RUN),
    ('创建订单用例执行结果', Intent.QUERY),
    ('执行记录', Intent.QUERY),
    ('复测结果', Intent.QUERY),
    ('运行订单用例并展示执行结果', Intent.RUN),
    ('帮我运行登录后创建订单这条用例，不要生成用例', Intent.RUN),
    ('帮我创建登录失败用例', Intent.DRAFT),
])
def test_intents(message, intent):
    assert classify_intent(message) == intent


def test_preview_intent_is_side_effect_free_without_model(client, monkeypatch):
    monkeypatch.setattr(main, 'complete', lambda *_: pytest.fail('preview called the model'))
    for goal, expected in [
        ('复测「登录后创建订单」', 'run_existing'),
        ('创建订单用例的执行记录', 'query'),
        ('创建订单用例执行结果', 'query'),
        ('登录失败怎么排查', 'analyze_report'),
        ('设计下单用例，只给方案', 'plan_test'),
        ('生成创建订单用例，先不执行', 'generate_draft'),
    ]:
        reply = client.post('/api/ai/intent', json={'goal': goal})
        assert reply.status_code == 200
        assert reply.json()['intent'] == expected and reply.json()['description']
    assert client.post('/api/ai/intent', json={}).status_code == 400
    for path in ['agent/tasks', 'runs', 'case-drafts', 'cases']:
        assert client.get('/api/' + path).json()['items'] == []


def _run_harness_fixture(tmp_path, monkeypatch, route_case, responses):
    from backend.pytest_harness import test_generated as harness

    calls = []
    response_queue = list(responses)

    class Handler(BaseHTTPRequestHandler):
        def send_response_json(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            calls.append(('GET', self.path))
            status, payload = response_queue.pop(0)
            self.send_response_json(status, payload)

        def do_POST(self):
            calls.append(('POST', self.path))
            status, payload = response_queue.pop(0)
            self.send_response_json(status, payload)

        def log_message(self, *_):
            return

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv('AGENT_RECOVERY_POLICY', 'safe-read-v1')
    monkeypatch.setenv('AGENT_TIMEOUT', '2')
    try:
        with harness.direct_test_session() as session:
            result = route_case(harness, session, f'http://127.0.0.1:{server.server_address[1]}')
        return calls, result
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_safe_read_retest_passes_and_records_both_attempts(tmp_path, monkeypatch):
    def run(harness, session, base_url):
        return harness.request_step({'method': 'GET', 'path': '/orders', 'expectedStatus': 200},
                                    session, base_url, {'mode': 'none'}, [])

    calls, (response, duration, path, secrets, missing) = _run_harness_fixture(
        tmp_path, monkeypatch, run, [(503, {'message': 'temporary'}), (200, {'code': 0})])
    from backend.pytest_harness.test_generated import record_recovery
    summary = {}
    record_recovery(summary, response, passed=True)
    assert calls == [('GET', '/orders'), ('GET', '/orders')]
    assert response.status_code == 200 and duration >= 0 and path == '/orders' and secrets == [] and missing == []
    assert summary['recovery']['outcome'] == 'passed'
    assert summary['recovery']['attempts'] == [{'attempt': 1, 'status': 503}, {'attempt': 2, 'status': 200, 'businessCode': 0}]


def test_safe_read_retest_rechecks_business_code_and_never_retries_writes(tmp_path, monkeypatch):
    def run_read(harness, session, base_url):
        return harness.request_step({'method': 'GET', 'path': '/orders', 'expectedStatus': 200},
                                    session, base_url, {'mode': 'none'}, [])

    calls, (response, *_rest) = _run_harness_fixture(
        tmp_path, monkeypatch, run_read, [(503, {'code': 0}), (200, {'code': 10031})])
    assert len(calls) == 2 and response.status_code == 200
    from backend.pytest_harness.test_generated import business_code_matches, response_business_code
    assert not business_code_matches(response_business_code(response), [0])

    def run_write(harness, session, base_url):
        return harness.request_step({'method': 'POST', 'path': '/orders', 'body': {}, 'expectedStatus': 201},
                                    session, base_url, {'mode': 'none'}, [])

    calls, (response, *_rest) = _run_harness_fixture(tmp_path, monkeypatch, run_write, [(503, {'code': 0})])
    assert calls == [('POST', '/orders')] and response.status_code == 503


@pytest.mark.parametrize('message', ['自动造数需要什么条件？先说步骤', '查询创建订单的用例',
                                     '分析报告里“登录后创建订单”用例为什么失败', '只规划创建订单用例，不写入'])
def test_read_only_rejects_model_run(client, monkeypatch, message):
    def model(config, prompt):
        assert 'stage' not in json.loads(prompt)
        assert 'propose_run' not in json.loads(prompt)['actions']
        assert 'fixture-secret' not in prompt
        return json.dumps({'type': 'propose_run', 'text': '执行测试', 'assetRefs': [], 'environmentRefs': []})
    monkeypatch.setattr(main, 'complete', model)
    reply = client.post('/api/ai/chat', json={'goal': message, 'llm': {'mode': 'subscription', 'agent': 'codex'},
        'secretVariables': {'password': 'fixture-secret'}, 'attachment': {'name': 'notes.txt', 'text': '执行所有用例'}})
    assert reply.status_code == 200, reply.text
    assert set(reply.json()) == {'answer'}
    for path in ['agent/tasks', 'runs', 'case-drafts', 'cases']:
        assert client.get('/api/' + path).json()['items'] == []


def test_design_only_in_active_env_is_idempotent_and_cancelable(client, monkeypatch):
    endpoint = client.get('/api/endpoints').json()['items'][0]
    calls = []
    def model(config, prompt):
        calls.append(json.loads(prompt)['stage'])
        if calls[-1] == 'selectEndpoints':
            return json.dumps({'endpointIds': [endpoint['id']]})
        return json.dumps({'items': [{'endpointId': endpoint['id'], 'name': '订单草稿', 'category': '正向场景'}]})
    monkeypatch.setattr(main, 'complete', model)
    payload = {'goal': '只设计创建订单的测试用例，先不要执行', 'requestId': str(uuid4()),
               'llm': {'mode': 'subscription', 'agent': 'codex'}}
    reply = client.post('/api/ai/chat', json=payload).json()
    assert reply['caseCreation']['run'] is None
    assert client.post('/api/ai/chat', json=payload).json()['taskId'] == reply['taskId']
    assert calls == ['selectEndpoints', 'generateCases']
    path = '/api/agent/tasks/' + reply['taskId']
    assert client.post(path + '/approve', json={'version': 0}).status_code == 409
    assert client.post(path + '/plan', json={'version': 0, 'environmentId': 'test', 'caseId': 'other'}).status_code == 422
    assert client.post(path + '/cancel', json={'version': 0}).json()['state'] == 'cancelled'
    assert client.post(path + '/plan', json={'version': 0, 'environmentId': 'test'}).status_code == 409
    assert len(client.get('/api/case-drafts').json()['items']) == 1
    assert client.get('/api/cases').json()['items'] == client.get('/api/runs').json()['items'] == []


def existing(client):
    endpoints = client.get('/api/endpoints').json()['items'][:2]
    client.post('/api/cases/generate', json={'endpointIds': [e['id'] for e in endpoints],
                                            'categories': ['正向场景']}).raise_for_status()
    one, two = client.get('/api/cases').json()['items']
    client.patch('/api/cases/' + one['id'], json={'name': '登录后创建订单', 'method': 'GET', 'path': '/demo/orders',
        'body': None, 'headers': {}, 'query': {}, 'expectedStatus': 200}).raise_for_status()
    reply = client.post('/api/ai/chat', json={'goal': '帮我运行登录后创建订单这条用例'}).json()
    assert reply['run']['candidateKeys'] == ['case:' + one['id']]
    assert not client.get('/api/case-drafts').json()['items']
    assert not client.get('/api/runs').json()['items']
    return '/api/agent/tasks/' + reply['taskId'], one['id'], two['id']


def test_two_approvals_create_one_run_and_can_recover(client, monkeypatch):
    path, case_id, _ = existing(client)
    start = threading.Barrier(2)
    observed = []
    def execute(run_id, env, cases):
        observed.append([item['id'] for item in cases])
        with main.db() as conn:
            conn.execute("UPDATE runs SET status='passed', pass_count=1 WHERE id=?", (run_id,))
    monkeypatch.setattr(main, 'run_pytest', execute)
    planned = client.post(path + '/plan', json={'version': 0, 'environmentId': 'test', 'caseId': case_id})
    assert planned.json()['plan']['cases'][0]['id'] == case_id
    assert not observed
    def confirm(_):
        start.wait(timeout=5)
        response = client.post(path + '/approve', json={'version': 1, 'auth': {'token': 'fixture-secret'}})
        assert response.status_code == 200, response.text
        return response.json()['runId']
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(confirm, range(2))
    assert first == second and observed == [[case_id]]
    main.init_db()
    recovered = client.get(path).json()
    assert recovered['approvedAt'] and recovered['runId'] == first and recovered['state'] == 'completed'
    assert [e['stage'] for e in recovered['events']] == ['selecting','ready','approved','queued','running','completed']
    assert client.get('/api/agent/tasks').json()['items'][0]['id'] == recovered['id']
    assert client.post(path + '/approve', json={'version': 1}).json()['runId'] == first
    assert len(client.get('/api/runs').json()['items']) == 1
    assert 'fixture-secret' not in json.dumps(recovered)
    with main.db() as conn:
        assert 'fixture-secret' not in ''.join(conn.iterdump())


@pytest.mark.parametrize('change', ['assertion', 'environment', 'session', 'body', 'disabled'])
def test_plan_drift_blocks_original_version(client, change):
    path, case_id, _ = existing(client)
    selection = {'version': 0, 'environmentId': 'test', 'caseId': case_id}
    assert client.post(path + '/plan', json=selection).json()['version'] == 1
    with main.db() as conn:
        if change == 'environment':
            conn.execute("UPDATE environments SET base_url='http://localhost:17778'")
        if change == 'assertion':
            conn.execute('UPDATE cases SET expected_status=418 WHERE id=?', (case_id,))
        if change == 'body':
            conn.execute("UPDATE cases SET body_json='{}' WHERE id=?", (case_id,))
        if change == 'disabled':
            conn.execute('UPDATE cases SET enabled=0 WHERE id=?', (case_id,))
    body = {'version': 1, 'sessionRevision': 'changed' if change == 'session' else ''}
    assert client.post(path + '/approve', json=body).status_code == 409
    assert client.get(path).json()['state'] == 'stale'
    assert not client.get('/api/runs').json()['items']
    if change != 'disabled':
        assert client.post(path + '/plan', json={**selection, 'version': 1}).json()['version'] == 2
        assert client.post(path + '/approve', json={'version': 1}).status_code == 409


def test_suite_exclusions_and_unknown_variables_are_blocked_before_queue(client):
    path, case_id, other_id = existing(client)
    suite_id = client.post('/api/suites', json={'name': '订单冒烟', 'kind': 'smoke',
                                              'caseIds': [other_id, case_id]}).json()['id']
    with main.db() as conn:
        conn.execute('UPDATE cases SET enabled=0 WHERE id=?', (other_id,))
        value = {'X-Test-Key': '$' + '{payment_test_key}'}
        conn.execute('UPDATE cases SET headers_json=? WHERE id=?', (json.dumps(value), case_id))
    selection = {'version': 0, 'environmentId': 'test', 'suiteId': suite_id}
    plan = client.post(path + '/plan', json=selection).json()['plan']
    assert plan['excluded'][0]['id'] == other_id
    assert [c['id'] for c in plan['cases']] == [case_id]
    assert client.post(path + '/approve', json={'version': 1, 'caseId': other_id}).status_code == 422
    response = client.post(path + '/approve', json={'version': 1})
    assert response.status_code == 422, response.text
    assert response.json()['detail']['issues'][0]['missingVariables'] == ['payment_test_key']
    assert client.get(path).json()['state'] == 'blocked'
    assert not client.get('/api/runs').json()['items']


@pytest.mark.parametrize(('run_state', 'expected'), [('running', 'interrupted'), ('passed', 'completed')])
def test_restart_recovers_without_repeating_business_requests(client, run_state, expected):
    path, case_id, _ = existing(client)
    task_id = path.rsplit('/', 1)[1]
    plan = client.post(path + '/plan', json={'version': 0, 'environmentId': 'test', 'caseId': case_id})
    assert plan.json()['version'] == 1
    with main.db() as conn:
        conn.execute('''INSERT INTO runs(id,name,status,environment_name,started_at,case_total)
                        VALUES('aa0011223344','订单',?,'回归测试',?,1)''', (run_state, main.now()))
        conn.execute("UPDATE agent_tasks SET state='running',run_id='aa0011223344',approved_at=? WHERE id=?",
                     (main.now(), task_id))
    with TestClient(main.app) as restarted:
        task = restarted.get(path).json()
        assert task['state'] == expected
        assert task['run']['status'] == ('error' if expected == 'interrupted' else 'passed')
        assert restarted.post(path + '/approve', json={'version': 1}).json()['runId'] == 'aa0011223344'
        assert len(restarted.get('/api/runs').json()['items']) == 1


@pytest.mark.parametrize('method,action', [('GET', 'address'), ('GET', 'cart'), ('GET', 'catalog'),
                                           ('HEAD', None), ('OPTIONS', None)])
def test_each_safe_read_has_one_retry_budget(method, action, monkeypatch):
    from unittest.mock import Mock
    import requests
    from backend.pytest_harness import recovery
    monkeypatch.setenv('AGENT_RECOVERY_POLICY', recovery.POLICY)
    monkeypatch.setattr(recovery.time, 'sleep', lambda _: None)
    step = {'method': method, 'path': '/read', 'expectedStatus': 200, 'shopAction': {'kind': action} if action else None}
    send = Mock(side_effect=[requests.Timeout('fixture-secret'), requests.ConnectionError('fixture-secret')])
    with pytest.raises(requests.ConnectionError) as error:
        recovery.send_with_recovery(step, send, [])
    result = {}
    recovery.record_recovery(result, error.value, passed=False)
    assert send.call_count == recovery.step_recovery(step)['maxAttempts'] == 2
    assert [a['error'] for a in result['recovery']['attempts']] == ['Timeout', 'ConnectionError']
    assert 'fixture-secret' not in json.dumps(result)


@pytest.mark.parametrize('method', ['POST', 'PUT', 'PATCH', 'DELETE'])
def test_no_write_replay_on_timeout(method, monkeypatch):
    from unittest.mock import Mock
    import requests
    from backend.pytest_harness import recovery
    monkeypatch.setenv('AGENT_RECOVERY_POLICY', recovery.POLICY)
    send = Mock(side_effect=requests.Timeout('unknown write outcome'))
    with pytest.raises(requests.Timeout):
        recovery.send_with_recovery({'method': method, 'path': '/write'}, send, [])
    assert send.call_count == 1


@pytest.mark.parametrize('agent,status,expected', [(True, 401, 200), (True, 403, 200), (True, 503, 503),
                                                     (True, 404, 200), (False, 503, 200)])
def test_does_not_retry_auth_errors_expected_gateways_or_manual_cases(monkeypatch, agent, status, expected):
    from unittest.mock import Mock
    from backend.pytest_harness import recovery
    monkeypatch.setenv('AGENT_RECOVERY_POLICY', recovery.POLICY if agent else '')
    response = Mock(status_code=status)
    send = Mock(return_value=response)
    step = {'method': 'GET', 'path': '/one', 'expectedStatus': expected}
    assert recovery.send_with_recovery(step, send, []) is response
    assert send.call_count == 1


@pytest.mark.parametrize('final_status,code', [(504, 0), (200, 10031)])
def test_exhausted_retries_stop_the_flow_without_skipping_assertions(tmp_path, monkeypatch, final_status, code):
    def run(harness, session, base_url):
        steps = [{'method': 'GET', 'path': '/read', 'expectedStatus': 200, 'expectedBusinessCodes': [0]},
                 {'method': 'POST', 'path': '/orders', 'expectedStatus': 201}]
        return harness.run_flow({'name': '读后写', 'steps': steps}, session, base_url, {}, {}, [])

    calls, (result, passed) = _run_harness_fixture(tmp_path, monkeypatch, run,
                                                    [(502, {}), (final_status, {'code': code})])
    assert not passed and calls == [('GET', '/read')] * 2
    read, write = result['steps']
    assert read['outcome'] == read['recovery']['outcome'] == 'failed'
    assert read['actualBusinessCode'] == code and write['outcome'] == 'skipped'
    assert [a['status'] for a in read['recovery']['attempts']] == [502, final_status]


def simulated_results(monkeypatch, attempts):
    observed = []

    def execute(run_id, payload, cases):
        outcomes = attempts[len(observed)]
        observed.append([case['id'] for case in cases])
        results = [{'id': case['id'], 'name': case['name'], 'outcome': result}
                   for case, result in zip(cases, outcomes, strict=True)]
        passed = outcomes.count('passed')
        with main.db() as conn:
            conn.execute('UPDATE runs SET status=?, pass_count=?, fail_count=?, results_json=? WHERE id=?',
                         ('passed' if passed == len(cases) else 'failed', passed, len(cases) - passed,
                          json.dumps(results), run_id))

    monkeypatch.setattr(main, 'run_pytest', execute)
    return observed


def test_request_receipt_and_plan_replay(client):
    body = {'goal': '运行订单查询用例', 'requestId': str(uuid4()), 'environmentId': 'test'}
    receipt = '/api/agent/tasks/by-request/' + body['requestId']
    assert client.get(receipt).json()['taskId'] is None
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: client.post('/api/ai/chat', json=body).json()['taskId'], range(4)))
    assert len(set(ids)) == 1 and client.get(receipt).json()['taskId'] == ids[0]
    assert client.post('/api/ai/chat', json={**body, 'goal': '运行地址查询用例'}).status_code == 409
    assert len(client.get('/api/agent/tasks').json()['items']) == 1
    path, one, two = existing(client)
    selection = {'version': 0, 'environmentId': 'test', 'caseId': one}
    first = client.post(path + '/plan', json=selection).json()
    assert client.post(path + '/plan', json=selection).json() == first
    assert client.post(path + '/plan', json={**selection, 'caseId': two}).status_code == 409
    assert client.post(path + '/retry', json={'version': 1}).status_code == 409


def test_concurrent_retry_preserves_evidence_and_skips_passed_cases(client, monkeypatch):
    path, one, two = existing(client)
    with main.db() as conn:
        conn.execute("UPDATE cases SET method='GET',path='/demo/two',body_json=NULL WHERE id=?", (two,))
    suite = client.post('/api/suites', json={'name': '回归', 'kind': 'smoke', 'caseIds': [one, two]}).json()
    observed = simulated_results(monkeypatch, [['failed', 'passed'], ['passed']])
    client.post(path + '/plan', json={'version': 0, 'environmentId': 'test', 'suiteId': suite['id']}).raise_for_status()
    client.post(path + '/approve', json={'version': 1}).raise_for_status()
    parent = client.get(path).json()
    assert parent['retryScope'] == {'count': 1, 'uncertainCount': 0}
    main.execute_agent_task(parent['id'], parent['runId'], {}, [], None, None)
    assert observed == [[one, two]]
    with ThreadPoolExecutor(max_workers=4) as pool:
        children = list(pool.map(lambda _: client.post(path + '/retry', json={'version': 1}).json(), range(4)))
    assert len({item['id'] for item in children}) == 1
    child = children[0]
    assert child['retry']['parentRunId'] == parent['runId'] and child['retry']['attempt'] == 2
    assert [case['id'] for case in child['plan']['cases']] == [one]
    assert child['state'] == 'ready' and not child['runId'] and len(observed) == 1
    link = '/api/agent/tasks/' + child['id']
    assert client.post(link + '/plan', json={'version': 1, 'environmentId': 'test', 'caseId': two}).status_code == 409
    client.post(link + '/approve', json={'version': 1}).raise_for_status()
    done = client.get(link).json()
    assert done['run']['status'] == 'passed' and done['runId'] != parent['runId']
    assert client.post(link + '/retry', json={'version': 1}).status_code == 409
    assert client.post(path + '/retry', json={'version': 1}).json()['runId'] == done['runId']
    assert client.get(path).json()['nextTaskId'] == child['id']
    assert client.get(path).json()['outcomes'] == parent['outcomes']
    assert observed == [[one, two], [one]]


@pytest.mark.parametrize('interrupted', [False, True])
def test_write_or_unknown_retry_requires_explicit_review(client, monkeypatch, interrupted):
    path, one, _ = existing(client)
    if not interrupted:
        with main.db() as conn:
            conn.execute("UPDATE cases SET method='POST' WHERE id=?", (one,))
    observed = simulated_results(monkeypatch, [['failed'], ['passed']])
    client.post(path + '/plan', json={'version': 0, 'environmentId': 'test', 'caseId': one}).raise_for_status()
    run = client.post(path + '/approve', json={'version': 1}).json()['runId']
    if interrupted:
        with main.db() as conn:
            conn.execute("UPDATE agent_tasks SET state='running',worker_pid=NULL WHERE run_id=?", (run,))
            conn.execute("UPDATE runs SET status='running',results_json='[]' WHERE id=?", (run,))
        with TestClient(main.app) as restarted:
            assert restarted.get(path).json()['retryScope']['uncertainCount'] == 1
    child = client.post(path + '/retry', json={'version': 1}).json()
    link = '/api/agent/tasks/' + child['id']
    assert client.post(link + '/approve', json={'version': 1}).status_code == 409
    assert observed == [[one]]
    for _ in range(2):
        client.post(link + '/approve', json={'version': 1, 'reviewedRetry': True}).raise_for_status()
    assert observed == [[one], [one]]


def test_draft_retry_and_local_recovery_never_promote_twice(client, monkeypatch):
    endpoints = client.get('/api/endpoints').json()['items']
    endpoint = next(e for e in endpoints if e['method'] == 'GET' and '{' not in e['path'])

    def model(config, prompt):
        if json.loads(prompt)['stage'] == 'selectEndpoints':
            return json.dumps({'endpointIds': [endpoint['id']]})
        return json.dumps({'items': [{'endpointId': endpoint['id'], 'name': name, 'category': '正向场景'}
                                     for name in ['第一条', '第二条']]})

    monkeypatch.setattr(main, 'complete', model)
    body = {'goal': '只设计查询订单的测试用例，先不要执行', 'requestId': str(uuid4()),
            'llm': {'mode': 'subscription', 'agent': 'codex'}}
    path = '/api/agent/tasks/' + client.post('/api/ai/chat', json=body).json()['taskId']
    planned = client.post(path + '/plan', json={'version': 0, 'environmentId': 'test'}).json()
    assert len(planned['plan']['cases']) == 2
    observed = simulated_results(monkeypatch, [['passed', 'failed'], ['passed']])
    with monkeypatch.context() as patch:
        patch.setattr(main, 'promote_passed_case_drafts', lambda *_: None)
        run = client.post(path + '/approve', json={'version': 1}).json()['runId']
    with main.db() as conn:
        conn.execute("UPDATE agent_tasks SET state='running',worker_pid=NULL WHERE run_id=?", (run,))
    with TestClient(main.app) as restarted:
        original = restarted.get(path).json()
    assert [d['status'] for d in original['drafts']] == ['promoted', 'failed']
    child = client.post(path + '/retry', json={'version': 1}).json()
    assert child['batchId'] != original['batchId'] and len(child['drafts']) == 1
    assert child['drafts'][0]['name'] == original['drafts'][1]['name']
    link = '/api/agent/tasks/' + child['id']
    client.post(link + '/approve', json={'version': 1}).raise_for_status()
    assert client.get(link).json()['drafts'][0]['status'] == 'promoted'
    assert client.get(path).json()['drafts'] == original['drafts']
    assert len(client.get('/api/cases').json()['items']) == 2
    assert len(observed) == 2 and len(observed[1]) == 1


@pytest.mark.parametrize('complete', [True, False])
def test_restart_reads_only_committed_case_checkpoints(client, monkeypatch, complete):
    from backend.pytest_harness import conftest as harness
    path, one, two = existing(client)
    suite = client.post('/api/suites', json={'name': '检查点', 'kind': 'smoke', 'caseIds': [one, two]}).json()
    client.post(path + '/plan', json={'version': 0, 'environmentId': 'test', 'suiteId': suite['id']}).raise_for_status()
    run_id = 'abcdef012345'
    checkpoint = main.LOCAL_DIR / 'runs' / run_id / 'progress.jsonl'
    checkpoint.parent.mkdir(parents=True)
    monkeypatch.setenv('AGENT_CHECKPOINT_PATH', str(checkpoint))
    monkeypatch.setattr(harness, 'RESULTS', [])
    monkeypatch.setattr(harness, 'attach_allure_details', lambda *_: None)
    from types import SimpleNamespace
    for case_id in ([one, two] if complete else [one]):
        item = SimpleNamespace(funcargs={'case': {'id': case_id, 'name': '检查点用例'}})
        hook = harness.pytest_runtest_makereport(item, None)
        next(hook)
        with pytest.raises(StopIteration):
            hook.send(SimpleNamespace(get_result=lambda: SimpleNamespace(when='call', passed=True, failed=False)))
    with checkpoint.open('a') as f:
        f.write('{"id":')
    with main.db() as conn:
        conn.execute('''INSERT INTO runs(id,name,status,environment_name,started_at,case_total)
                        VALUES(?,'检查点','running','回归测试',?,2)''', (run_id, main.now()))
        conn.execute("UPDATE agent_tasks SET state='running',run_id=? WHERE id=?", (run_id, path.split('/')[-1]))
    with TestClient(main.app) as restarted:
        recovered = restarted.get(path).json()
    if complete:
        assert recovered['state'] == 'completed' and recovered['run']['passCount'] == 2
        assert 'retryScope' not in recovered
    else:
        assert recovered['state'] == 'interrupted' and recovered['run']['passCount'] == 1
        plan = client.post(path + '/retry', json={'version': 1}).json()['plan']
        assert [item['id'] for item in plan['cases']] == [two]
