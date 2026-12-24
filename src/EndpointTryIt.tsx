import { useState } from 'react'
import { AlertCircle, CheckCircle2, ChevronDown, Clock3, KeyRound, LoaderCircle, LockKeyhole, LockOpen, Play, Send, Server, TerminalSquare } from 'lucide-react'
import { api, ApiError, jsonBody } from './lib/api'
import { cacheEnvironmentToken, cleanBearerToken, hasInteractiveAuthorize, readEnvironmentSession, type InteractiveAuthorize } from './lib/environment'
import type { Endpoint, TestEnvironment } from './types'
import './endpoint-try-it.css'

type LiveResponse = {
  status: number
  statusText: string
  expectedStatus: number
  durationMs: number
  url: string
  contentType: string
  body: unknown
  bodyType: 'json' | 'text'
  bodyTruncated?: boolean
  headers: Record<string, string>
  authNotice?: string
  environmentVariableUpdate?: { environmentId: string; accessToken: string }
}

type Props = {
  endpoint: Endpoint
  environment?: TestEnvironment
  parameterValues: Record<string, string>
  bodyValue: string
  bearerTokenOverride?: string
  authorized?: InteractiveAuthorize
  onOpenAuthorize?: () => void
  onReset: () => void
  onPageChange: (page: number) => void
  onConfigureEnvironment: () => void
}

function errorMessage(error: unknown) {
  if (!(error instanceof ApiError)) return error instanceof Error ? error.message : '请求未能完成'
  if (typeof error.detail === 'string') return error.detail
  if (error.detail && typeof error.detail === 'object') {
    const detail = error.detail as { message?: unknown; fields?: unknown }
    const fields = Array.isArray(detail.fields) ? detail.fields.filter((item): item is string => typeof item === 'string') : []
    if (fields.length) return `${typeof detail.message === 'string' ? detail.message : '请求未发送'}：${fields.join('、')}`
    if (typeof detail.message === 'string') return detail.message
  }
  return error.message
}

function renderBody(response: LiveResponse) {
  return response.bodyType === 'json' ? JSON.stringify(response.body, null, 2) : String(response.body ?? '')
}

function readPagination(body: unknown) {
  if (!body || typeof body !== 'object' || !('data' in body)) return null
  const data = body.data
  if (!data || typeof data !== 'object' || !('pagination' in data) || !('list' in data)) return null
  const { pagination, list } = data
  if (!Array.isArray(list) || !pagination || typeof pagination !== 'object') return null
  const { page, pageSize, total, totalPages } = pagination as Record<string, unknown>
  if (typeof page !== 'number' || !Number.isSafeInteger(page) || page < 1
    || typeof pageSize !== 'number' || !Number.isSafeInteger(pageSize) || pageSize < 1
    || typeof total !== 'number' || !Number.isSafeInteger(total) || total < 0
    || typeof totalPages !== 'number' || !Number.isSafeInteger(totalPages) || totalPages < 0) return null
  return { page, pageSize, total, totalPages, count: list.length }
}

