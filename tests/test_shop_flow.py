import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from backend import main


def obj(properties, required=None):
    value = {'type': 'object', 'properties': properties}
    if required:
        value['required'] = required
    return value


def arr(item):
    return {'type': 'array', 'items': item}


def response(data):
    return {'description': '成功', 'x-success-schema': obj({
        'code': {'type': 'integer', 'const': 0}, 'message': {'type': 'string'}, 'data': data,
    }, ['code', 'message', 'data'])}


@pytest.fixture
def shop_client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'LOCAL_DIR', tmp_path)
    monkeypatch.setattr(main, 'DB_PATH', tmp_path / 'agent.sqlite3')
    main.init_db()
    client = TestClient(main.app)
    integer = {'type': 'integer'}
    string = {'type': 'string'}
    product = obj({'id': integer, 'status': integer})
    sku = obj({'skuId': integer, 'stock': integer})
    detail = obj({'id': integer, 'status': integer, 'skus': arr(sku)})
    paths = {
        '/api/user/addresses': {'get': {'summary': '获取当前账号地址', 'responses': {'200': response(arr(obj({'id': integer, 'isDefault': {'type': 'boolean'}})))}}},
        '/api/cart': {'get': {'summary': '获取当前购物车', 'responses': {'200': response(obj({'items': arr(obj({'skuId': integer, 'cartItemId': integer}))}))}}},
        '/api/products': {'get': {'summary': '查询商品列表', 'parameters': [{'name': 'page', 'in': 'query', 'schema': integer}],
            'responses': {'200': response(obj({'list': arr(product), 'pagination': obj({'totalPages': integer})}))}}},
        '/api/products/{product_id}': {'get': {'summary': '查询商品详情', 'parameters': [{'name': 'product_id', 'in': 'path', 'required': True, 'schema': integer}],
            'responses': {'200': response(detail), '404': {'description': '不存在'}}}},
        '/api/cart/items': {'post': {'summary': '添加购物车商品', 'requestBody': {'required': True, 'content': {'application/json': {'schema': obj(
            {'skuId': integer, 'quantity': integer}, ['skuId', 'quantity'])}}},
            'responses': {'200': response(obj({'cartItemId': integer, 'skuId': integer, 'quantity': integer}))}}},
        '/api/orders': {'post': {'summary': '创建订单', 'parameters': [{'name': 'Idempotency-Key', 'in': 'header', 'schema': string}],
            'requestBody': {'required': True, 'content': {'application/json': {'schema': obj(
                {'cartItemIds': arr(integer), 'addressId': integer}, ['cartItemIds', 'addressId'])}}},
            'responses': {'201': response(obj({'orderNo': string, 'status': string}))}}},
        '/api/orders/{order_no}': {'get': {'summary': '查询订单', 'parameters': [{'name': 'order_no', 'in': 'path', 'required': True, 'schema': string}],
            'responses': {'200': response(obj({'orderNo': string, 'status': string,
                'items': arr(obj({'skuId': integer, 'quantity': integer}))}))}}},
    }
    imported = client.post('/api/specs/import-file', files={'file': ('shop.json', json.dumps({
        'openapi': '3.1.0', 'info': {'title': 'Local Shop Fixture', 'version': '1'}, 'paths': paths,
    }), 'application/json')})
    assert imported.status_code == 200, imported.text
    yield client
    client.close()


