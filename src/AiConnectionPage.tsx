import { AlertCircle, Check, CircleCheck, KeyRound, LoaderCircle, Plug, Plus, RefreshCw, ShieldCheck, Sparkles, Trash2 } from 'lucide-react'
import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, jsonBody } from './lib/api'
import { agentLabels, connectionLabel, providers, readAiConnection, saveAiConnection, type AgentId, type AiConnection, type ApiConnection, type ProviderId } from './lib/ai'
import type { AiProvider } from './types'
import './ai-connection.css'

type AgentStatus = { id: AgentId; name: string; status: 'ready' | 'signed_out' | 'unavailable' | 'unknown' }
const statusNames: Record<AgentStatus['status'], string> = { ready: '已登录', signed_out: '未登录订阅账号', unavailable: '未安装', unknown: '无法检测' }
const emptyApi: ApiConnection = { mode: 'api', provider: 'custom', baseUrl: '', model: '', apiKey: '' }
const loginCommands = { codex: 'codex login', claude: 'claude auth login' }

export function AiConnectionPage() {
  const [saved, setSaved] = useState(readAiConnection)
  const [mode, setMode] = useState<AiConnection['mode']>(saved?.mode || 'api')
  const [draft, setDraft] = useState<ApiConnection>(saved?.mode === 'api' ? saved : emptyApi)
  const [agent, setAgent] = useState<AgentId | null>(saved?.mode === 'subscription' ? saved.agent : null)
  const [agents, setAgents] = useState<AgentStatus[]>([])
  const [detecting, setDetecting] = useState(true)
  const [detectionError, setDetectionError] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ text: string; error?: boolean } | null>(null)
  const [teamProviders, setTeamProviders] = useState<AiProvider[]>([])
  const [localCliEnabled, setLocalCliEnabled] = useState(true)
  const [serverName, setServerName] = useState('')
  const [serverBaseUrl, setServerBaseUrl] = useState('')
  const [serverModel, setServerModel] = useState('')
  const [serverApiKey, setServerApiKey] = useState('')
  const [serverScope, setServerScope] = useState<'project' | 'global'>('project')
  const [serverBusy, setServerBusy] = useState(false)
  const [serverMessage, setServerMessage] = useState<{ text: string; error?: boolean } | null>(null)

  const loadProviders = useCallback(async () => {
    try {
      const res = await api<{ items: AiProvider[]; localCliEnabled: boolean }>('/ai/providers')
      setTeamProviders(res.items)
      setLocalCliEnabled(res.localCliEnabled)
    } catch {
      // Ignore if offline
    }
  }, [])

  useEffect(() => { void loadProviders() }, [loadProviders])

  async function saveTeamProvider(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (serverBusy || !serverName.trim() || !serverBaseUrl.trim() || !serverModel.trim() || !serverApiKey.trim()) return
    setServerBusy(true)
    setServerMessage(null)
    try {
      const created = await api<AiProvider>('/ai/providers', jsonBody({
        name: serverName.trim(),
        scope: serverScope,
        baseUrl: serverBaseUrl.trim(),
        model: serverModel.trim(),
        apiKey: serverApiKey.trim(),
        isDefault: true,
      }))
      setServerName('')
      setServerBaseUrl('')
      setServerModel('')
      setServerApiKey('')
      await loadProviders()
      setServerMessage({ text: `已加密托管模型「${created.name}」，团队成员可直接调用。` })
    } catch (reason) {
      setServerMessage({ text: reason instanceof Error ? reason.message : '保存团队模型失败', error: true })
    } finally {
      setServerBusy(false)
    }
  }

  async function testTeamProvider(provider: AiProvider) {
    setServerBusy(true)
    setServerMessage(null)
    try {
      await api(`/ai/providers/${provider.id}/test`, jsonBody({}))
      setServerMessage({ text: `模型「${provider.name}」连通性测试通过。` })
    } catch (reason) {
      setServerMessage({ text: reason instanceof Error ? reason.message : '模型测试失败', error: true })
    } finally {
      setServerBusy(false)
    }
  }

  async function deleteTeamProvider(provider: AiProvider) {
    if (!window.confirm(`确定删除服务端托管模型「${provider.name}」？`)) return
    setServerBusy(true)
    try {
      await api(`/ai/providers/${provider.id}`, { method: 'DELETE' })
      await loadProviders()
      setServerMessage({ text: `已删除「${provider.name}」。` })
    } catch (reason) {
      setServerMessage({ text: reason instanceof Error ? reason.message : '删除失败', error: true })
    } finally {
      setServerBusy(false)
    }
  }

  const detect = useCallback(async (signal?: AbortSignal) => {
    setDetecting(true)
    setDetectionError('')
    try {
      const { items } = await api<{ items: AgentStatus[] }>('/ai/agents', { signal })
      setAgents(items)
      setAgent((current) => current || items.find((item) => item.status === 'ready')?.id || null)
    } catch (reason) {
      if (!signal?.aborted) setDetectionError(reason instanceof Error ? reason.message : '无法检测本机 Agent')
    } finally { if (!signal?.aborted) setDetecting(false) }
  }, [])

  useEffect(() => {
    if (mode !== 'subscription') return
    const controller = new AbortController()
    void detect(controller.signal)
    return () => controller.abort()
  }, [detect, mode])

  const edit = (values: Partial<ApiConnection>) => {
    setDraft((current) => ({ ...current, ...values }))
    setMessage(null)
  }
  const setProvider = (provider: ProviderId) => edit({ provider, baseUrl: providers[provider].baseUrl, model: '', apiKey: '' })
  const ready = agents.some((item) => item.id === agent && item.status === 'ready')
  const canTest = mode === 'api' ? draft.baseUrl.trim() && draft.model.trim() && draft.apiKey.trim() : ready && !detecting && !detectionError

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !canTest || (mode === 'subscription' && !agent)) return
    const connection: AiConnection | null = mode === 'api'
      ? { ...draft, baseUrl: draft.baseUrl.trim(), model: draft.model.trim(), apiKey: draft.apiKey.trim() }
      : agent && { mode, agent }
    if (!connection) return
    setMessage(null)
    setBusy(true)
    try {
      await api('/ai/test', jsonBody(connection))
      try { saveAiConnection(connection) }
      catch { throw new Error('连接测试通过，但当前浏览器禁止保存配置。') }
      setSaved(connection)
      if (connection.mode === 'api') setDraft(connection)
      setMessage({ text: '连接测试通过，配置已保存。' })
    } catch (reason) {
      setMessage({ text: reason instanceof Error ? reason.message : '连接测试失败', error: true })
    } finally { setBusy(false) }
  }

  function clear() {
    try { saveAiConnection(null) }
    catch { setMessage({ text: '无法清除浏览器配置。', error: true }); return }
    setSaved(null)
    setDraft(emptyApi)
    setAgent(null)
    setMessage({ text: '已清除本机 AI 配置。' })
  }

  return <section className="ai-connection" aria-label="AI 接入设置">
    <div className="stack-4">
      <section className="panel settings-panel ai-config" aria-label="团队托管模型">
        <header className="settings-section-head">
          <span className="settings-section-icon"><ShieldCheck size={16} aria-hidden="true" /></span>
          <div>
            <h2>团队托管模型（服务端加密）</h2>
            <p className="ai-muted">API Key 经服务端加密保存且永不回显，团队成员与定时/CI 任务可直接复用默认模型。</p>
          </div>
        </header>
        {teamProviders.length > 0 && (
          <ul className="list" style={{ marginBottom: 14 }}>
            {teamProviders.map((item) => (
              <li key={item.id}>
                <span className="t">
                  <strong>{item.name}</strong> {item.isDefault ? '· 默认' : ''} ({item.scope === 'global' ? '全局' : '当前项目'})
                  <span>{item.model} · {item.baseUrl}</span>
                </span>
                <button type="button" className="btn btn--sm" disabled={serverBusy} onClick={() => void testTeamProvider(item)}>测试</button>
                <button type="button" className="btn--link small" disabled={serverBusy} onClick={() => void deleteTeamProvider(item)}>删除</button>
              </li>
            ))}
          </ul>
        )}
        <form onSubmit={(event) => void saveTeamProvider(event)} autoComplete="off">
          <div className="ai-fields">
            <label className="form-field"><span>配置名称</span><input required value={serverName} onChange={(e) => setServerName(e.target.value)} placeholder="例如：团队 DeepSeek / GPT-4o" /></label>
            <label className="form-field"><span>生效范围</span>
              <select value={serverScope} onChange={(e) => setServerScope(e.target.value as 'project' | 'global')}>
                <option value="project">当前项目</option>
                <option value="global">全局默认（仅管理员）</option>
              </select>
            </label>
            <label className="form-field ai-field-wide"><span>Base URL</span><input type="url" required value={serverBaseUrl} onChange={(e) => setServerBaseUrl(e.target.value)} placeholder="https://api.example.com/v1" spellCheck={false} /></label>
            <label className="form-field"><span>Model</span><input required value={serverModel} onChange={(e) => setServerModel(e.target.value)} placeholder="输入模型 ID" spellCheck={false} /></label>
            <label className="form-field"><span>API Key</span><input type="password" required autoComplete="off" value={serverApiKey} onChange={(e) => setServerApiKey(e.target.value)} placeholder="加密存入服务端" spellCheck={false} /></label>
          </div>
          {serverMessage && <p className={`ai-feedback ${serverMessage.error ? 'form-error' : 'ai-ready'}`} role={serverMessage.error ? 'alert' : 'status'}>
            {serverMessage.error ? <AlertCircle size={15} aria-hidden="true" /> : <CircleCheck size={15} aria-hidden="true" />}{serverMessage.text}
          </p>}
          <div className="ai-actions">
            <button className="button-primary" type="submit" disabled={serverBusy || !serverName.trim() || !serverBaseUrl.trim() || !serverModel.trim() || !serverApiKey.trim()}>
              {serverBusy ? <LoaderCircle size={15} className="spin" aria-hidden="true" /> : <Plus size={15} aria-hidden="true" />}保存为默认托管模型
            </button>
          </div>
        </form>
      </section>

      <form className="panel settings-panel ai-config" onSubmit={(event) => void submit(event)} autoComplete="off">
      <header className="settings-section-head">
        <span className="settings-section-icon"><Plug size={16} aria-hidden="true" /></span>
        <h2>个人浏览器覆写配置（可选）</h2>
      </header>
      <div className="ai-modes" role="group" aria-label="接入方式">
        {localCliEnabled && <button type="button" aria-pressed={mode === 'subscription'} disabled={busy} onClick={() => { setMode('subscription'); setMessage(null) }}><Sparkles size={15} aria-hidden="true" />订阅接入</button>}
        <button type="button" aria-pressed={mode === 'api'} disabled={busy} onClick={() => { setMode('api'); setMessage(null) }}><KeyRound size={15} aria-hidden="true" />API 接入</button>
      </div>
      <fieldset disabled={busy}>
        {mode === 'api' ? <div className="ai-fields">
          <label className="form-field ai-field-wide"><span>模型服务商</span>
            <select value={draft.provider} onChange={(event) => setProvider(event.target.value as ProviderId)}>
              {Object.entries(providers).map(([id, provider]) => <option value={id} key={id}>{provider.label}</option>)}
            </select>
            {draft.provider === 'custom' && <small className="ai-field-note"><AlertCircle size={14} aria-hidden="true" />端点需支持 OpenAI Chat Completions 协议。</small>}
          </label>
          <label className="form-field ai-field-wide"><span>Base URL</span><input type="url" required value={draft.baseUrl} onChange={(event) => edit({ baseUrl: event.target.value })} placeholder="https://api.example.com/v1" spellCheck={false} /></label>
          <label className="form-field"><span>Model</span><input required value={draft.model} onChange={(event) => edit({ model: event.target.value })} placeholder="输入服务商提供的模型 ID" spellCheck={false} /></label>
          <label className="form-field"><span>API Key</span><input type="password" autoComplete="off" required value={draft.apiKey} onChange={(event) => edit({ apiKey: event.target.value })} placeholder="输入 API Key" spellCheck={false} /></label>
        </div> : <>
          <div className="ai-agent-heading"><h3>本机 Agent</h3><button className="button-secondary" type="button" disabled={detecting} onClick={() => void detect()}><RefreshCw size={14} className={detecting ? 'spin' : undefined} aria-hidden="true" />重新检测</button></div>
          {detecting && <p className="ai-muted" role="status">正在检测本机登录状态…</p>}
          {detectionError && <p className="form-error" role="alert">{detectionError}</p>}
          {agents.length > 0 && <div className="ai-agents">
            {agents.map((item) => <label className="ai-agent" key={item.id}>
              <input type="radio" name="ai-agent" value={item.id} checked={agent === item.id} disabled={item.status !== 'ready' || detecting} onChange={() => { setAgent(item.id); setMessage(null) }} />
              <span><strong>{agentLabels[item.id]}</strong>{item.status === 'signed_out' && <small>终端登录：<code>{loginCommands[item.id]}</code></small>}</span>
              <span className={item.status === 'ready' ? 'ai-ready' : 'ai-muted'}>{item.status === 'ready' && <Check size={14} aria-hidden="true" />}{statusNames[item.status]}</span>
            </label>)}
          </div>}
        </>}
      </fieldset>
      {message && <p className={`ai-feedback ${message.error ? 'form-error' : 'ai-ready'}`} role={message.error ? 'alert' : 'status'}>
        {message.error ? <AlertCircle size={15} aria-hidden="true" /> : <CircleCheck size={15} aria-hidden="true" />}{message.text}
      </p>}
      <div className="ai-actions">
        <button className="button-quiet" type="button" disabled={busy || (!saved && !draft.baseUrl && !draft.model && !draft.apiKey && !agent)} onClick={clear}><Trash2 size={15} aria-hidden="true" />清除</button>
        <button className="button-primary" disabled={busy || !canTest} type="submit">{busy ? <LoaderCircle size={15} className="spin" aria-hidden="true" /> : <Check size={15} aria-hidden="true" />}{busy ? '测试中…' : '测试并保存'}</button>
      </div>
    </form>
    </div>
    <aside className="panel ai-context" aria-label="连接状态与数据">
      <section>
        <h2><Plug size={15} aria-hidden="true" />当前生效配置</h2>
        {saved ? <div className="ai-saved"><span className="ai-ready"><CircleCheck size={14} aria-hidden="true" />浏览器优先</span><strong>{connectionLabel(saved)}</strong></div>
          : teamProviders[0] ? <div className="ai-saved"><span className="ai-ready"><CircleCheck size={14} aria-hidden="true" />团队托管</span><strong>{teamProviders[0].name} ({teamProviders[0].model})</strong></div>
          : <p className="ai-muted">尚未配置模型连接</p>}
      </section>
      <section>
        <h2><ShieldCheck size={15} aria-hidden="true" />凭据与数据</h2>
        <p>团队托管模型的 API Key 经服务端加密存储，不向浏览器回显明文；个人浏览器配置仅保存在本地，可用于临时覆盖默认模型。</p>
        <p>使用 AI 生成时，所选接口定义会发送给模型服务。请先移除接口示例中的私密凭据和生产数据。</p>
      </section>
    </aside>
  </section>
}