export function EndpointTryIt({ endpoint, environment, parameterValues, bodyValue, bearerTokenOverride, authorized, onOpenAuthorize, onReset, onPageChange, onConfigureEnvironment }: Props) {
  const [sending, setSending] = useState(false)
  const [response, setResponse] = useState<LiveResponse>()
  const [error, setError] = useState('')
  const [lastRequest, setLastRequest] = useState('')
  const perRequestBearer = cleanBearerToken(bearerTokenOverride || '')
  const sessionBearer = cleanBearerToken(authorized?.bearerToken || '')
  const effectiveBearerOverride = perRequestBearer || sessionBearer
  const authorizedApiKeys = authorized?.apiKeys || {}
  const isSessionAuthorized = hasInteractiveAuthorize(authorized)
  const requestKey = (values: Record<string, string>) => JSON.stringify([environment?.id, environment?.baseUrl, bodyValue, effectiveBearerOverride, authorizedApiKeys, values])
  const pagination = response && response.status < 400 && !response.bodyTruncated ? readPagination(response.body) : null
  const canChangePage = endpoint.method === 'GET' && !sending && lastRequest === requestKey(parameterValues)
    && endpoint.params.some((parameter) => parameter.in === 'query' && parameter.name === 'page')
  const settings = readEnvironmentSession(environment?.id || '')
  const environmentVariables = Object.fromEntries((environment?.variables || []).map((item) => [item.name, item.value || '']))
  const hasBearerToken = Boolean(effectiveBearerOverride || settings.auth.token || settings.secretVariables.access_token
    || settings.secretVariables.bearer_token || settings.secretVariables.token)
  const hasLoginCredentials = Boolean(
    (environmentVariables.login_account || environmentVariables.account || settings.secretVariables.login_account)
    && (environmentVariables.login_password || environmentVariables.password || settings.secretVariables.login_password),
  )
  const apiKeySchemes = (endpoint.authSchemes || []).filter((scheme) => scheme.type === 'apiKey' && scheme.paramName
    && ['header', 'query', 'cookie'].includes(scheme.in || ''))
  const filledApiKey = apiKeySchemes.find((scheme) => {
    const key = `${scheme.in}:${scheme.paramName}`
    return (parameterValues[key] || authorizedApiKeys[key] || '').trim()
  })
  const authSource = perRequestBearer ? '临时 Bearer Token（本次）'
    : sessionBearer ? `Authorize 临时 Bearer${authorized?.label ? ` · ${authorized.label}` : ''}`
      : filledApiKey ? `API Key · ${filledApiKey.paramName}`
        : hasBearerToken ? '环境 Bearer Token'
          : hasLoginCredentials ? '登录变量自动获取'
            : apiKeySchemes.length ? '未填写 API Key' : '未配置认证'

  const send = async (page?: number) => {
    if (!environment?.baseUrl || sending) return
    setError('')
    let requestBody: unknown = null
    if (bodyValue.trim()) {
      try { requestBody = JSON.parse(bodyValue) }
      catch { setError('请求体不是有效的 JSON，请修正后重新发送。'); return }
    }
    const values = page === undefined ? parameterValues : { ...parameterValues, 'query:page': String(page) }
    const valuesFor = (location: string) => ({
      ...Object.fromEntries(apiKeySchemes
        .filter((scheme) => scheme.in === location)
        .map((scheme) => {
          const key = `${location}:${scheme.paramName}`
          const raw = (values[key] ?? '').trim() ? values[key] : (authorizedApiKeys[key] ?? '')
          return [scheme.paramName || '', raw]
        })),
      ...Object.fromEntries(endpoint.params
        .filter((parameter) => parameter.in === location)
        .map((parameter) => [parameter.name, values[`${parameter.in}:${parameter.name}`] ?? ''])),
    })
    setSending(true)
    setResponse(undefined)
    try {
      const result = await api<LiveResponse>('/endpoints/try', jsonBody({
        endpointId: endpoint.id,
        environmentId: environment.id,
        pathValues: valuesFor('path'),
        query: valuesFor('query'),
        headers: valuesFor('header'),
        cookies: valuesFor('cookie'),
        requestBody: endpoint.body ? requestBody : null,
        auth: effectiveBearerOverride ? { ...settings.auth, token: effectiveBearerOverride } : settings.auth,
        secretVariables: settings.secretVariables,
        settings: { timeoutSec: settings.timeoutSec },
      }))
      if (result.environmentVariableUpdate?.environmentId === environment.id && !effectiveBearerOverride) {
        cacheEnvironmentToken(environment.id, environment.baseUrl, result.environmentVariableUpdate.accessToken)
      }
      if (page !== undefined) onPageChange(page)
      setLastRequest(requestKey(values))
      setResponse(result)
    } catch (reason) {
      setError(errorMessage(reason))
    } finally {
      setSending(false)
    }
  }

  return <section className="endpoint-try-it" aria-label="接口在线调试">
    <header className="endpoint-try-head">
      <div className="endpoint-try-title">
        <span className="endpoint-try-icon"><TerminalSquare size={16} aria-hidden="true" /></span>
        <div><h3>在线调试</h3><p>使用当前环境直接发送一次请求，不生成测试报告。</p></div>
      </div>
      <div className="endpoint-try-actions">
        {onOpenAuthorize && (
          <button
            type="button"
            className={`authorize-btn${isSessionAuthorized ? ' is-active' : ''}`}
            onClick={onOpenAuthorize}
            disabled={sending}
            title="临时填写 Bearer Token / API Key，会话内对所有接口生效"
          >
            {isSessionAuthorized ? <LockKeyhole size={13} aria-hidden="true" /> : <LockOpen size={13} aria-hidden="true" />}
            {isSessionAuthorized ? '已 Authorize' : 'Authorize'}
          </button>
        )}
        <button type="button" className="button-quiet" onClick={onReset} disabled={sending}>重置参数</button>
        {environment?.baseUrl ? <button type="button" className="button-primary" onClick={() => void send()} disabled={sending}>
          {sending ? <LoaderCircle size={15} className="spin" aria-hidden="true" /> : <Send size={15} aria-hidden="true" />}
          {sending ? '发送中' : '发送请求'}
        </button> : <button type="button" className="button-secondary" onClick={onConfigureEnvironment}>
          <Server size={15} aria-hidden="true" />配置环境
        </button>}
      </div>
    </header>
    <div className="endpoint-try-context">
      <span><Server size={13} aria-hidden="true" /><b>{environment?.name || '未激活环境'}</b><code>{environment?.baseUrl || '需要配置 Base URL'}</code></span>
      <span><KeyRound size={13} aria-hidden="true" />认证来源 <b>{authSource}</b></span>
      <span><Clock3 size={13} aria-hidden="true" />超时 {readEnvironmentSession(environment?.id || '').timeoutSec || 10} 秒</span>
    </div>
    {error && <div className="endpoint-try-error" role="alert"><AlertCircle size={15} aria-hidden="true" /><span>{error}</span></div>}
    {response ? <div className="endpoint-live-response" aria-live="polite">
      <div className="endpoint-live-head">
        <span className={`endpoint-live-status ${response.status < 400 ? 'success' : 'failure'}`}>
          {response.status < 400 ? <CheckCircle2 size={15} aria-hidden="true" /> : <AlertCircle size={15} aria-hidden="true" />}
          <b>{response.status}</b>{response.statusText}
        </span>
        <span>预期 {response.expectedStatus}</span><span>{response.durationMs} ms</span>{response.contentType && <code>{response.contentType.split(';')[0]}</code>}
      </div>
      <code className="endpoint-live-url">{response.url}</code>
      {response.authNotice && <div className="endpoint-auth-notice"><AlertCircle size={14} aria-hidden="true" />{response.authNotice}</div>}
      {response.bodyTruncated && <div className="endpoint-auth-notice"><AlertCircle size={14} aria-hidden="true" />响应超过 2 MB，以下为部分内容。列表接口可缩小每页条数后重试。</div>}
      {pagination && <div className="endpoint-pagination">
        <span>{pagination.total === 0 && pagination.count === 0
          ? '服务端返回 0 条记录（total = 0）'
          : <>第 {pagination.page} 页{pagination.totalPages > 0 && ` / 共 ${pagination.totalPages} 页`} · 本页 {pagination.count} 条 · 共 {pagination.total} 条</>}</span>
        {canChangePage && pagination.totalPages > 1 && <div>
          <button type="button" className="button-secondary" disabled={pagination.page <= 1} onClick={() => void send(pagination.page - 1)}>上一页</button>
          <button type="button" className="button-secondary" disabled={pagination.page >= pagination.totalPages} onClick={() => void send(pagination.page + 1)}>下一页</button>
        </div>}
      </div>}
      <div className="endpoint-live-body">
        <div className="endpoint-live-label"><span>实时响应正文</span><small>{response.bodyType === 'json' ? 'JSON' : 'TEXT'}</small></div>
        <pre>{renderBody(response)}</pre>
      </div>
      <details className="endpoint-response-headers">
        <summary>响应头 <ChevronDown size={13} aria-hidden="true" /></summary>
        <dl>{Object.entries(response.headers).map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
      </details>
    </div> : <div className="endpoint-live-empty">
      <Play size={16} aria-hidden="true" /><div><b>填写上方参数后发送请求</b><span>响应状态、耗时、正文和响应头会显示在这里。</span></div>
    </div>}
  </section>
}