def launch_shop(*, no_stock=False, unexpected_order_code=None, verify_delay=0, reject_all=False):
    state = {'cart': [{'skuId': 99, 'cartItemId': 21}], 'added': [], 'orders': [], 'order_requests': [], 'calls': [], 'attempted': []}
    products = [{'id': 1, 'status': 1}, {'id': 2, 'status': 1}, {'id': 3, 'status': 1}]

    class Handler(BaseHTTPRequestHandler):
        def send_json(self, value, status=200):
            raw = json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            state['calls'].append(('GET', self.path))
            if self.path == '/api/user/addresses':
                return self.send_json({'code': 0, 'message': 'success', 'data': [{'id': 8, 'isDefault': True, 'recipient': 'Fixture Recipient', 'phone': '13800138000', 'address': 'Fixture Street 1'}]})
            if self.path == '/api/cart':
                return self.send_json({'code': 0, 'message': 'success', 'data': {'items': state['cart']}})
            if self.path.startswith('/api/products?'):
                return self.send_json({'code': 0, 'message': 'success', 'data': {'list': products,
                    'pagination': {'totalPages': 1}}})
            if self.path.startswith('/api/products/'):
                product_id = int(self.path.rsplit('/', 1)[-1])
                stock = 0 if no_stock else 9
                return self.send_json({'code': 0, 'message': 'success', 'data': {
                    'id': product_id, 'status': 1, 'skus': [{'skuId': product_id * 11, 'stock': stock}],
                }})
            if self.path.startswith('/api/orders/'):
                order_no = self.path.rsplit('/', 1)[-1]
                state.setdefault('verify_reads', {})[order_no] = state.setdefault('verify_reads', {}).get(order_no, 0) + 1
                if state['verify_reads'][order_no] <= verify_delay:
                    return self.send_json({'code': 10031, 'message': '订单创建处理中', 'data': None})
                order = next((item for item in state['orders'] if item['orderNo'] == order_no), None)
                return self.send_json({'code': 0, 'message': 'success', 'data': order})
            return self.send_json({'code': 404, 'message': 'not found', 'data': None}, 404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))) or b'{}')
            state['calls'].append(('POST', self.path))
            if self.path == '/api/cart/items':
                state['attempted'].append(body)
                if reject_all:
                    return self.send_json({'code': 30002, 'message': '库存不足', 'data': None}, 409)
                if body['skuId'] == 11 and len([x for x in state['attempted'] if x['skuId'] == 11]) == 1:
                    return self.send_json({'code': 20002, 'message': '商品已下架', 'data': None})
                item_id = 40 + len(state['added'])
                state['added'].append({'cartItemId': item_id, 'skuId': body['skuId'], 'quantity': body['quantity']})
                return self.send_json({'code': 0, 'message': 'success', 'data': state['added'][-1]})
            if self.path == '/api/orders':
                state['order_requests'].append(body)
                assert self.headers.get('Idempotency-Key')
                if unexpected_order_code is not None:
                    return self.send_json({'code': unexpected_order_code, 'message': '购物车项不存在或不属于当前用户', 'data': None}, 200)
                items = [{'skuId': item['skuId'], 'quantity': item['quantity']} for item in state['added']]
                state['orders'].append({'orderNo': f'ORDER-{len(state["orders"]) + 1}', 'status': 'PENDING_PAYMENT', 'items': items})
                return self.send_json({'code': 0, 'message': 'success', 'data': state['orders'][-1]}, 201)
            return self.send_json({'code': 404, 'message': 'not found', 'data': None}, 404)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, state


def draft_order(client, monkeypatch, state, base_url, products=2):
    endpoints = client.get('/api/endpoints').json()['items']
    order = next(item for item in endpoints if item['method'] == 'POST' and item['path'] == '/api/orders')
    calls = []

    def model(config, prompt):
        data = json.loads(prompt)
        calls.append(data['stage'])
        if data['stage'] == 'selectEndpoints':
            assert 'specId' in data['endpointCatalog'][0]
            return json.dumps({'endpointIds': [order['id']], 'orderFlow': {'products': products, 'quantity': 1}})
        raise AssertionError('订单业务流不应生成独立单接口用例')

    monkeypatch.setattr(main, 'complete', model)
    assert client.put('/api/environments/test', json={
        'name': 'local fixture', 'authType': 'none', 'baseUrl': base_url,
    }).status_code == 200
    result = client.post('/api/ai/chat', json={
        'goal': '好的，按计划开始实施，完成后先自测一下',
        'history': [
            {'role': 'user', 'text': '如果要这么改造，先写一个测试agent.md，只写md先不写代码'},
            {'role': 'user', 'text': '对于测试 agent，自动造数时购物车项不存在或不属于当前用户，需要先获取有效 SKU 再自动造数/业务流依赖编排要怎么实现呢，先说步骤'},
            {'role': 'assistant', 'text': '先从接口文档发现可售商品、SKU 和库存，再加购并创建待支付订单。'},
        ],
        'llm': {'baseUrl': 'https://model.example.test/v1', 'model': 'fixture', 'apiKey': 'fixture'},
        'environmentId': 'test',
    })
    assert result.status_code == 200, result.text
    from agent_steps import approve_drafts
    reply = result.json()
    run = approve_drafts(client, reply)
    return {**reply, 'approvedRun': run}, calls


