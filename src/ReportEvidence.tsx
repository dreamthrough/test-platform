import { useMemo, useState } from 'react'
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Globe,
  KeyRound,
  Lock,
  ShieldCheck,
  User,
} from 'lucide-react'
import { MethodPill } from './WorkbenchUI'
import type { RecoveryAttempt, RunExecutionContext, RunResult } from './types'

const AUTH_TYPE_LABELS: Record<string, string> = {
  bearer: 'Bearer Token',
  basic: 'Basic Auth',
  api_key_header: 'API Key (Header)',
  api_key_query: 'API Key (Query)',
  oauth2: 'OAuth2',
  none: '无认证',
}

const SOURCE_LABELS: Record<string, string> = {
  login_account: '环境变量 login_account',
  account: '环境变量 account',
  username: '环境变量 username',
  email: '环境变量 email',
  phone: '环境变量 phone',
  mobile: '环境变量 mobile',
  login_password: '环境变量 login_password',
  password: '环境变量 password',
  'basic.username': 'Basic 认证账号',
  'basic.password': 'Basic 认证密码',
  'oauth2.clientId': 'OAuth2 Client ID',
  'oauth2.clientSecret': 'OAuth2 Client Secret',
}

function formatBytes(bytes?: number): string {
  if (bytes == null) return ''
  if (bytes < 1024) return `${bytes} B`
  return `${(bytes / 1024).toFixed(1)} KB`
}

function authSummaryLabel(ctx: RunExecutionContext): string {
  const base = AUTH_TYPE_LABELS[ctx.authType] || ctx.authType || '无认证'
  const summary = ctx.authSummary
  if (!summary) return base
  if (ctx.authType === 'bearer') {
    if (summary.autoLoginExecuted) {
      return `${base} · 自动登录${summary.autoLoginPath ? ` (${summary.autoLoginPath})` : ''}`
    }
    if (summary.tokenSource === 'env_variable') return `${base} · 复用环境变量 access_token`
    if (summary.tokenSource === 'auth_config') return `${base} · 环境默认 Token`
    if (!ctx.isSnapshot) return `${base} · 运行时鉴权`
    return `${base} · 未携带 Token`
  }
  if (ctx.authType === 'api_key_header' || ctx.authType === 'api_key_query') {
    return `${base}${summary.apiKeyName ? ` · ${summary.apiKeyName}` : ''}`
  }
  return base
}

function CopyButton({ text, label = '复制' }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch {
      // ignore clipboard errors
    }
  }
  return (
    <button type="button" className="rd-copy-btn" onClick={() => void copy()} title={label}>
      {copied ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
      <span>{copied ? '已复制' : label}</span>
    </button>
  )
}

