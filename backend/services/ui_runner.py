"""Playwright UI Automation execution engine with graceful degradation and locator self-healing."""
from __future__ import annotations

import base64
import importlib.util
import json
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import urljoin


SUPPORTED_ACTIONS = {
    "goto",
    "click",
    "fill",
    "press",
    "select",
    "wait",
    "assert_text",
    "assert_visible",
    "assert_url",
    "screenshot",
}

_VAR_RE = re.compile(r"\$\{([A-Za-z0-9_.-]+)\}")


def check_playwright_runtime() -> dict[str, Any]:
    """Detect whether Python playwright package is installed without crashing."""
    spec = importlib.util.find_spec("playwright")
    installed = spec is not None
    return {
        "installed": installed,
        "engine": "playwright",
        "browser": "chromium",
        "installCommand": ".venv/bin/python -m pip install playwright && .venv/bin/python -m playwright install chromium",
        "message": (
            "Playwright 已就绪，可直接执行无头浏览器 UI 自动化用例。"
            if installed
            else "当前环境尚未安装 playwright Python 包。您仍可正常维护页面对象、元素库与 AI 生成用例；如需本机真实执行，请运行 installCommand。"
        ),
    }


def _sub_vars(value: str, variables: dict[str, str]) -> str:
    if not value:
        return ""
    return _VAR_RE.sub(lambda m: str(variables.get(m.group(1), m.group(0))), str(value))


