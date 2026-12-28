"""Deterministic quality audit, contract coverage gap scanning, and failure clustering."""
from __future__ import annotations

import json
import re
from typing import Any

from .dependencies import _dedupe_preferred_endpoints, extract_response_fields
from .openapi import documented_error_scenarios

_NON_INT_CASE_RE = re.compile(r"非整数|非数字|类型错误|格式错误|非法.*id|invalid.*id", re.I)
_NOT_FOUND_CASE_RE = re.compile(r"不存在|未找到|not.?found", re.I)
_MISSING_AUTH_RE = re.compile(r"缺少|未认证|未登录|无令牌|无凭证|missing|without|unauth|10011", re.I)
_OTHER_AUTH_RE = re.compile(r"过期|无效|禁用|锁定|角色|无权限|越权|expired|invalid|disabled|locked|forbidden|10012|10013|10021|20004|20005", re.I)


def _has_effective_business_assertion(case: dict[str, Any]) -> bool:
    assertions = case.get("assertions") or []
    if assertions:
        return True
    if case.get("expectedBusinessCodes"):
        return True
    return False


def _case_business_codes(case: dict[str, Any]) -> set[str]:
    codes: set[str] = set()
    for c in case.get("expectedBusinessCodes") or []:
        if c is not None and not isinstance(c, bool):
            codes.add(str(c))
    for a in case.get("assertions") or []:
        if not isinstance(a, dict) or a.get("type") != "jsonpath":
            continue
        target = str(a.get("target") or a.get("path") or "").strip()
        if target in {"$.code", "$.errCode", "$.errorCode"} and a.get("operator") == "eq":
            exp = a.get("expected")
            if exp is not None and not isinstance(exp, bool):
                codes.add(str(exp))
    return codes