export function ExecutionContextCard({
  context,
  compact = false,
}: {
  context?: RunExecutionContext | null
  compact?: boolean
}) {
  const [varsOpen, setVarsOpen] = useState(false)
  if (!context) return null

  const accountText = context.account.configured
    ? (context.account.value ?? context.account.masked ?? '已配置')
    : '未配置'
  const accountSource = context.account.source ? (SOURCE_LABELS[context.account.source] || context.account.source) : null

  const passwordText = context.password.configured
    ? (context.password.masked || '••••••••（已脱敏）')
    : '未配置'
  const passwordSource = context.password.source ? (SOURCE_LABELS[context.password.source] || context.password.source) : null

  const configuredVarCount = context.variables.filter((v) => v.configured).length

  return (
    <section className={`rd-context${compact ? ' rd-context--compact' : ''}`} aria-label="执行环境与鉴权信息">
      <div className="rd-context__head">
        <div className="rd-context__title">
          <ShieldCheck size={15} aria-hidden="true" />
          <span>执行环境与鉴权信息</span>
          <span className={`rd-badge ${context.isSnapshot ? 'rd-badge--ok' : 'rd-badge--muted'}`}>
            {context.isSnapshot ? '本次执行快照' : '当前环境配置（历史记录未保存快照）'}
          </span>
        </div>
        {context.variables.length > 0 && (
          <button
            type="button"
            className="rd-toggle-link"
            aria-expanded={varsOpen}
            onClick={() => setVarsOpen((v) => !v)}
          >
            {varsOpen ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
            环境变量 ({configuredVarCount}/{context.variables.length})
          </button>
        )}
      </div>

      <div className="rd-context__grid">
        <div className="rd-context__item">
          <div className="rd-context__label"><Globe size={13} aria-hidden="true" />目标环境</div>
          <div className="rd-context__val">
            <strong>{context.environmentName}</strong>
            {context.baseUrl ? <code className="mono">{context.baseUrl}</code> : <span className="muted">未设置 Base URL</span>}
          </div>
          {context.timeoutSec != null && <div className="rd-context__sub">超时阈值 {context.timeoutSec}s</div>}
        </div>

        <div className="rd-context__item">
          <div className="rd-context__label"><KeyRound size={13} aria-hidden="true" />鉴权方式</div>
          <div className="rd-context__val"><strong>{authSummaryLabel(context)}</strong></div>
          <div className="rd-context__sub">
            {context.authSummary.tokenConfigured ? '已携带有效凭据（已脱敏）' : context.authType === 'none' ? '无需鉴权' : '以单步或会话凭据为准'}
          </div>
        </div>

        <div className="rd-context__item">
          <div className="rd-context__label"><User size={13} aria-hidden="true" />使用账号</div>
          <div className="rd-context__val">
            {context.account.configured ? (
              context.account.secret
                ? <span className="rd-secret-val">{accountText}</span>
                : <code className="mono rd-account-val">{accountText}</code>
            ) : (
              <span className="muted">未配置</span>
            )}
          </div>
          <div className="rd-context__sub">{accountSource || '环境中未检测到账号变量'}</div>
        </div>

        <div className="rd-context__item">
          <div className="rd-context__label"><Lock size={13} aria-hidden="true" />使用密码</div>
          <div className="rd-context__val">
            {context.password.configured ? (
              <span className="rd-secret-val">{passwordText}</span>
            ) : (
              <span className="muted">未配置</span>
            )}
          </div>
          <div className="rd-context__sub">
            {passwordSource ? `${passwordSource} · 报告自动脱敏保护` : '环境中未检测到密码变量'}
          </div>
        </div>
      </div>

      {varsOpen && context.variables.length > 0 && (
        <div className="rd-vars">
          <table className="rd-kv-table">
            <thead>
              <tr>
                <th>变量名</th>
                <th>类型</th>
                <th>值 / 状态</th>
              </tr>
            </thead>
            <tbody>
              {context.variables.map((item) => (
                <tr key={item.name}>
                  <td><code className="mono">{item.name}</code></td>
                  <td>
                    <span className={`rd-badge ${item.secret ? 'rd-badge--warn' : 'rd-badge--muted'}`}>
                      {item.secret ? '敏感' : '普通'}
                    </span>
                  </td>
                  <td>
                    {item.secret ? (
                      <span className={item.configured ? 'rd-secret-val' : 'muted'}>{item.masked || '未配置'}</span>
                    ) : (
                      item.configured ? <code className="mono">{item.value}</code> : <span className="muted">空</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

function KeyValueTable({ data }: { data: Record<string, unknown> }) {
  const entries = Object.entries(data)
  if (!entries.length) return <div className="rd-empty-val">无</div>
  return (
    <table className="rd-kv-table">
      <tbody>
        {entries.map(([key, value]) => (
          <tr key={key}>
            <td className="rd-kv-key"><code className="mono">{key}</code></td>
            <td className="rd-kv-val"><code className="mono">{typeof value === 'string' ? value : JSON.stringify(value)}</code></td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function AttemptList({ attempts }: { attempts: RecoveryAttempt[] }) {
  return (
    <ul>
      {attempts.map((attempt) => (
        <li key={attempt.attempt}>
          第 {attempt.attempt} 次
          {attempt.skuId != null && ' · SKU ' + attempt.skuId}
          {attempt.status != null && ' · HTTP ' + attempt.status}
          {attempt.businessCode != null && ' · 业务码 ' + attempt.businessCode}
          {attempt.error && ' · ' + attempt.error}
        </li>
      ))}
    </ul>
  )
}

export function HttpExchangeView({
  result,
  baseUrl,
}: {
  result: RunResult
  baseUrl?: string
}) {
  const [respHeadersOpen, setRespHeadersOpen] = useState(false)
  const req = result.requestDetails
  const displayUrl = req?.url || (baseUrl && result.path?.startsWith('/') ? `${baseUrl.replace(/\/$/, '')}${result.path}` : result.path)
  const queryEntries = Object.entries(req?.query || {})
  const reqHeaderEntries = Object.entries(req?.headers || {})
  const respHeaderEntries = Object.entries(result.responseHeaders || {})

  const formattedReqBody = useMemo(
    () => (req?.body !== undefined && req?.body !== null ? JSON.stringify(req.body, null, 2) : null),
    [req?.body],
  )
  const formattedRespBody = useMemo(() => {
    if (result.responsePreview === undefined) return null
    if (typeof result.responsePreview === 'string') return result.responsePreview
    return JSON.stringify(result.responsePreview, null, 2)
  }, [result.responsePreview])

  const statusMismatch = result.actualStatus != null && result.expectedStatus != null && result.actualStatus !== result.expectedStatus
  const codeMismatch =
    result.actualBusinessCode != null &&
    !!result.expectedBusinessCodes?.length &&
    !result.expectedBusinessCodes.map(String).includes(String(result.actualBusinessCode))

  return (
    <div className="rd-exchange">
      <div className="rd-pane">
        <div className="rd-pane__head">
          <span className="rd-pane__title">请求数据</span>
          <div className="rd-pane__meta">
            {req?.authMode && <span className="rd-badge rd-badge--info">{req.authMode}</span>}
            {req?.authAccount && <span className="rd-badge rd-badge--ok">账号：{req.authAccount}</span>}
            {displayUrl && <CopyButton text={displayUrl} label="复制地址" />}
          </div>
        </div>

        <div className="rd-url-line">
          <MethodPill method={req?.method || result.method} />
          <code className="mono">{displayUrl || '—'}</code>
        </div>

        {req ? (
          <>
            {queryEntries.length > 0 && (
              <div className="rd-block">
                <div className="rd-block__label">Query 参数 ({queryEntries.length})</div>
                <KeyValueTable data={req.query!} />
              </div>
            )}

            <div className="rd-block">
              <div className="rd-block__label">请求头 ({reqHeaderEntries.length})</div>
              {reqHeaderEntries.length > 0 ? <KeyValueTable data={req.headers!} /> : <div className="rd-empty-val">默认请求头（无自定义 Header）</div>}
            </div>

            {formattedReqBody !== null && (
              <div className="rd-block">
                <div className="rd-block__head">
                  <span className="rd-block__label">请求体 JSON</span>
                  <CopyButton text={formattedReqBody} label="复制 JSON" />
                </div>
                <pre className="rd-json">{formattedReqBody}</pre>
              </div>
            )}
          </>
        ) : (
          <div className="rd-legacy-hint">
            该历史报告未记录请求头与请求参数明细，重新执行后将完整记录请求 URL、请求头、Query 与请求体。
          </div>
        )}
      </div>

      <div className="rd-pane">
        <div className="rd-pane__head">
          <span className="rd-pane__title">响应数据</span>
          <div className="rd-pane__meta">
            {result.actualStatus != null && (
              <span className={`rd-badge ${statusMismatch ? 'rd-badge--fail' : 'rd-badge--ok'}`}>
                HTTP {result.actualStatus}
                {result.expectedStatus != null ? ` / 预期 ${result.expectedStatus}` : ''}
              </span>
            )}
            {result.actualBusinessCode != null && (
              <span className={`rd-badge ${codeMismatch ? 'rd-badge--fail' : 'rd-badge--ok'}`}>
                业务码 {String(result.actualBusinessCode)}
                {result.expectedBusinessCodes?.length ? ` / 预期 ${result.expectedBusinessCodes.join('/')}` : ''}
              </span>
            )}
            {result.durationMs != null && <span className="rd-badge rd-badge--muted">{result.durationMs} ms</span>}
            {result.responseSize != null && <span className="rd-badge rd-badge--muted">{formatBytes(result.responseSize)}</span>}
          </div>
        </div>

        {result.recovery && (
          <div className="rd-alert" data-kind={result.recovery.outcome === 'passed' ? 'ok' : 'fail'}>
            <strong>{result.recovery.outcome === 'passed' ? '恢复后通过' : '自动恢复未成功'} · {result.recovery.strategy || '安全复测'}</strong>
            <AttemptList attempts={result.recovery.attempts} />
            {result.recovery.selectionAttempts && (
              <>
                <strong>重新筛选商品时的查询</strong>
                <AttemptList attempts={result.recovery.selectionAttempts} />
              </>
            )}
          </div>
        )}

        {(result.message || result.responseMessage || !!result.missingFields?.length || !!result.fieldErrors?.length) && (
          <div className="rd-alert" data-kind="fail">
            {result.message && <p>{result.message}</p>}
            {result.responseMessage && <p><b>接口返回：</b>{result.responseMessage}</p>}
            {!!result.missingFields?.length && (
              <p><b>缺少必填项：</b>{result.missingFields.map((field) => <code key={field} className="mono">{field}</code>)}</p>
            )}
            {!!result.fieldErrors?.length && (
              <ul>
                {result.fieldErrors.map(({ field, message }, idx) => (
                  <li key={idx}><code className="mono">{field}</code>：{message}</li>
                ))}
              </ul>
            )}
          </div>
        )}

        {!!result.assertionResults?.length && (
          <div className="rd-block">
            <div className="rd-block__label">
              自定义断言（{result.assertionResults.filter((a) => a.passed).length}/{result.assertionResults.length} 通过）
            </div>
            <ul className="rd-assertions">
              {result.assertionResults.map((a, idx) => (
                <li key={idx} className={a.passed ? 'is-pass' : 'is-fail'}>
                  {a.passed ? <CheckCircle2 size={13} aria-hidden="true" /> : <AlertTriangle size={13} aria-hidden="true" />}
                  <span><strong>[{a.type}]</strong> <code className="mono">{a.target}</code> {a.operator} — {a.message}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {!!result.evidence?.length && (
          <div className="rd-block">
            <div className="rd-block__label">造数与筛选依据</div>
            <ul className="rd-evidence">
              {result.evidence.map((item, idx) => <li key={idx}>{item}</li>)}
            </ul>
          </div>
        )}

        {respHeaderEntries.length > 0 && (
          <div className="rd-block">
            <button
              type="button"
              className="rd-toggle-link"
              aria-expanded={respHeadersOpen}
              onClick={() => setRespHeadersOpen((v) => !v)}
            >
              {respHeadersOpen ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
              响应头 ({respHeaderEntries.length})
            </button>
            {respHeadersOpen && <KeyValueTable data={result.responseHeaders!} />}
          </div>
        )}

        <div className="rd-block">
          <div className="rd-block__head">
            <span className="rd-block__label">响应体预览（已脱敏）</span>
            {formattedRespBody && <CopyButton text={formattedRespBody} label="复制 JSON" />}
          </div>
          {formattedRespBody !== null ? (
            <pre className="rd-json">{formattedRespBody}</pre>
          ) : (
            <div className="rd-empty-val">无响应体预览</div>
          )}
        </div>
      </div>
    </div>
  )
}

export function InlineReportCaseCard({
  index,
  result,
  suiteName,
  baseUrl,
  expanded,
  onToggle,
}: {
  index: number
  result: RunResult
  suiteName?: string
  baseUrl?: string
  expanded: boolean
  onToggle: () => void
}) {
  const isFail = result.outcome === 'failed' || result.outcome === 'error' || !!result.steps?.some((s) => s.outcome === 'failed' || s.outcome === 'error')
  const outcomeLabel = result.outcome === 'passed' ? '通过' : result.outcome === 'skipped' ? '跳过' : '失败'
  const outcomeClass = result.outcome === 'passed' ? 'ok' : result.outcome === 'skipped' ? 'off' : 'fail'
  const steps = result.steps || []

  return (
    <article className={`rd-case${isFail ? ' is-fail' : ''}${expanded ? ' is-open' : ''}`}>
      <button type="button" className="rd-case__head" aria-expanded={expanded} onClick={onToggle}>
        <span className="rd-case__chev" aria-hidden="true">
          {expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        </span>
        <span className="rd-case__idx mono">{String(index + 1).padStart(2, '0')}</span>
        {result.method && <MethodPill method={result.method} />}
        <div className="rd-case__title-wrap">
          <div className="rd-case__title">
            <span>{result.name}</span>
            {suiteName && <span className="rd-badge rd-badge--muted">{suiteName}</span>}
          </div>
          <div className="rd-case__route">
            <code className="mono">{result.requestDetails?.url || result.path}</code>
            {result.message && <span className="rd-case__err">{result.message}</span>}
          </div>
        </div>
        <div className="rd-case__stats">
          {result.actualStatus != null && (
            <span className={`rd-badge ${result.expectedStatus != null && result.actualStatus !== result.expectedStatus ? 'rd-badge--fail' : 'rd-badge--muted'}`}>
              HTTP {result.actualStatus}
            </span>
          )}
          {result.actualBusinessCode != null && (
            <span className="rd-badge rd-badge--muted">业务码 {String(result.actualBusinessCode)}</span>
          )}
          {steps.length > 0 && (
            <span className="rd-badge rd-badge--muted">
              {steps.filter((s) => s.outcome === 'passed').length}/{steps.length} 步骤
            </span>
          )}
          {result.durationMs != null && <span className="rd-case__dur mono">{result.durationMs} ms</span>}
          <span className={`tag tag--${outcomeClass}`}>{outcomeLabel}</span>
        </div>
      </button>

      {expanded && (
        <div className="rd-case__body">
          {steps.length > 0 ? (
            <div className="rd-steps">
              {steps.map((step, sIdx) => {
                const stepFail = step.outcome === 'failed' || step.outcome === 'error'
                const stepOutcome = step.outcome === 'passed' ? '通过' : step.outcome === 'skipped' ? '跳过' : '失败'
                const stepClass = step.outcome === 'passed' ? 'ok' : step.outcome === 'skipped' ? 'off' : 'fail'
                return (
                  <div key={sIdx} className={`rd-step${stepFail ? ' is-fail' : ''}`}>
                    <div className="rd-step__head">
                      <span className="rd-case__idx mono">步骤 {String(sIdx + 1).padStart(2, '0')}</span>
                      {step.method && <MethodPill method={step.method} />}
                      <strong className="rd-step__name">{step.name}</strong>
                      <code className="mono rd-step__path">{step.path}</code>
                      <span className="grow" />
                      {step.durationMs != null && <span className="rd-case__dur mono">{step.durationMs} ms</span>}
                      <span className={`tag tag--${stepClass}`}>{stepOutcome}</span>
                    </div>
                    {step.outcome !== 'skipped' ? (
                      <HttpExchangeView result={step} baseUrl={baseUrl} />
                    ) : (
                      <div className="rd-legacy-hint">{step.message || '前置步骤失败，已跳过'}</div>
                    )}
                  </div>
                )
              })}
            </div>
          ) : (
            <HttpExchangeView result={result} baseUrl={baseUrl} />
          )}
        </div>
      )}
    </article>
  )
}