def test_agent_shop_flow_discovers_distinct_skus_retries_safely_and_promotes_as_flow(shop_client, monkeypatch):
    server, thread, state = launch_shop()
    try:
        result, stages = draft_order(shop_client, monkeypatch, state,
                                     f'http://127.0.0.1:{server.server_address[1]}')
        creation = result['caseCreation']
        assert stages == ['selectEndpoints']
        assert creation['flow']['steps'] == 9
        run = shop_client.get(f"/api/runs/{result['approvedRun']['id']}").json()
        assert run['status'] == 'passed', run
        draft = shop_client.get('/api/case-drafts', params={'batchId': creation['batchId']}).json()['items'][0]
        assert draft['status'] == 'promoted'
        assert len(draft['steps']) == 9
        assert state['order_requests'] == [{'cartItemIds': [40, 41], 'addressId': 8}]
        assert [body['skuId'] for body in state['attempted']] == [11, 33, 22]
        add = next(step for step in run['results'][0]['steps'] if step['name'].startswith('加购第 1'))
        assert add['recovery']['outcome'] == 'passed'
        assert [(a['skuId'], a['businessCode']) for a in add['recovery']['attempts']] == [(11, 20002), (33, 0)]
        assert state['order_requests'][0]['cartItemIds'] != [21]
        assert not any('/api/pay' in path for _, path in state['calls'])
        evidence = [line for step in run['results'][0]['steps'] for line in step.get('evidence', [])]
        assert any('排除当前购物车' in line for line in evidence)
        assert any('PENDING_PAYMENT' in line for line in evidence)
        assert all('responsePreview' not in step for step in run['results'][0]['steps'])
        assert 'Fixture Recipient' not in json.dumps(run, ensure_ascii=False)
        assert '13800138000' not in json.dumps(run, ensure_ascii=False)
        assert 'Fixture Street 1' not in json.dumps(run, ensure_ascii=False)
        promoted = shop_client.get('/api/cases').json()['items']
        flow_case = next(item for item in promoted if item['method'] == 'FLOW')
        flow = next(item for item in shop_client.get('/api/flows').json()['items'] if item['caseId'] == flow_case['id'])
        assert len(flow['steps']) == 9 and len(flow['endpointIds']) == 9
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_agent_shop_flow_stops_without_sku_and_never_creates_order(shop_client, monkeypatch):
    server, thread, state = launch_shop(no_stock=True)
    try:
        result, _ = draft_order(shop_client, monkeypatch, state, f'http://127.0.0.1:{server.server_address[1]}', products=2)
        run = shop_client.get(f"/api/runs/{result['approvedRun']['id']}").json()
        assert run['status'] == 'failed'
        assert not state['orders']
        assert not any(method == 'POST' and path == '/api/orders' for method, path in state['calls'])
        draft = shop_client.get('/api/case-drafts', params={'batchId': result['caseCreation']['batchId']}).json()['items'][0]
        assert draft['status'] == 'failed'
        assert '有效商品不足' in draft['failureReason']
        assert not any(item['method'] == 'FLOW' for item in shop_client.get('/api/cases').json()['items'])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_agent_shop_flow_does_not_promote_http_200_business_10031(shop_client, monkeypatch):
    server, thread, state = launch_shop(unexpected_order_code=10031)
    try:
        result, _ = draft_order(shop_client, monkeypatch, state, f'http://127.0.0.1:{server.server_address[1]}', products=1)
        run = shop_client.get(f"/api/runs/{result['approvedRun']['id']}").json()
        assert run['status'] == 'failed'
        failure = run['results'][0]['steps'][5]
        assert failure['actualStatus'] == 200
        assert failure['actualBusinessCode'] == 10031
        assert '业务码 10031' in run['results'][0]['message']
        assert not state['orders']
        assert any(method == 'POST' and path == '/api/orders' for method, path in state['calls'])
        # The request is expected; the simulated service rejects it before creating an order.
        draft = shop_client.get('/api/case-drafts', params={'batchId': result['caseCreation']['batchId']}).json()['items'][0]
        assert draft['status'] == 'failed'
        assert '业务码 10031' in draft['failureReason']
        assert not any(item['method'] == 'FLOW' for item in shop_client.get('/api/cases').json()['items'])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_agent_shop_flow_rechecks_same_order_without_duplicate_creation(shop_client, monkeypatch):
    server, thread, state = launch_shop(verify_delay=1)
    try:
        result, _ = draft_order(shop_client, monkeypatch, state,
                                f'http://127.0.0.1:{server.server_address[1]}', products=1)
        run = shop_client.get(f"/api/runs/{result['approvedRun']['id']}").json()
        assert run['status'] == 'passed', run
        assert len(state['order_requests']) == 1
        assert len(state['orders']) == 1
        verify = next(step for step in run['results'][0]['steps'] if step['name'].startswith('核对订单号'))
        assert verify['actualBusinessCode'] == 0
        assert verify['recovery']['outcome'] == 'passed'
        assert [attempt['businessCode'] for attempt in verify['recovery']['attempts']] == [10031, 0]
        assert any('复测仍使用本轮已创建的订单号' in item for item in verify['evidence'])
        task = shop_client.get('/api/agent/tasks/' + result['taskId']).json()
        assert task['recoverySummary'] == {'total': 2, 'passed': 2}
        assert run['caseTotal'] == run['passCount'] == 1
        assert state['verify_reads'] == {'ORDER-1': 2}
        attachments = list(main.allure_results_dir(run['id']).glob('*-attachment.json'))
        assert any(json.loads(p.read_text()).get('recovery') == verify['recovery'] for p in attachments)
        assert shop_client.get('/api/case-drafts', params={'batchId': result['caseCreation']['batchId']}).json()['items'][0]['status'] == 'promoted'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize('reject_add', [True, False])