def generate_ui_steps_from_goal(
    goal: str,
    *,
    start_url: str = "/",
    elements: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Generate structured Playwright UI step DSL from a natural-language goal using real explored elements when available."""
    text = (goal or "").strip()
    effective_url = (start_url or "/").strip()
    if effective_url == "/":
        m_url = re.search(r"https?://[^\s,，;；\"')]+", text)
        if m_url:
            effective_url = m_url.group(0)
    steps: list[dict[str, Any]] = [
        {"action": "goto", "target": effective_url, "value": "", "description": f"打开目标页面 {effective_url}"},
    ]
    lower = text.lower()
    if any(k in lower for k in ("登录", "login", "sign in", "账号")):
        steps.extend([
            {
                "action": "fill",
                "locatorType": "css",
                "target": 'input[type="text"], input[name*="user"], input[name*="account"], input[type="email"]',
                "fallbackLocators": ["placeholder=账号", "placeholder=用户名", "role=textbox"],
                "value": "${login_account}",
                "description": "输入登录账号（复用环境变量 login_account）",
            },
            {
                "action": "fill",
                "locatorType": "css",
                "target": 'input[type="password"]',
                "fallbackLocators": ["placeholder=密码"],
                "value": "${login_password}",
                "description": "输入登录密码（复用环境变量 login_password）",
            },
            {
                "action": "click",
                "locatorType": "css",
                "target": 'button[type="submit"], button:has-text("登录")',
                "fallbackLocators": ["text=登录", "text=Sign in"],
                "value": "",
                "description": "点击登录按钮",
            },
            {
                "action": "assert_url",
                "target": "",
                "value": ".*",
                "description": "校验登录后页面正常跳转",
            },
        ])
    elif any(k in lower for k in ("搜索", "查询", "search")):
        search_el = next(
            (e for e in (elements or []) if any(k in f"{e.get('name', '')} {e.get('locatorValue', '')}".lower() for k in ("search", "搜索", "查询"))),
            None,
        )
        s_type = search_el.get("locatorType", "css") if search_el else "css"
        s_val = search_el.get("locatorValue", 'input[type="search"], input[placeholder*="搜索"]') if search_el else 'input[type="search"], input[placeholder*="搜索"]'
        s_fbs = search_el.get("fallbackLocators", ["role=searchbox", "role=textbox"]) if search_el else ["role=searchbox", "role=textbox"]
        steps.extend([
            {
                "action": "fill",
                "locatorType": s_type,
                "target": s_val,
                "fallbackLocators": s_fbs,
                "value": "测试关键词",
                "description": "在搜索框输入关键词",
            },
            {
                "action": "press",
                "locatorType": s_type,
                "target": s_val,
                "value": "Enter",
                "description": "按下回车触发搜索",
            },
            {
                "action": "assert_visible",
                "locatorType": "css",
                "target": "main, table, [role='list']",
                "value": "",
                "description": "校验搜索结果区域可见",
            },
        ])
    else:
        if elements:
            first = elements[0]
            steps.append({
                "action": "assert_visible",
                "elementId": first.get("id"),
                "locatorType": first.get("locatorType", "css"),
                "target": first.get("locatorValue", "body"),
                "fallbackLocators": first.get("fallbackLocators", []),
                "value": "",
                "description": f"校验关键元素「{first.get('name', '页面主体')}」可见",
            })
        else:
            steps.append({
                "action": "assert_visible",
                "locatorType": "css",
                "target": "body",
                "value": "",
                "description": f"校验目标页面渲染正常（{text[:40] or '冒烟检查'}）",
            })
    steps.append({"action": "screenshot", "target": "", "value": "", "description": "保存最终页面截图证据"})
    return steps


_UI_AGENT_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "ui_agent.md"


def _load_ui_agent_prompt() -> str:
    try:
        if _UI_AGENT_PROMPT_PATH.is_file():
            return _UI_AGENT_PROMPT_PATH.read_text(encoding="utf-8")[:2500]
    except Exception:
        pass
    return "你是独立的 Playwright UI 自动化测试 Agent。只返回合法 JSON 步骤数组。"


def _extract_json_array(raw: str) -> list[dict[str, Any]] | None:
    text = (raw or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list) or not data:
        return None
    valid: list[dict[str, Any]] = []
    for item in data:
        if isinstance(item, dict) and str(item.get("action") or "").lower() in SUPPORTED_ACTIONS:
            valid.append({
                "action": str(item["action"]).lower(),
                "locatorType": str(item.get("locatorType") or "css").lower(),
                "target": str(item.get("target") or ""),
                "fallbackLocators": [str(x) for x in (item.get("fallbackLocators") or []) if x][:4],
                "value": str(item.get("value") or ""),
                "description": str(item.get("description") or item["action"])[:120],
            })
    return valid or None


def plan_ui_steps_with_llm(
    *,
    project_id: str,
    goal: str,
    start_url: str = "/",
    elements: list[dict[str, Any]] | None = None,
    memories: list[str] | None = None,
    llm_config: Any = None,
    complete_fn: Any = None,
) -> tuple[list[dict[str, Any]], str]:
    """Use project's configured LLM + real explored elements + isolated UI memories to plan Playwright steps.
    Returns (steps, planner_mode) where planner_mode is 'llm' or 'fallback'."""
    effective_url = (start_url or "/").strip()
    if effective_url == "/":
        m_url = re.search(r"https?://[^\s,，;；\"')]+", goal or "")
        if m_url:
            effective_url = m_url.group(0)

    if llm_config is not None and complete_fn is not None:
        compact_elems = [
            {
                "name": e.get("name", ""),
                "locatorType": e.get("locatorType", "css"),
                "locatorValue": e.get("locatorValue", ""),
                "fallbackLocators": e.get("fallbackLocators") or [],
            }
            for e in (elements or [])[:35]
        ]
        payload = {
            "system": _load_ui_agent_prompt(),
            "task": "根据用户目标与真实页面元素，规划可执行的 Playwright UI 步骤。",
            "goal": goal,
            "startUrl": effective_url,
            "availableActions": sorted(SUPPORTED_ACTIONS),
            "exploredElements": compact_elems,
            "uiMemories": (memories or [])[:15],
            "outputSchema": {
                "type": "json_array_only",
                "item": {
                    "action": "goto|click|fill|press|select|wait|assert_text|assert_visible|assert_url|screenshot",
                    "locatorType": "testid|role|placeholder|text|css|xpath",
                    "target": "string (locator value or URL for goto)",
                    "fallbackLocators": ["type=value"],
                    "value": "string (text for fill/assert_text, regex for assert_url, ms for wait)",
                    "description": "中文步骤说明",
                },
            },
            "rules": [
                "仅输出 JSON 数组，不要额外解释",
                "第一步必须是 goto 到 startUrl",
                "优先复用 exploredElements 中的真实定位器，严禁编造不存在的 ID",
                "账号密码仅允许使用 ${login_account} / ${login_password} 占位符",
                "最后一步建议为 screenshot",
            ],
        }
        prompt_str = json.dumps(payload, ensure_ascii=False)
        t0 = time.perf_counter()
        ok = False
        reply_text = ""
        try:
            reply_text = str(complete_fn(llm_config, prompt_str) or "")
            parsed = _extract_json_array(reply_text)
            if parsed:
                ok = True
                return parsed, "llm"
        except Exception:
            pass
        finally:
            try:
                from .usage import record_llm_usage

                record_llm_usage(
                    project_id=project_id,
                    model=getattr(llm_config, "model", None) or (llm_config.get("model", "") if isinstance(llm_config, dict) else "ui-agent"),
                    stage="ui_plan",
                    prompt_chars=len(prompt_str),
                    completion_chars=len(reply_text),
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    ok=ok,
                )
            except Exception:
                pass

    return generate_ui_steps_from_goal(goal, start_url=effective_url, elements=elements), "fallback"


def explore_ui_page(url: str, *, base_url: str = "", timeout_ms: int = 20000, max_elements: int = 40) -> dict[str, Any]:
    """Open a real URL with Playwright headless Chromium and extract a compact interactive element snapshot."""
    runtime = check_playwright_runtime()
    if not runtime["installed"]:
        return {"ok": False, "status": "unavailable", "error": runtime["message"], "elements": []}

    from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

    dest = (url or "/").strip()
    if base_url and not dest.startswith(("http://", "https://")):
        dest = urljoin(base_url.rstrip("/") + "/", dest.lstrip("/"))

    script = """(limit) => {
      const nodes = Array.from(document.querySelectorAll(
        'a[href], button, input:not([type="hidden"]), textarea, select, [role="button"], [role="link"], [role="textbox"], [data-testid]'
      ));
      const out = [];
      const seen = new Set();
      for (const el of nodes) {
        if (out.length >= limit) break;
        const rect = el.getBoundingClientRect();
        if (rect.width === 0 && rect.height === 0) continue;
        const tag = el.tagName.toLowerCase();
        const role = el.getAttribute('role') || '';
        const testid = el.getAttribute('data-testid') || '';
        const id = el.id || '';
        const nameAttr = el.getAttribute('name') || '';
        const placeholder = el.getAttribute('placeholder') || '';
        const aria = el.getAttribute('aria-label') || '';
        const text = (el.innerText || el.value || '').trim().replace(/\\s+/g, ' ').slice(0, 48);

        let locatorType = 'css';
        let locatorValue = '';
        const fallbacks = [];
        if (testid) {
          locatorType = 'testid';
          locatorValue = testid;
        } else if (id && /^[A-Za-z][\\w-]*$/.test(id)) {
          locatorType = 'css';
          locatorValue = '#' + id;
        } else if (placeholder) {
          locatorType = 'placeholder';
          locatorValue = placeholder;
        } else if (nameAttr) {
          locatorType = 'css';
          locatorValue = `${tag}[name="${nameAttr}"]`;
        } else if (text && (tag === 'button' || tag === 'a')) {
          locatorType = 'text';
          locatorValue = text;
        } else {
          locatorType = 'css';
          locatorValue = el.type ? `${tag}[type="${el.type}"]` : tag;
        }
        if (placeholder && locatorType !== 'placeholder') fallbacks.push('placeholder=' + placeholder);
        if (text && locatorType !== 'text') fallbacks.push('text=' + text);
        if (role && locatorType !== 'role') fallbacks.push('role=' + role);

        const key = locatorType + ':' + locatorValue;
        if (seen.has(key)) continue;
        seen.add(key);

        out.push({
          name: (aria || placeholder || text || nameAttr || id || tag).slice(0, 60),
          tag,
          role,
          locatorType,
          locatorValue,
          fallbackLocators: fallbacks.slice(0, 3),
        });
      }
      return { title: (document.title || '').slice(0, 120), url: location.href, elements: out };
    }"""

    console_errors: list[str] = []
    failed_requests: list[dict[str, Any]] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.on("console", lambda m: console_errors.append(m.text[:240]) if m.type == "error" and len(console_errors) < 15 else None)
            page.on("response", lambda r: failed_requests.append({"url": r.url[:240], "status": r.status}) if r.status >= 400 and len(failed_requests) < 15 else None)
            page.set_default_timeout(timeout_ms)
            try:
                page.goto(dest, wait_until="networkidle", timeout=timeout_ms)
            except Exception:
                page.goto(dest, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                page.wait_for_selector("a[href], button, input:not([type='hidden']), [role='button']", timeout=6000)
            except Exception:
                pass
            page.wait_for_timeout(600)
            snap = page.evaluate(script, max_elements)
            png = page.screenshot(type="png", full_page=False)
            return {
                "ok": True,
                "status": "ok",
                "title": snap.get("title") or "",
                "url": snap.get("url") or dest,
                "elements": snap.get("elements") or [],
                "consoleErrors": console_errors,
                "failedRequests": failed_requests,
                "screenshotBase64": base64.b64encode(png).decode("ascii"),
            }
        except Exception as exc:
            return {
                "ok": False,
                "status": "error",
                "error": str(exc)[:400],
                "elements": [],
                "consoleErrors": console_errors,
                "failedRequests": failed_requests,
            }
        finally:
            browser.close()


def _resolve_locator(page, loc_type: str, loc_value: str):
    lt = (loc_type or "css").lower()
    if lt == "xpath":
        return page.locator(f"xpath={loc_value}")
    if lt == "text":
        return page.get_by_text(loc_value)
    if lt == "testid":
        return page.get_by_test_id(loc_value)
    if lt == "placeholder":
        return page.get_by_placeholder(loc_value)
    if lt == "role":
        return page.get_by_role(loc_value)
    return page.locator(loc_value)


def _parse_fallback(raw: str) -> tuple[str, str]:
    s = (raw or "").strip()
    if "=" in s and s.split("=", 1)[0].lower() in {"css", "xpath", "text", "testid", "placeholder", "role"}:
        k, v = s.split("=", 1)
        return k.strip().lower(), v.strip()
    return "css", s


def _with_self_heal(page, step: dict[str, Any], element_map: dict[str, dict[str, Any]], timeout_ms: int = 6000):
    elem = element_map.get(str(step.get("elementId") or "")) if step.get("elementId") else None
    primary_type = elem["locatorType"] if elem else str(step.get("locatorType") or "css")
    primary_val = elem["locatorValue"] if elem else str(step.get("target") or "")
    fallbacks: list[str] = []
    if elem and isinstance(elem.get("fallbackLocators"), list):
        fallbacks.extend(str(x) for x in elem["fallbackLocators"] if x)
    if isinstance(step.get("fallbackLocators"), list):
        fallbacks.extend(str(x) for x in step["fallbackLocators"] if x)

    candidates = [(primary_type, primary_val)] + [_parse_fallback(fb) for fb in fallbacks]
    last_err: Exception | None = None
    for idx, (lt, lv) in enumerate(candidates):
        if not lv:
            continue
        loc = _resolve_locator(page, lt, lv).first
        try:
            loc.wait_for(state="attached", timeout=timeout_ms if idx == 0 else 2500)
            healed = None
            if idx > 0:
                healed = {"from": f"{primary_type}={primary_val}", "to": f"{lt}={lv}"}
            return loc, healed
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"主定位器与 {len(fallbacks)} 个备选定位器均未命中：{primary_type}={primary_val} ({last_err})")


def execute_ui_case(
    *,
    steps: list[dict[str, Any]],
    base_url: str = "",
    start_url: str = "",
    variables: dict[str, str] | None = None,
    element_map: dict[str, dict[str, Any]] | None = None,
    headless: bool = True,
    timeout_ms: int = 10000,
) -> dict[str, Any]:
    """Execute a Playwright UI case. Returns structured stepResults, healedCount, and screenshots."""
    runtime = check_playwright_runtime()
    if not runtime["installed"]:
        return {
            "status": "unavailable",
            "durationMs": 0,
            "healedCount": 0,
            "stepResults": [],
            "error": runtime["message"],
            "installCommand": runtime["installCommand"],
        }

    from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

    env_vars = dict(variables or {})
    if base_url:
        env_vars.setdefault("base_url", base_url.rstrip("/"))
    elems = element_map or {}

    started = time.perf_counter()
    step_results: list[dict[str, Any]] = []
    console_errors: list[str] = []
    failed_requests: list[dict[str, Any]] = []
    healed_count = 0
    overall = "passed"
    error_msg: str | None = None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        try:
            page = browser.new_page()
            page.on("console", lambda m: console_errors.append(m.text[:240]) if m.type == "error" and len(console_errors) < 20 else None)
            page.on("response", lambda r: failed_requests.append({"url": r.url[:240], "status": r.status}) if r.status >= 400 and len(failed_requests) < 20 else None)
            page.set_default_timeout(timeout_ms)
            if start_url and not (steps and steps[0].get("action") == "goto"):
                full = urljoin(base_url.rstrip("/") + "/", start_url.lstrip("/")) if base_url and not start_url.startswith("http") else start_url
                page.goto(full, wait_until="domcontentloaded")

            for idx, step in enumerate(steps):
                t0 = time.perf_counter()
                action = str(step.get("action") or "").lower()
                desc = str(step.get("description") or action)
                target = _sub_vars(str(step.get("target") or ""), env_vars)
                val = _sub_vars(str(step.get("value") or ""), env_vars)
                item: dict[str, Any] = {"index": idx + 1, "action": action, "description": desc, "target": target, "passed": True}
                try:
                    if action == "goto":
                        dest = target or start_url or "/"
                        if base_url and not dest.startswith(("http://", "https://")):
                            dest = urljoin(base_url.rstrip("/") + "/", dest.lstrip("/"))
                        page.goto(dest, wait_until="domcontentloaded")
                        item["actual"] = page.url
                    elif action == "wait":
                        ms = int(val) if val.isdigit() else 1000
                        page.wait_for_timeout(min(ms, 15000))
                    elif action == "assert_url":
                        if not re.search(val or ".*", page.url):
                            raise AssertionError(f"当前 URL {page.url} 不匹配 {val}")
                        item["actual"] = page.url
                    elif action == "screenshot":
                        png = page.screenshot(type="png", full_page=False)
                        item["screenshotBase64"] = base64.b64encode(png).decode("ascii")
                    elif action in {"click", "fill", "press", "select", "assert_text", "assert_visible"}:
                        loc, healed = _with_self_heal(page, {**step, "target": target}, elems, timeout_ms=min(timeout_ms, 8000))
                        if healed:
                            item["healed"] = healed
                            healed_count += 1
                        if action == "click":
                            loc.click()
                        elif action == "fill":
                            loc.fill(val)
                        elif action == "press":
                            loc.press(val or "Enter")
                        elif action == "select":
                            loc.select_option(val)
                        elif action == "assert_visible":
                            loc.wait_for(state="visible", timeout=timeout_ms)
                        elif action == "assert_text":
                            actual_txt = (loc.inner_text() or "").strip()
                            item["actual"] = actual_txt[:300]
                            if val not in actual_txt:
                                raise AssertionError(f"文本不包含预期 '{val}'，实际为 '{actual_txt[:120]}'")
                    else:
                        raise ValueError(f"不支持的步骤动作：{action}")
                except Exception as exc:
                    item["passed"] = False
                    item["error"] = str(exc)[:500]
                    try:
                        png = page.screenshot(type="png", full_page=False)
                        item["screenshotBase64"] = base64.b64encode(png).decode("ascii")
                    except Exception:
                        pass
                    overall = "failed"
                    error_msg = f"步骤 {idx + 1} ({desc}) 失败：{str(exc)[:240]}"
                    item["durationMs"] = int((time.perf_counter() - t0) * 1000)
                    step_results.append(item)
                    break
                item["durationMs"] = int((time.perf_counter() - t0) * 1000)
                step_results.append(item)
        finally:
            browser.close()

    return {
        "status": overall,
        "durationMs": int((time.perf_counter() - started) * 1000),
        "healedCount": healed_count,
        "stepResults": step_results,
        "consoleErrors": console_errors,
        "failedRequests": failed_requests,
        "error": error_msg,
    }
