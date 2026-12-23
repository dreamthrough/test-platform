"""Per-run data discovery and assertions for the shop order recipe."""

from collections import Counter, deque
import uuid

import requests

from .diagnostics import redact_text, response_business_code
from .recovery import (INVALID_PRODUCT, MAX_PRODUCTS, POLICY, REJECTED_ADD, attempt_result,
                       record_recovery, recovery_enabled)
from .variables import VariableError, resolve_case


def positive_int(value):
    return type(value) is int and value > 0


class OrderRun:
    def __init__(self, variables, send):
        self.variables = variables
        self.send = send
        self.variables['flow.orderRequestKey'] = uuid.uuid4().hex
        self.existing_skus = set()
        self.rejected_skus = set()
        self.cart_ids = set()
        self.seen_products = set()
        self.candidates = deque()
        self.selected = {}
        self.product_by_slot = {}
        self.selectors = {}
        self.items = {}
        self.page = 0
        self.more_pages = True
        self.catalog = None
        self.selector = None
        self.inspected = 0

    def request(self, step, detail, *, recoverable=()):
        kind = step['shopAction']['kind']
        replacement = kind == 'add' and 'recovery' in detail
        if replacement:
            attempts = detail['recovery']['attempts']
            attempts.append({'attempt': 2, 'skuId': self.selected[step['shopAction']['slot']]})
        try:
            response, duration, path, secrets, _ = self.send(step)
        except requests.RequestException as error:
            if replacement:
                attempts[-1]['error'] = type(error).__name__
            detail.pop('actualStatus', None)
            detail.pop('actualBusinessCode', None)
            raise
        code = response_business_code(response)
        status = response.status_code
        detail['durationMs'] = round(detail.get('durationMs', 0) + duration, 1)
        path = redact_text(path, secrets)
        detail.update(path=path, actualStatus=status, actualBusinessCode=code)
        if replacement:
            attempts[-1].update(attempt_result(response, secrets))
        else:
            record_recovery(detail, response, passed=False)
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if (status, code) in recoverable:
            detail['evidence'].append(f'{path} 返回 HTTP {status}、业务码 {code}，放弃该候选')
            return None
        if status != step['expectedStatus'] or type(code) is not int or code != 0:
            raise VariableError(f'HTTP {status}，预期 {step["expectedStatus"]}；业务码 {code}，预期 0')
        if not isinstance(payload, dict) or 'data' not in payload:
            raise VariableError('成功响应缺少 data')
        # Dynamic shop responses can contain personal details (addresses, order items).
        # Reports keep only the assertions/evidence needed to explain the outcome.
        return payload

    def read_page(self, detail):
        if self.page >= 5:
            raise VariableError('已读取 5 页商品，仍缺少满足条件的不同商品')
        self.page += 1
        step = {**self.catalog, 'query': {**self.catalog['query'], 'page': self.page}}
        data = self.request(step, detail)['data']
        rows = data.get('list') if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise VariableError('商品列表缺少 data.list')
        for row in rows:
            if not isinstance(row, dict) or not positive_int(row.get('id')) or row.get('status') != 1:
                continue
            if row['id'] not in self.seen_products:
                self.seen_products.add(row['id'])
                self.candidates.append(row['id'])
        pagination = data.get('pagination') or {}
        total = pagination.get('totalPages') if isinstance(pagination, dict) else None
        self.more_pages = bool(rows and positive_int(total) and self.page < total)
        detail['evidence'].append(f'商品列表第 {self.page} 页，读取 {len(rows)} 个商品')

    def select(self, step, detail, slot, quantity):
        while self.candidates or self.more_pages:
            if not self.candidates:
                self.read_page(detail)
                continue
            if self.inspected >= MAX_PRODUCTS:
                raise VariableError(f'已检查 {MAX_PRODUCTS} 个商品，仍缺少可用 SKU')
            product = self.candidates.popleft()
            self.inspected += 1
            self.variables['flow.candidateId'] = product
            payload = self.request(step, detail, recoverable=INVALID_PRODUCT)
            if payload is None:
                continue
            data = payload['data']
            if not isinstance(data, dict) or data.get('id') != product or not positive_int(data.get('id')):
                raise VariableError('商品详情返回的商品 ID 与查询不一致')
            if (data.get('status') == 1 and not isinstance(data['status'], bool)
                    and data['id'] not in self.product_by_slot.values() and isinstance(data.get('skus'), list)):
                for sku in data['skus']:
                    if not isinstance(sku, dict):
                        continue
                    sku_id, stock = sku.get('skuId'), sku.get('stock')
                    if (positive_int(sku_id) and positive_int(stock) and stock >= quantity
                            and sku_id not in self.existing_skus and sku_id not in self.rejected_skus
                            and sku_id not in self.selected.values()):
                        self.selected[slot] = sku_id
                        self.product_by_slot[slot] = product
                        self.variables[f'flow.skuId{slot}'] = sku_id
                        detail['evidence'].append(f'商品 {product} 在售，SKU {sku_id} 库存 {stock}，需求 {quantity}')
                        return
            detail['evidence'].append(f'跳过商品 {product}，缺少符合库存和购物车条件的在售 SKU')
        raise VariableError(f'有效商品不足，无法为第 {slot} 项选择库存 ≥ {quantity} 的独立商品')

    def execute(self, step, detail):
        kind, slot, quantity = (step['shopAction'][key] for key in ('kind', 'slot', 'quantity'))
        if kind == 'catalog':
            self.catalog = step
            self.read_page(detail)
        elif kind == 'select':
            self.selector = step
            self.selectors[slot] = step
            self.select(step, detail, slot, quantity)
        elif kind == 'address':
            # Agent reads already include an empty-address retry in the same request budget.
            limit = 1 if recovery_enabled() else 2
            for attempt in range(limit):
                rows = self.request(step, detail)['data']
                if not isinstance(rows, list):
                    raise VariableError('地址响应 data 应为数组')
                valid = [row for row in rows if isinstance(row, dict) and positive_int(row.get('id'))]
                if valid:
                    address = next((row for row in valid if row.get('isDefault') is True), valid[0])
                    self.variables['flow.addressId'] = address['id']
                    detail['evidence'].append(f'当前账号地址列表返回有效地址 ID {address["id"]}')
                    return
                if attempt + 1 < limit:
                    detail['evidence'].append('未找到有效地址，重新查询当前账号地址')
            raise VariableError('当前账号没有可用收货地址')
        elif kind == 'cart':
            data = self.request(step, detail)['data']
            rows = data.get('items') if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise VariableError('无法确认当前购物车内容')
            for row in rows:
                if not isinstance(row, dict) or not all(positive_int(row.get(k)) for k in ('skuId', 'cartItemId')):
                    raise VariableError('已有购物车项缺少有效 ID，停止选品')
                self.existing_skus.add(row['skuId'])
                self.cart_ids.add(row['cartItemId'])
            detail['evidence'].append(f'已排除当前购物车的 {len(rows)} 项')
        elif kind == 'add':
            payload = self.request(step, detail, recoverable=REJECTED_ADD)
            if payload is None:
                rejected = self.selected[slot]
                self.rejected_skus.add(rejected)
                detail['recovery'] = {'policy': POLICY, 'strategy': '加购被明确拒绝，重新选择 SKU',
                                      'attempts': [{'attempt': 1, 'status': detail['actualStatus'],
                                                    'businessCode': detail['actualBusinessCode'], 'skuId': rejected}]}
                # Isolate candidate GET diagnostics from the POST status and attempt count.
                selection = {'evidence': detail['evidence']}
                try:
                    self.select(self.selectors[slot], selection, slot, quantity)
                except requests.RequestException as error:
                    record_recovery(selection, error, passed=False)
                    error._agent_recovery_attempts = None
                    raise
                finally:
                    detail['durationMs'] = round(detail['durationMs'] + selection.get('durationMs', 0), 1)
                    if selection.get('recovery'):
                        detail['recovery']['selectionAttempts'] = selection['recovery']['attempts']
                detail['evidence'].append(f'加购被拒绝后将 SKU {rejected} 替换为 {self.selected[slot]}')
                # Resolve the original approved template again with the replacement SKU.
                payload = self.request(step, detail)
            data = payload['data']
            if not isinstance(data, dict) or not positive_int(data.get('cartItemId')):
                raise VariableError('加购响应缺少有效整数 cartItemId')
            if data['cartItemId'] in self.cart_ids:
                raise VariableError('加购返回了已有或重复的购物车项')
            if not all(positive_int(data.get(k)) for k in ('skuId', 'quantity')) or (
                    data['skuId'], data['quantity']) != (self.selected[slot], quantity):
                raise VariableError('加购响应的 SKU 或数量与本次请求不一致')
            self.cart_ids.add(data['cartItemId'])
            self.items[data['skuId']] = quantity
            self.variables[f'flow.cartItemId{slot}'] = data['cartItemId']
            detail['evidence'].append(f'SKU {data["skuId"]} × {quantity} → 购物车项 {data["cartItemId"]}')
        elif kind == 'create':
            body = resolve_case(step, self.variables)['body']
            detail['evidence'].append(f'使用本轮购物车项 {body["cartItemIds"]}、地址 {body["addressId"]}')
            data = self.request(step, detail)['data']
            order = data.get('orderNo') if isinstance(data, dict) else None
            if not isinstance(order, str) or not order.strip():
                raise VariableError('创建订单响应缺少有效 orderNo')
            self.variables['flow.orderNo'] = order
            detail['evidence'].append(f'创建订单 {order}')
        elif kind == 'verify':
            data = self.request(step, detail)['data']
            if 'recovery' in detail:
                detail['evidence'].append(f"复测仍使用本轮已创建的订单号 {self.variables['flow.orderNo']}")
            if not isinstance(data, dict) or data.get('orderNo') != self.variables['flow.orderNo']:
                raise VariableError('订单详情与本次创建的订单号不一致')
            if data.get('status') != 'PENDING_PAYMENT':
                raise VariableError(f'订单状态 {data.get("status")}，预期 PENDING_PAYMENT')
            rows = data.get('items')
            if not isinstance(rows, list) or any(not isinstance(row, dict) or not all(
                    positive_int(row.get(k)) for k in ('skuId', 'quantity')) for row in rows):
                raise VariableError('订单商品明细格式无效')
            if Counter((r['skuId'], r['quantity']) for r in rows) != Counter(self.items.items()):
                raise VariableError('订单商品明细与本次加购的 SKU、数量不一致')
            detail['evidence'].append(f'订单号一致，状态 PENDING_PAYMENT，{len(rows)} 项明细一致')
        elif kind == 'cancel':
            self.request(step, detail)
            detail['evidence'].append('已取消本轮创建并核验的订单')
