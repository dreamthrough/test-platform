import { useContext } from 'react'
import { Frame, Platform, Empty, Primary, Tag, percent } from './reference/Layout'
import { Table, Bar, Stat } from './reference/Table'
import { useRef, useState, type FormEvent } from 'react'
import { ArrowLeft, Braces, Check, Globe2, KeyRound, LoaderCircle, Plus, Settings2, ShieldCheck, Trash2 } from 'lucide-react'
import { api, jsonBody } from './lib/api'
import { readEnvironmentSession, saveEnvironmentSession } from './lib/environment'
import { formatDate } from './lib/formatDate'
import type { EnvironmentVariable, TestEnvironment } from './types'

const loginVariables = ['login_account', 'login_password']
const isCredentialVariable = (name: string) => ['access_token', 'login_password'].includes(name.trim())

const authLabels: Record<string, string> = {
  none: '无认证', bearer: 'Bearer Token', basic: 'Basic Auth',
  api_key_header: 'API Key · Header', api_key_query: 'API Key · Query',
  oauth2: 'OAuth 2.0 · Client Credentials',
}

type Props = {
  environments: TestEnvironment[]
  onChange: (environments: TestEnvironment[], message: string) => void
}

export function EnvironmentPage({ environments, onChange }: Props) {
  const [editing, setEditing] = useState<TestEnvironment | 'new' | null>(null)
  const [activating, setActivating] = useState('')
  const [checkingId, setCheckingId] = useState<string | null>(null)
  const [checkingAll, setCheckingAll] = useState(false)
  const [error, setError] = useState('')
  const rows = [...environments].sort((a, b) => Number(b.isActive) - Number(a.isActive) || a.name.localeCompare(b.name, 'zh-CN'))
  const edit = (env: TestEnvironment | 'new') => { setError(''); setEditing(env) }

  const activate = async (env: TestEnvironment) => {
    setActivating(env.id)
    setError('')
    try {
      const result = await api<{ items: TestEnvironment[] }>('/environments/' + env.id + '/activate', jsonBody({}))
      onChange(result.items, '已激活环境「' + env.name + '」')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '激活环境失败')
    } finally {
      setActivating('')
    }
  }

  const {runs,cases,refresh,notify} = useContext(Platform)
  const [selected,setSelected] = useState('')
  const current = rows.find(e => e.id === selected) || rows[0]
  const configured = rows.filter(e => !!e.baseUrl)
  const history = (e:TestEnvironment) => runs.filter(r => r.environmentName === e.name)

  const checkOne = async (env: TestEnvironment) => {
    if (!env.baseUrl) {
      notify(`环境「${env.name}」尚未配置 Base URL`)
      return
    }
    setCheckingId(env.id)
    setError('')
    try {
      const res = await api<{ health: TestEnvironment['health']; environment: TestEnvironment }>(
        `/environments/${env.id}/health`,
        jsonBody({}),
      )
      onChange(
        environments.map((item) => (item.id === env.id ? res.environment : item)),
        `${env.name}：${res.health?.message || '检测完成'}`,
      )
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '连通性检测失败')
    } finally {
      setCheckingId(null)
    }
  }

  const checkAll = async () => {
    setCheckingAll(true)
    setError('')
    try {
      const res = await api<{ items: TestEnvironment[] }>('/environments/health-check', jsonBody({}))
      const healthyCount = res.items.filter((e) => e.health?.healthy).length
      const checkedCount = res.items.filter((e) => !!e.baseUrl).length
      onChange(
        res.items,
        checkedCount
          ? `网关连通性检测完成：${healthyCount}/${checkedCount} 个环境在线`
          : '暂无已配置 Base URL 的环境可检测',
      )
      await refresh()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '批量检测失败')
    } finally {
      setCheckingAll(false)
    }
  }

  const healthLabel = (e: TestEnvironment) => {
    if (!e.baseUrl) return '待配置'
    if (checkingId === e.id || checkingAll) return '检测中'
    const h = e.health
    if (!h) return '待检测'
    if (h.status === 'healthy') return '通过'
    if (h.status === 'degraded' || h.status === 'unreachable') return '失败'
    return '待配置'
  }

  const healthText = (e: TestEnvironment) => {
    if (!e.baseUrl) return '待配置'
    if (checkingId === e.id || checkingAll) return '检测中…'
    const h = e.health
    if (!h) return '未检测'
    if (h.status === 'healthy') return `在线${h.latencyMs ? ` · ${h.latencyMs}ms` : ''}`
    if (h.status === 'degraded') return `异常${h.httpStatus ? ` · ${h.httpStatus}` : ''}`
    if (h.status === 'unreachable') return '不可达'
    return '待配置'
  }

  if (editing) return <Frame desc="维护环境地址、认证和变量。"><EnvironmentEditor current={editing === 'new' ? undefined : editing} onCancel={() => setEditing(null)} onSaved={env => {
    onChange([...environments.filter(item => item.id !== env.id),env], '已保存环境「' + env.name + '」'); setSelected(env.id); setEditing(null)
  }} /></Frame>
  const probed = configured.filter((e) => !!e.health)
  const onlineCount = probed.filter((e) => e.health?.healthy).length
  const latencies = probed.map((e) => e.health?.latencyMs).filter((v): v is number => typeof v === 'number')
  const avgLatency = latencies.length ? Math.round(latencies.reduce((a, b) => a + b, 0) / latencies.length) : null
  return <Frame
    count={rows.length + ' 个环境'}
    onRefresh={() => void checkAll()}
    actions={
      <div style={{ display: 'flex', gap: 8 }}>
        <button type="button" className="btn" disabled={checkingAll || !configured.length} onClick={() => void checkAll()}>
          {checkingAll ? '检测中…' : '检测连通性'}
        </button>
        <Primary onClick={() => edit('new')} disabled={!!activating}>新增环境</Primary>
      </div>
    }
  >
    {error && <div className="form-error environment-error" role="alert">{error}</div>}
    <div className="stack-4"><div className="stats stats--3">
      <Stat label="已接入环境" value={configured.length} unit="个" foot={configured.map(e => e.name).join('、') || '尚未配置网关'} />
      <Stat
        label="网关健康检查"
        value={probed.length ? percent(onlineCount, probed.length) : '待检测'}
        foot={probed.length
          ? `${onlineCount}/${probed.length} 个网关在线${avgLatency !== null ? ` · 平均 ${avgLatency} ms` : ''}`
          : '点击右上角「检测连通性」实时探测网关'}
      />
      <Stat label="变量集" value={rows.filter(e => e.variables.length).length} unit="套" foot={'共 ' + rows.reduce((n,e) => n + e.variables.length,0) + ' 个变量'} />
    </div><div className="card"><div className="toolbar"><span className="card__title" style={{fontSize:'var(--fs-md)'}}>环境列表</span><span className="grow"/><span className="xs muted">健康状态来自真实网关连通性探测（与单条用例失败解耦）</span></div>
      <Table view="envs" empty={!rows.length ? '暂无环境' : undefined}>{[...rows].sort((a,b) => Number(b.isActive) - Number(a.isActive) || (history(b)[0]?.startedAt || '').localeCompare(history(a)[0]?.startedAt || '')).map(e => {
        const records = history(e)
        const last = records[0]
        const h = e.health
        return <tr key={e.id} className="clickable" onClick={() => setSelected(e.id)}><td><button className="link-name strong" onClick={(ev) => { ev.stopPropagation(); edit(e) }}>{e.name}</button><span className="sub">{e.isActive ? '已激活 · ' : ''}{authLabels[e.authType] || e.authType}</span></td>
          <td className="mono" title={e.baseUrl}>{e.baseUrl.replace(/^https?:\/\//,'') || '未配置'}</td>
          <td title={h ? `${h.message}（${formatDate(h.checkedAt)}）` : '点击右侧「检测」探测真实网关连通性'}>
            <Tag value={healthLabel(e)} />
            <div className="xs muted" style={{ marginTop: 2 }}>{healthText(e)}</div>
          </td>
          <td className="num">{cases.filter(c => c.enabled && (!c.environmentId || c.environmentId === e.id)).length}</td>
          <td className="small muted" title={last ? `${last.name} · ${formatDate(last.startedAt)}` : '尚无测试执行'}>{last ? `${formatDate(last.startedAt).slice(11,16)} · ${last.status === 'passed' ? '通过' : last.finishedAt ? '失败' : '执行中'}` : '—'}</td>
          <td><Bar value={percent(records.length,runs.length)} /></td>
          <td className="actions">
            {e.baseUrl && <button className="btn--link small" disabled={checkingId === e.id || checkingAll} onClick={(ev) => { ev.stopPropagation(); void checkOne(e) }}>{checkingId === e.id ? '检测中' : '检测'}</button>}
            <button className="btn--link small" onClick={(ev) => { ev.stopPropagation(); setSelected(e.id) }}>变量</button>
            <button className="btn--link small" onClick={(ev) => { ev.stopPropagation(); edit(e) }}>编辑</button>
            {!e.isActive && <button className="btn--link small" disabled={!!activating} onClick={(ev) => { ev.stopPropagation(); void activate(e) }}>激活</button>}
          </td>
        </tr>
      })}</Table>
    </div>
    {current && <div className="split split--wide"><div className="card"><div className="card__head"><div><div className="card__title">{current.name} · 变量集</div><div className="card__sub">执行与接口 Authorize 调试时均可直接引用</div></div><span className="grow"/><button className="btn btn--sm" onClick={() => edit(current)}>编辑变量</button></div>
      <ul className="list">{current.variables.map(v => <li key={v.name}><span className="t"><strong>{v.name}</strong>{!v.secret && v.value ? <span className="mono">{v.value}</span> : null}</span><span className="small muted">{v.secret ? (v.hasSecret ? '敏感变量 · 已加密托管' : '敏感变量 · 待配置') : '普通变量'}</span></li>)}</ul>
      {!current.variables.length && <Empty>尚未添加变量</Empty>}</div>
      <div className="card">
        <div className="card__head">
          <div>
            <div className="card__title">{current.name} · 网关连通性与最近执行</div>
            <div className="card__sub">
              {current.health
                ? `${current.health.message}（${formatDate(current.health.checkedAt)}）`
                : current.baseUrl ? '尚未探测网关连通性' : '请先配置 Base URL'}
            </div>
          </div>
          <span className="grow"/>
          {current.baseUrl && (
            <button type="button" className="btn btn--sm" disabled={checkingId === current.id || checkingAll} onClick={() => void checkOne(current)}>
              {checkingId === current.id ? '检测中…' : '立即检测'}
            </button>
          )}
        </div>
        <ul className="list">
          {history(current).slice(0,5).map(r => <li key={r.id}><a className="t" href={'#/report-detail/'+r.id}>{r.name}<span>最近测试报告 · {formatDate(r.startedAt)}</span></a><Tag value={r.status === 'passed' ? '通过' : r.finishedAt ? '失败' : '执行中'} /></li>)}
        </ul>
        {!history(current).length && <Empty>尚无测试执行记录</Empty>}
      </div>
    </div>}
    </div>
  </Frame>
}

function EnvironmentEditor({ current, onCancel, onSaved }: {
  current?: TestEnvironment
  onCancel: () => void
  onSaved: (environment: TestEnvironment) => void
}) {
  const [session] = useState(() => current ? readEnvironmentSession(current.id) : null)
  const [name, setName] = useState(current?.name || '')
  const [baseUrl, setBaseUrl] = useState(current?.baseUrl || '')
  const [authType, setAuthType] = useState(current?.authType || 'none')
  const [auth, setAuth] = useState(session?.auth || {})
  const [timeoutSec, setTimeoutSec] = useState(String(current?.timeoutSec || session?.timeoutSec || 10))
  const [clearAuthSecrets, setClearAuthSecrets] = useState(false)
  const [variables, setVariables] = useState(() => (current?.variables || []).map((variable, id) => ({
    ...variable,
    id,
    value: variable.secret ? (variable.name === 'access_token' && session?.tokenBaseUrl && session.tokenBaseUrl !== current?.baseUrl
      ? '' : session?.secretVariables[variable.name] || '') : variable.value || '',
  })))
  const nextId = useRef(variables.length)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const updateVariable = (id: number, patch: Partial<EnvironmentVariable>) => {
    setVariables((rows) => rows.map((row) => row.id === id ? { ...row, ...patch } : row))
  }

  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setSaving(true)
    setError('')
    const settingsVariables = variables.map((row) => ({ name: row.name.trim(), value: row.value, secret: row.secret || isCredentialVariable(row.name) }))
    const secretVariables = Object.fromEntries(settingsVariables.filter((row) => row.secret && row.value !== '').map((row) => [row.name, row.value]))
    try {
      const nonEmptyAuth = Object.fromEntries(Object.entries(auth).filter(([, value]) => typeof value === 'string' && value.trim() !== ''))
      const request = jsonBody({
        name, baseUrl, authType,
        variables: settingsVariables.map((row) => ({
          name: row.name, secret: row.secret, value: row.secret ? undefined : row.value,
        })),
        authSecrets: nonEmptyAuth,
        secretVariables,
        timeoutSec: Number(timeoutSec) || 10,
        clearAuthSecrets,
      })
      const env = await api<TestEnvironment>(current ? '/environments/' + current.id : '/environments', {
        ...request, method: current ? 'PUT' : 'POST',
      })
      if (session?.tokenBaseUrl && secretVariables.access_token === session.secretVariables.access_token) {
        const changedLogin = loginVariables.some((key) => {
          const previous = current?.variables.find(({ name }) => name === key)
          const oldValue = previous?.secret ? session.secretVariables[key] : previous?.value
          return (settingsVariables.find(({ name }) => name === key)?.value || '') !== (oldValue || '')
        })
        if (session.tokenBaseUrl !== env.baseUrl || changedLogin) delete secretVariables.access_token
      }
      saveEnvironmentSession(env.id, { auth: clearAuthSecrets ? {} : auth, secretVariables, timeoutSec: Number(timeoutSec) || 10,
        tokenBaseUrl: secretVariables.access_token ? env.baseUrl : undefined })
      onSaved(env)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存环境失败')
    } finally {
      setSaving(false)
    }
  }

  return <div className="environment-editor">
    <button className="button-quiet" disabled={saving} onClick={onCancel}><ArrowLeft size={14} />返回环境列表</button>
    <form className="settings-layout" onSubmit={(event) => void save(event)}>
      <section className="panel settings-panel">
        <div className="settings-section-head">
          <div className="settings-section-icon"><Globe2 size={16} /></div>
          <div><h2>{current ? '编辑环境' : '新建环境'}</h2></div>
          {current?.isActive && <span className="environment-badge"><i />已激活</span>}
        </div>
        <div className="form-grid two">
          <label className="form-field"><span>环境名称</span><input required value={name} onChange={(event) => setName(event.target.value)} placeholder="例如：测试环境 A" /></label>
          <label className="form-field"><span>Base URL</span><div className="url-input"><Globe2 size={14} /><input value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} placeholder="https://api.test.example.com" /></div></label>
        </div>
        <div className="divider" />
        <div className="settings-section-head auth-head">
          <div className="settings-section-icon navy"><KeyRound size={16} /></div>
          <div><h2>默认认证</h2><p>凭据经服务端加密托管（只写不回显明文），可供团队成员、定时与 CI 执行使用。</p></div>
          {!!current?.configuredAuthKeys?.length && !clearAuthSecrets && (
            <button type="button" className="button-quiet" onClick={() => { setClearAuthSecrets(true); setAuth({}) }}>清除已托管认证</button>
          )}
        </div>
        {!!current?.configuredAuthKeys?.length && !clearAuthSecrets && (
          <p className="muted">已加密托管字段：{current.configuredAuthKeys.join('、')}（留空则保持原值，填写则覆盖更新）</p>
        )}
        <label className="form-field"><span>认证类型</span>
          <select value={authType} onChange={(event) => setAuthType(event.target.value)}>
            {Object.entries(authLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <AuthFields type={authType} values={auth} configuredKeys={clearAuthSecrets ? [] : (current?.configuredAuthKeys || [])} put={(key, value) => { setClearAuthSecrets(false); setAuth((draft) => ({ ...draft, [key]: value })) }} />
        {authType === 'bearer' && <p className="muted">需要登录的用例优先使用 <code>access_token</code>。没有令牌时，可用下方的 <code>login_account</code> 和 <code>login_password</code> 自动登录。新令牌会作为敏感变量加密保存。</p>}
        <div className="divider" />
        <div className="settings-section-head">
          <div className="settings-section-icon"><Braces size={16} /></div>
          <div><h2>环境变量</h2><p>在用例中使用 <code>{'${变量名}'}</code>。敏感值由服务端加密托管，不回显明文。</p></div>
          {authType === 'bearer' && loginVariables.some((key) => !variables.some(({ name }) => name.trim() === key)) &&
            <button type="button" className="button-secondary" onClick={() => {
              const missing = loginVariables.filter((key) => !variables.some(({ name }) => name.trim() === key))
                .map((name) => ({ id: nextId.current++, name, value: '', secret: true }))
              setVariables((rows) => [...rows, ...missing])
            }}><Plus size={14} />添加登录变量</button>}
          <button type="button" className="button-secondary" onClick={() => {
            const id = nextId.current++
            setVariables((rows) => [...rows, { id, name: '', value: '', secret: false }])
          }}><Plus size={14} />添加变量</button>
        </div>
        {variables.length > 0 && <div className="environment-variables">
          {variables.map((variable, index) => <div className="environment-variable" key={variable.id}>
            <label className="form-field"><span>变量名</span><input aria-label={'变量名 ' + (index + 1)} required value={variable.name} onChange={(event) => updateVariable(variable.id, { name: event.target.value })} placeholder="account_id" /></label>
            <label className="form-field"><span>变量值</span><input aria-label={'变量值 ' + (index + 1)} autoComplete="off" type={variable.secret || isCredentialVariable(variable.name) ? 'password' : 'text'} value={variable.value} placeholder={variable.hasSecret ? '已加密托管（留空保持不变）' : ''} onChange={(event) => updateVariable(variable.id, { value: event.target.value })} /></label>
            <label className="checkbox-line"><input aria-label={'敏感值 ' + (index + 1)} type="checkbox" disabled={isCredentialVariable(variable.name)} checked={variable.secret || isCredentialVariable(variable.name)} onChange={(event) => updateVariable(variable.id, { secret: event.target.checked })} /><span>敏感值</span></label>
            <button type="button" className="row-open danger-action" title="移除变量" aria-label={'移除变量 ' + (index + 1)} onClick={() => setVariables((rows) => rows.filter((row) => row.id !== variable.id))}><Trash2 size={14} /></button>
          </div>)}
        </div>}
        {error && <div className="form-error" role="alert">{error}</div>}
        <div className="settings-actions environment-save-actions">
          <button type="button" className="button-quiet" disabled={saving} onClick={onCancel}>取消</button>
          <button type="submit" className="button-primary" disabled={saving || !name.trim()}>{saving ? <LoaderCircle className="spin" size={14} /> : <Check size={14} />}保存环境</button>
        </div>
      </section>
      <aside className="settings-aside">
        <div className="aside-heading"><Settings2 size={15} /><b>运行参数</b></div>
        <label className="form-field"><span>单请求超时</span><div className="input-suffix"><input value={timeoutSec} onChange={(event) => setTimeoutSec(event.target.value)} type="number" min="1" max="60" /><span>秒</span></div></label>
        <div className="checkbox-line"><ShieldCheck size={14} /><span>TLS 证书校验始终开启</span></div>
      </aside>
    </form>
  </div>
}

function AuthFields({ type, values, configuredKeys = [], put }: { type: string; values: Record<string, string>; configuredKeys?: string[]; put: (key: string, value: string) => void }) {
  const field = (label: string, key: string, secret = true, placeholder = '') => (
    <label className="form-field" key={key}>
      <span>{label}</span>
      <input
        type={secret ? 'password' : 'text'}
        autoComplete="off"
        value={values[key] || ''}
        onChange={(event) => put(key, event.target.value)}
        placeholder={configuredKeys.includes(key) ? '已加密托管（留空保持不变）' : placeholder}
      />
    </label>
  )
  if (type === 'none') return null
  if (type === 'basic') return <div className="form-grid two">{field('用户名', 'username', false)}{field('密码', 'password')}</div>
  if (type === 'api_key_header' || type === 'api_key_query') return <div className="form-grid two">{field(type === 'api_key_query' ? 'Query 参数名' : 'Header 名称', 'apiKeyName', false)}{field('API Key', 'apiKey')}</div>
  if (type === 'oauth2') return <div className="form-grid two">{field('Token URL', 'tokenUrl', false, 'https://auth.test.example.com/oauth/token')}{field('Client ID', 'clientId', false)}{field('Client Secret', 'clientSecret')}{field('Scope（可选）', 'scope', false)}</div>
  return <div className="form-grid">{field('Bearer Token', 'token')}</div>
}