def audit_cases_quality(
    cases: list[dict[str, Any]],
    endpoints_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Review cases across 5 dimensions and classify each as ready / needs_fix / invalid."""
    items: list[dict[str, Any]] = []
    seen_sigs: dict[tuple[Any, ...], str] = {}
    counts = {"ready": 0, "needs_fix": 0, "invalid": 0, "unverified": 0}
    score_sum = 0

    for case in cases:
        cid = str(case.get("id") or "")
        name = str(case.get("name") or "")
        method = str(case.get("method") or "").upper()
        path = str(case.get("path") or "")
        category = str(case.get("category") or "")
        expected_status = int(case.get("expectedStatus") or 200)
        path_values = case.get("pathValues") if isinstance(case.get("pathValues"), dict) else {}
        assertions = case.get("assertions") if isinstance(case.get("assertions"), list) else []
        ep = endpoints_by_id.get(str(case.get("endpointId") or ""))

        score = 100
        issues: list[dict[str, str]] = []

        # 1. Business assertion completeness (avoid "green because HTTP 200 only")
        has_biz = _has_effective_business_assertion(case)
        if not has_biz:
            score -= 20
            counts["unverified"] += 1
            issues.append({
                "code": "missing_business_assertion",
                "severity": "warn",
                "message": "仅校验 HTTP 状态码，缺少业务码 ($.code) 或响应字段断言（易产生假绿灯）",
            })

        # 2. Negative path param precondition check
        if ep and method != "FLOW":
            ep_path_params = [p for p in (ep.get("params") or []) if isinstance(p, dict) and p.get("in") == "path" and p.get("name")]
            if ep_path_params:
                if expected_status in (400, 422) and _NON_INT_CASE_RE.search(name):
                    for pp in ep_path_params:
                        pschema = pp.get("schema") or pp
                        val = str(path_values.get(pp["name"], "")).strip()
                        if isinstance(pschema, dict) and pschema.get("type") in {"integer", "number"} and re.fullmatch(r"-?\d+", val):
                            score -= 35
                            issues.append({
                                "code": "invalid_negative_path_value",
                                "severity": "error",
                                "message": f"用例意图为非整数校验，但路径参数 {pp['name']} 仍是整数 `{val}`，应改为如 `abc`",
                            })
                if expected_status == 404 and _NOT_FOUND_CASE_RE.search(name):
                    for pp in ep_path_params:
                        val = str(path_values.get(pp["name"], "")).strip()
                        if val in {"", "1"}:
                            score -= 25
                            issues.append({
                                "code": "suspicious_404_path_value",
                                "severity": "warn",
                                "message": f"404 不存在用例的路径参数 {pp['name']} 仍为 `{val or '空'}`，建议改为 `999999999`",
                            })

        # 3. authOverride misuse check
        if case.get("authOverride") == "none" and _OTHER_AUTH_RE.search(name) and not _MISSING_AUTH_RE.search(name):
            score -= 30
            issues.append({
                "code": "auth_override_misuse",
                "severity": "error",
                "message": "该用例并非“缺少认证”，但不应设置 authOverride=none（否则会变成未认证 10011）",
            })

        # 4. Response wrapper $.data.* check
        if ep and assertions:
            json_paths = {f["jsonPath"] for f in extract_response_fields(ep)}
            if json_paths:
                for a in assertions:
                    if not isinstance(a, dict) or a.get("type") != "jsonpath":
                        continue
                    target = str(a.get("target") or a.get("path") or "").strip()
                    if target.startswith("$.") and not target.startswith("$.data.") and target not in json_paths:
                        candidate = "$.data." + target[2:]
                        if candidate in json_paths:
                            score -= 25
                            issues.append({
                                "code": "root_jsonpath_mismatch",
                                "severity": "error",
                                "message": f"断言路径 `{target}` 应改为 `{candidate}`（响应字段包裹在 data 对象下）",
                            })

        # 5. Duplicate signature check
        codes_sig = tuple(sorted(_case_business_codes(case)))
        body_sig = json.dumps(case.get("body"), sort_keys=True, ensure_ascii=False)
        path_sig = json.dumps(path_values, sort_keys=True, ensure_ascii=False)
        sig = (method, path, expected_status, codes_sig, body_sig, path_sig, case.get("authOverride") or "")
        if sig in seen_sigs:
            score -= 20
            issues.append({
                "code": "duplicate_case",
                "severity": "warn",
                "message": f"与用例 `{seen_sigs[sig]}` 的请求签名和预期高度重复",
            })
        else:
            seen_sigs[sig] = cid

        score = max(0, min(100, score))
        score_sum += score
        if any(i["severity"] == "error" for i in issues):
            verdict = "invalid"
        elif issues:
            verdict = "needs_fix"
        else:
            verdict = "ready"
        counts[verdict] += 1

        items.append({
            "caseId": cid,
            "name": name,
            "category": category,
            "method": method,
            "path": path,
            "expectedStatus": expected_status,
            "score": score,
            "verdict": verdict,
            "issues": issues,
        })

    items.sort(key=lambda x: ({"invalid": 0, "needs_fix": 1, "ready": 2}[x["verdict"]], x["score"]))
    total = len(cases)
    return {
        "summary": {
            "total": total,
            "ready": counts["ready"],
            "needsFix": counts["needs_fix"],
            "invalid": counts["invalid"],
            "unverified": counts["unverified"],
            "avgScore": round(score_sum / total, 1) if total else 100.0,
        },
        "items": items[:100],
    }


def scan_coverage_gaps(
    endpoints: list[dict[str, Any]],
    cases: list[dict[str, Any]],
    spec_types: dict[int, str] | None = None,
) -> dict[str, Any]:
    """Compare OpenAPI endpoints & documented error codes against existing test cases."""
    active_eps = _dedupe_preferred_endpoints(endpoints, spec_types or {})
    cases_by_ep: dict[str, list[dict[str, Any]]] = {}
    cases_by_route: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for c in cases:
        eid = str(c.get("endpointId") or "")
        if eid:
            cases_by_ep.setdefault(eid, []).append(c)
        cases_by_route.setdefault((str(c.get("method") or "").upper(), str(c.get("path") or "")), []).append(c)

    uncovered: list[dict[str, Any]] = []
    missing_negative: list[dict[str, Any]] = []
    missing_error_codes: list[dict[str, Any]] = []
    covered_count = 0
    total_doc_codes = 0
    covered_doc_codes = 0

    for ep in active_eps:
        eid = ep["id"]
        route_key = (ep["method"], ep["path"])
        matched = cases_by_ep.get(eid) or cases_by_route.get(route_key) or []
        if not matched:
            uncovered.append({
                "endpointId": eid,
                "method": ep["method"],
                "path": ep["path"],
                "summary": ep.get("summary") or "",
                "tags": ep.get("tags") or [],
            })
        else:
            covered_count += 1
            has_neg = any(c.get("category") in {"参数校验", "权限校验", "异常处理"} or int(c.get("expectedStatus") or 200) >= 400 for c in matched)
            if not has_neg:
                missing_negative.append({
                    "endpointId": eid,
                    "method": ep["method"],
                    "path": ep["path"],
                    "summary": ep.get("summary") or "",
                    "caseCount": len(matched),
                })

        covered_pairs: set[tuple[int, str]] = set()
        for c in matched:
            st = int(c.get("expectedStatus") or 200)
            for code_str in _case_business_codes(c):
                covered_pairs.add((st, code_str))

        for sc in documented_error_scenarios(ep):
            code = sc.get("code")
            if code is None:
                continue
            status = int(sc["status"])
            total_doc_codes += 1
            if (status, str(code)) in covered_pairs:
                covered_doc_codes += 1
            else:
                missing_error_codes.append({
                    "endpointId": eid,
                    "method": ep["method"],
                    "path": ep["path"],
                    "summary": ep.get("summary") or "",
                    "status": status,
                    "code": code,
                    "condition": sc.get("condition") or sc.get("messageExample") or "",
                })

    total_eps = len(active_eps)
    return {
        "summary": {
            "totalEndpoints": total_eps,
            "coveredEndpoints": covered_count,
            "uncoveredCount": len(uncovered),
            "coverageRate": round(covered_count * 100.0 / total_eps, 1) if total_eps else 0.0,
            "missingNegativeCount": len(missing_negative),
            "documentedErrorCodes": total_doc_codes,
            "coveredErrorCodes": covered_doc_codes,
            "missingErrorCodeCount": len(missing_error_codes),
        },
        "uncoveredEndpoints": uncovered[:50],
        "missingNegativeEndpoints": missing_negative[:50],
        "missingErrorCodes": missing_error_codes[:80],
    }


def cluster_run_failures(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group failed/error run items by deterministic root-cause fingerprint."""
    clusters: dict[str, dict[str, Any]] = {}

    for item in results:
        if not isinstance(item, dict) or item.get("outcome") not in ("failed", "error"):
            continue
        actual_status = item.get("actualStatus")
        expected_status = item.get("expectedStatus")
        biz_code = item.get("actualBusinessCode")
        assertions = [a for a in (item.get("assertionResults") or []) if isinstance(a, dict) and not a.get("passed")]
        msg = str(item.get("message") or "")

        if actual_status in (401, 403) and actual_status != expected_status:
            fp = f"auth:{actual_status}:{biz_code}"
            kind = "auth_error"
            label = f"鉴权/权限拒绝（HTTP {actual_status}{f' / code={biz_code}' if biz_code is not None else ''}）"
        elif isinstance(actual_status, int) and actual_status >= 500 and actual_status != expected_status:
            fp = f"server:{actual_status}:{biz_code}"
            kind = "server_error"
            label = f"服务端异常（HTTP {actual_status}{f' / code={biz_code}' if biz_code is not None else ''}）"
        elif assertions and any("不存在" in str(a.get("message") or "") and str(a.get("target") or "").startswith("$.") and not str(a.get("target") or "").startswith("$.data.") for a in assertions):
            fp = "assert:wrapper_path"
            kind = "assertion_path"
            label = "断言路径疑似缺少 $.data.* 包裹"
        elif assertions:
            first_a = assertions[0]
            fp = f"assert:{first_a.get('type')}:{first_a.get('operator')}"
            kind = "assertion_mismatch"
            label = f"断言不符（{first_a.get('type')} / {first_a.get('operator')}）"
        elif item.get("missingFields"):
            fp = "preflight:missing_fields"
            kind = "preflight"
            label = "执行前缺少必填字段或环境变量"
        elif actual_status is not None and expected_status is not None and actual_status != expected_status:
            fp = f"status:{expected_status}->{actual_status}:{biz_code}"
            kind = "status_mismatch"
            label = f"状态码不符（实际 {actual_status} / 预期 {expected_status}）"
        else:
            short = re.sub(r"\d+", "#", msg)[:40] or "unknown"
            fp = f"other:{short}"
            kind = "other"
            label = msg[:60] or "其他执行失败"

        bucket = clusters.get(fp)
        if bucket is None:
            bucket = {
                "fingerprint": fp,
                "kind": kind,
                "label": label,
                "count": 0,
                "cases": [],
            }
            clusters[fp] = bucket
        bucket["count"] += 1
        if len(bucket["cases"]) < 5:
            bucket["cases"].append(str(item.get("name") or item.get("path") or ""))

    return sorted(clusters.values(), key=lambda c: -c["count"])


def build_run_receipt(results: list[dict[str, Any]], *, case_total: int = 0) -> dict[str, Any]:
    """Compute a verifiable execution receipt separating unverified (zero-assertion) passes."""
    passed = 0
    failed = 0
    skipped = 0
    unverified = 0
    for item in results:
        if not isinstance(item, dict):
            continue
        outcome = item.get("outcome")
        if outcome == "passed":
            passed += 1
            if not (item.get("assertionResults") or item.get("expectedBusinessCodes")):
                unverified += 1
        elif outcome in ("failed", "error"):
            failed += 1
        elif outcome == "skipped":
            skipped += 1
    total = max(case_total, passed + failed + skipped)
    verified_passed = max(0, passed - unverified)
    return {
        "total": total,
        "passed": passed,
        "verifiedPassed": verified_passed,
        "unverified": unverified,
        "failed": failed,
        "skipped": skipped,
        "emptyRun": total == 0,
        "effectivePassRate": round(verified_passed * 100.0 / total, 1) if total else 0.0,
    }


def score_candidate_case(
    case: dict[str, Any],
    endpoint: dict[str, Any] | None = None,
    *,
    threshold: float = 0.90,
) -> dict[str, Any]:
    """Evolution gate scorer for AI-generated candidate cases (rejects HTTP-only weak candidates)."""
    score = 0.60  # Baseline for valid executable request + expectedStatus
    reasons: list[str] = ["基础请求与 HTTP 状态码预期 (+0.60)"]

    assertions = case.get("assertions") if isinstance(case.get("assertions"), list) else []
    has_code = any(
        isinstance(a, dict) and a.get("type") == "jsonpath"
        and str(a.get("target") or a.get("path") or "").strip() in {"$.code", "$.errCode", "$.errorCode"}
        for a in assertions
    )
    has_field = any(
        isinstance(a, dict) and a.get("type") == "jsonpath"
        and str(a.get("target") or a.get("path") or "").strip() not in {"$.code", "$.errCode", "$.errorCode", ""}
        for a in assertions
    )
    if has_code:
        score += 0.20
        reasons.append("包含业务码 $.code 断言 (+0.20)")
    if has_field:
        score += 0.12
        reasons.append("包含业务字段 JSONPath 断言 (+0.12)")
    if any(isinstance(a, dict) and a.get("type") in {"header", "latency_ms", "schema"} for a in assertions):
        score += 0.05
        reasons.append("包含非功能/Schema/响应头断言 (+0.05)")

    # Reuse single-case quality audit to penalize broken preconditions or wrapper bugs
    if endpoint is not None:
        audit = audit_cases_quality([case], {endpoint.get("id", ""): endpoint})
        if audit["items"]:
            for iss in audit["items"][0]["issues"]:
                if iss["severity"] == "error":
                    score -= 0.30
                    reasons.append(f"硬性缺陷：{iss['message']} (-0.30)")

    score = round(max(0.0, min(1.0, score)), 2)
    accepted = score >= threshold
    return {
        "score": score,
        "threshold": threshold,
        "accepted": accepted,
        "decision": "accept" if accepted else "reject",
        "reasons": reasons,
    }