def test_shop_stops_when_recovery_is_exhausted(shop_client, monkeypatch, reject_add):
    server, thread, state = launch_shop(verify_delay=2, reject_all=reject_add)
    try:
        result, _ = draft_order(shop_client, monkeypatch, state,
                                f'http://127.0.0.1:{server.server_address[1]}', products=1)
        run = shop_client.get('/api/runs/' + result['approvedRun']['id']).json()
        assert run['status'] == 'failed' and run['caseTotal'] == 1
        steps = run['results'][0]['steps']
        failed = next(s for s in steps if s['outcome'] == 'failed')
        assert failed['recovery']['outcome'] == 'failed'
        assert [a['businessCode'] for a in failed['recovery']['attempts']] == [30002 if reject_add else 10031] * 2
        assert [a['skuId'] for a in state['attempted']] == [11, 22]
        assert len(state['order_requests']) == (0 if reject_add else 1)
        if reject_add:
            assert [s['outcome'] for s in steps[-2:]] == ['skipped', 'skipped']
        else:
            assert state['verify_reads'] == {'ORDER-1': 2}
        assert not shop_client.get('/api/cases').json()['items']
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_shop_plan_followup_is_scoped_to_recent_user_intent():
    from backend.agent_workbench import asks_to_draft_cases

    plan_history = [
        {'role': 'user', 'text': '自动发现有效 SKU，动态造数并编排购物车到待支付订单流程，要怎么实现？先说步骤'},
    ]
    assert asks_to_draft_cases('好的，按计划开始实施，完成后先自测一下', plan_history)
    assert not asks_to_draft_cases('好的，按计划开始实施', [{'role': 'user', 'text': '帮我看一下报告'}])
    assert not asks_to_draft_cases('好的')
