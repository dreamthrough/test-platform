"""Compile the imported shop contract into a replayable unpaid-order flow."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class OrderPlan(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    products: int = Field(ge=1, le=10, strict=True)
    quantity: int = Field(ge=1, le=99, strict=True)
    cancelAfterCheck: bool = Field(default=False, strict=True)


def asks_for_order_flow(goal: str) -> bool:
    query = ''.join(ch.casefold() for ch in goal if ch.isalnum())
    purpose = any(term in query for term in ('下单', '创建订单', '订单流程', '业务流', '购物车'))
    discovery = any(term in query for term in ('有效sku', '有效商品', '自动造数', '获取sku', '动态sku', '加购'))
    return purpose and discovery


class ShopAction(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    kind: Literal['cart', 'address', 'catalog', 'select', 'add', 'create', 'verify', 'cancel']
    slot: int = Field(default=1, ge=1, le=10)
    quantity: int = Field(default=1, ge=1, le=99)


ROUTES = {
    'cart': ('GET', '/api/cart'),
    'address': ('GET', '/api/user/addresses'),
    'catalog': ('GET', '/api/products'),
    'select': ('GET', '/api/products/{product_id}'),
    'add': ('POST', '/api/cart/items'),
    'create': ('POST', '/api/orders'),
    'verify': ('GET', '/api/orders/{order_no}'),
    'cancel': ('PUT', '/api/orders/{order_no}/cancel'),
}


def ref(name):
    return '${flow.' + name + '}'


def output_names(action):
    kind, slot = action['kind'], action['slot']
    return {'address': ['addressId'], 'select': [f'skuId{slot}'], 'add': [f'cartItemId{slot}'],
            'create': ['orderNo']}.get(kind, [])


def schema_path(schema, parts):
    if not parts:
        return True
    if not isinstance(schema, dict):
        return False
    for key in ('oneOf', 'anyOf', 'allOf'):
        if any(schema_path(branch, parts) for branch in schema.get(key, [])):
            return True
    name, *tail = parts
    child = schema.get('items') if name == '*' else schema.get('properties', {}).get(name)
    return isinstance(child, dict) and schema_path(child, tail)


RESPONSE_FIELDS = {
    'cart': ['data.items.*.skuId', 'data.items.*.cartItemId'], 'address': ['data.*.id'],
    'catalog': ['data.list.*.id', 'data.pagination.totalPages'], 'select': ['data.id', 'data.status', 'data.skus.*.skuId', 'data.skus.*.stock'],
    'add': ['data.cartItemId', 'data.skuId', 'data.quantity'], 'create': ['data.orderNo'],
    'verify': ['data.orderNo', 'data.status', 'data.items.*.skuId', 'data.items.*.quantity'], 'cancel': [],
}


def compile_order_steps(plan, endpoints, positive_status, business_codes):
    catalog = {(e['method'], e['path']): e for e in endpoints}
    steps, ids = [], []

    def append(kind, name, *, slot=1, **settings):
        route = ROUTES[kind]
        endpoint = catalog.get(route)
        if not endpoint:
            raise ValueError(f'同一接口文档缺少 {" ".join(route)}')
        status = positive_status(endpoint)
        response = endpoint['responses'].get(str(status), {})
        schema = response.get('x-success-schema') or response.get('content', {}).get('application/json', {}).get('schema', {})
        if business_codes(endpoint['responses'], status, positive=kind != 'cancel') != [0]:
            raise ValueError(f'{name}缺少明确的成功业务码 0')
        for path in RESPONSE_FIELDS[kind]:
            if not schema_path(schema, path.split('.')):
                raise ValueError(f'{name}的成功响应缺少字段 {path}')
        if (body := settings.get('body')) is not None:
            schema = (endpoint.get('body') or {}).get('schema') or {}
            if not set(body) <= schema.get('properties', {}).keys() or not set(schema.get('required', [])) <= body.keys():
                raise ValueError(f'{name}的请求体与接口文档不匹配')
        step = {'method': route[0], 'path': route[1], 'name': name, 'endpointId': endpoint['id'], 'expectedStatus': status,
                'expectedBusinessCodes': [0], 'shopAction': {'kind': kind, 'slot': slot, 'quantity': plan.quantity}, **settings}
        steps.append(step)
        ids.append(endpoint['id'])

    append('address', '获取当前账号的有效收货地址')
    append('cart', '记录当前购物车，排除已有 SKU')
    append('catalog', '分页发现候选商品', query={'page': 1})
    slots = range(1, plan.products + 1)
    for i in slots:
        append('select', f'筛选第 {i} 个不同商品的在售 SKU', slot=i, pathValues={'product_id': ref('candidateId')})
    for i in slots:
        append('add', f'加购第 {i} 个商品并提取购物车项', slot=i, body={'skuId': ref(f'skuId{i}'), 'quantity': plan.quantity})
    order_body = {'cartItemIds': [ref(f'cartItemId{i}') for i in slots], 'addressId': ref('addressId')}
    append('create', '使用本次购物车项创建订单', body=order_body)
    create = catalog[ROUTES['create']]
    idempotency = next((p for p in create['params'] if p['name'].lower() == 'idempotency-key' and p['in'] == 'header'), None)
    append('verify', '核对订单号、商品明细和待支付状态', pathValues={'order_no': ref('orderNo')})
    if idempotency:
        steps[-2]['headers'] = {'Idempotency-Key': ref('orderRequestKey')}
    if plan.cancelAfterCheck:
        append('cancel', '取消本次已核验的订单', pathValues={'order_no': ref('orderNo')})
    return steps, ids
