"""Bounded request recovery shared by task previews and the pytest worker."""
import os
import time

import requests

from .diagnostics import redact_text, response_business_code


POLICY = 'safe-read-v1'
READ_METHODS = ('GET', 'HEAD', 'OPTIONS')
GATEWAYS = (502, 503, 504)
MAX_ATTEMPTS = 2
DELAY_MS = 250
ORDER_PENDING_CODE = 10031
INVALID_PRODUCT = ((200, 20002), (404, 10031))
REJECTED_ADD = ((200, 20002), (409, 30002))
MAX_PRODUCTS = 50

AUTOMATIC_RETEST_POLICY = {
    'enabled': True, 'policy': POLICY, 'maxAttemptsPerStep': MAX_ATTEMPTS, 'delayMs': DELAY_MS,
    'safeMethods': list(READ_METHODS), 'gatewayStatuses': list(GATEWAYS),
    'candidateSelectionCodes': [pair[1] for pair in INVALID_PRODUCT],
    'addItemRejectionCodes': [pair[1] for pair in REJECTED_ADD],
    'orderVerificationStatuses': [404], 'orderVerificationCodes': [ORDER_PENDING_CODE],
    'writeMethodsRetried': False, 'revalidateAssertions': True,
}


def recovery_enabled():
    return os.environ.get('AGENT_RECOVERY_POLICY') == POLICY


def step_recovery(step):
    kind = (step.get('shopAction') or {}).get('kind')
    if kind == 'add':
        return {'policy': POLICY, 'maxAttempts': 1, 'maxReplacements': 1,
                'httpStatuses': [status for status, _ in REJECTED_ADD],
                'businessCodes': [code for _, code in REJECTED_ADD],
                'remediation': '仅当加购被明确拒绝（200 / 20002 或 409 / 30002）时换 SKU 再加购一次'}
    if step['method'].upper() not in READ_METHODS or int(step.get('expectedStatus', 200)) in GATEWAYS:
        return None
    rule = {'policy': POLICY, 'maxAttempts': MAX_ATTEMPTS, 'httpStatuses': list(GATEWAYS),
            'businessCodes': [], 'remediation': '使用原请求重新读取并复核断言'}
    if kind == 'select':
        rule.update(businessCodes=[code for _, code in INVALID_PRODUCT],
                    remediation=f'跳过无效商品，全流程最多检查 {MAX_PRODUCTS} 个候选')
        rule['httpStatuses'].append(404)
    elif kind == 'verify':
        rule.update(businessCodes=[ORDER_PENDING_CODE], postconditionLookup=True,
                    remediation='详情暂未就绪时使用同一订单号重查，再校验订单号、状态和明细')
        rule['httpStatuses'].append(404)
    elif kind == 'address':
        rule['remediation'] = '地址列表缺少有效地址时也可重新查询一次'
    return rule


def retry_reason(step, response, agent):
    status = response.status_code
    if status in GATEWAYS and status != int(step.get('expectedStatus', 200)):
        return '网关暂时不可用'
    kind = (step.get('shopAction') or {}).get('kind')
    if agent and kind == 'verify' and (status == 404 or (
            status == step['expectedStatus'] and str(response_business_code(response)) == str(ORDER_PENDING_CODE))):
        return '订单详情暂未就绪，使用原订单号重查'
    if agent and kind == 'address' and status == step['expectedStatus'] and response_business_code(response) == 0:
        rows = response.json().get('data')
        if isinstance(rows, list) and not any(isinstance(row, dict) and type(row.get('id')) is int and row['id'] > 0
                                              for row in rows):
            return '当前账号暂未查到有效地址'
    return None


def attempt_result(response, secrets):
    item = {'status': response.status_code}
    code = response_business_code(response)
    if code is not None:
        item['businessCode'] = redact_text(code, secrets)[:120] if isinstance(code, str) else code
    return item


def send_with_recovery(step, send, secrets):
    agent = recovery_enabled()
    # Manual shop flows already had one transient GET retry. Keep that path,
    # but never nest it inside an approved Agent retry.
    legacy_read = not agent and step.get('shopAction') and step['method'] == 'GET'
    if not legacy_read and (not agent or step['method'].upper() not in READ_METHODS or not step_recovery(step)):
        return send()
    attempts = []
    reason = None
    for number in range(1, MAX_ATTEMPTS + 1):
        if number > 1 and agent:
            time.sleep(DELAY_MS / 1000)
        try:
            response = send()
        except requests.RequestException as error:
            attempts.append({'attempt': number, 'error': type(error).__name__})
            if (number < MAX_ATTEMPTS and isinstance(error, (requests.ConnectionError, requests.Timeout))
                    and not isinstance(error, requests.exceptions.SSLError)):
                reason = '连接中断或请求超时'
                continue
            if number > 1:
                error._agent_recovery_attempts = attempts
                error._agent_recovery_reason = reason
            raise
        if number == 1:
            reason = retry_reason(step, response, agent)
            if reason is None:
                return response
            attempts.append({'attempt': number, **attempt_result(response, secrets)})
            continue
        attempts.append({'attempt': number, **attempt_result(response, secrets)})
        response._agent_recovery_attempts = attempts
        response._agent_recovery_reason = reason
        return response


def record_recovery(result, source, *, passed):
    attempts = getattr(source, '_agent_recovery_attempts', None)
    if not attempts:
        return
    reason = getattr(source, '_agent_recovery_reason', '读取请求异常')
    recovery = result.setdefault('recovery', {'policy': POLICY, 'strategy': reason, 'attempts': []})
    for item in attempts:
        recovery['attempts'].append({**item, 'attempt': len(recovery['attempts']) + 1})
    recovery['outcome'] = 'passed' if passed else 'failed'
