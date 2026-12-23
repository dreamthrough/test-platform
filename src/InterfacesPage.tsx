import { useContext, useEffect, useRef, useState } from 'react'
import { AlertTriangle, ArrowUpRight, Braces, GitCompareArrows, LockKeyhole, Play, TestTube2, Zap } from 'lucide-react'
import { Empty, Frame, Icon, Method, Platform, Primary, Select, Stamp, Tag } from './reference/Layout'
import { EndpointTryIt } from './EndpointTryIt'
import { MethodPill, Modal } from './WorkbenchUI'
import { api, jsonBody } from './lib/api'
import {
  formatJson,
  initialParameterValues,
  parameterKey,
  parameterLocationLabel,
  parameterPlaceholder,
  parseBodyObject,
  preferredSchema,
  requestBodyFields,
  schemaConstraintLabels,
  schemaDisplayType,
  schemaExample,
  schemaHint,
} from './lib/schemaForm'
import { formatDate } from './lib/formatDate'
import type { Endpoint, EndpointAuthScheme, EndpointResponse, PageKey, Schema, SpecDiffDetail, SpecDiffSummary, TestCase, TestEnvironment } from './types'

export type SpecSummary = {
  id: number
  title: string
  sourceLabel: string
  sourceLocation?: string | null
  endpointCount: number
  importedAt: string
}

export function isCaseLinkedToEndpoint(item: TestCase, id: string) {
  return item.endpointId === id || !!item.steps?.some((step) => step.endpointId === id)
}

function specSource(spec?: SpecSummary) {
  if (!spec) return 'OpenAPI'
  return spec.sourceLocation || spec.sourceLabel.replace(/^在线文档 · /, '') || spec.title
}

export function InterfacesPage({ endpoints, specs, activeEnvironment, loaded, ready, environments, busy, onRun, onRefresh, onImport, onGenerateSingle, onPage }: {
  endpoints: Endpoint[]
  specs: SpecSummary[]
  activeEnvironment?: TestEnvironment
  loaded: boolean
  ready: boolean
  environments: TestEnvironment[]
  busy: boolean
  onRun: (ids: string[]) => Promise<void>
  onRefresh: () => Promise<void>
  onImport: () => void
  onGenerateSingle: (endpoint: Endpoint) => void
  onPage: (page: PageKey) => void
}) {
  const [methodFilter, setMethodFilter] = useState('')
  const [moduleFilter, setModuleFilter] = useState('')
  const [sourceFilter, setSourceFilter] = useState('')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [trialEndpoint, setTrialEndpoint] = useState<Endpoint | null>(null)
  const [query, setQuery] = useState('')
  const [refreshing, setRefreshing] = useState(false)
  const list = useRef<HTMLDivElement>(null)
  const searchText = query.trim().toLowerCase()
  const methods = Array.from(new Set(endpoints.map((endpoint) => endpoint.method))).sort()
  const modules = Array.from(new Set(endpoints.flatMap((endpoint) => endpoint.tags))).sort((a, b) => a.localeCompare(b, 'zh-CN'))
  const specsById = new Map(specs.map((spec) => [spec.id, spec]))
  const searchTerms = searchText.split(/\s+/)
  const filtered = endpoints.filter((endpoint) => {
    const sourceIds = endpoint.specIds || [endpoint.specId]
    if (methodFilter && endpoint.method !== methodFilter) return false
    if (moduleFilter && !endpoint.tags.includes(moduleFilter)) return false
    if (sourceFilter && !sourceIds.includes(Number(sourceFilter))) return false
    if (!searchText) return true
    const sources = sourceIds.map((id) => specsById.get(id)).filter((spec) => spec !== undefined)
    const text = [endpoint.method, endpoint.path, endpoint.summary, endpoint.operationId, ...endpoint.tags,
      ...sources.flatMap((spec) => [spec.title, specSource(spec)])].join(' ').toLowerCase()
    return searchTerms.every((term) => text.includes(term))
  }).sort((a, b) => Number(a.path === '/') - Number(b.path === '/'))
  useEffect(() => { if (list.current) list.current.scrollTop = 0 }, [searchText, methodFilter, moduleFilter, sourceFilter])

  const refresh = async () => {
    setRefreshing(true)
    try { await onRefresh() }
    finally { setRefreshing(false) }
  }

  const { cases, notify } = useContext(Platform)
  const [creating, setCreating] = useState(false)
  const [diffOpen, setDiffOpen] = useState(false)
  const [switching, setSwitching] = useState(false)
  const activate = async (id: string) => {
    if (!id) return
    setSwitching(true)
    try { await api('/environments/' + id + '/activate', jsonBody({})); await onRefresh() }
    catch (e) { notify(e instanceof Error ? e.message : '切换失败') }
    finally { setSwitching(false) }
  }
  const selected = endpoints.find((item) => item.id === selectedId)
  return <Frame count={endpoints.length + ' 个接口'} customHead={<div className="head">
    <div><h1 className="page__title">接口管理</h1><p className="page__desc">集中管理接口定义、调试请求、关联用例与依赖</p></div>
    <div className="head__acts"><div className="envsel"><span>运行环境</span>
      <Select label="运行环境" value={activeEnvironment?.id || ''} disabled={busy || switching} set={(id) => id === 'new' ? onPage('environment') : void activate(id)}>
        {!activeEnvironment && <option value="">请选择环境</option>}{environments.map((env) => <option key={env.id} value={env.id}>{env.name}</option>)}<option value="new">管理测试环境…</option>
      </Select></div>
      <button className="btn" onClick={onImport}><Icon name="upload" />导入接口文档</button>
      <button className="btn" onClick={() => setDiffOpen(true)}><GitCompareArrows size={14} />变更 Diff</button>
      <button className="btn" disabled={refreshing} onClick={refresh}><Icon name="refresh" />刷新接口</button>
      <Primary onClick={() => setCreating(true)}>新建接口</Primary>
    </div>
  </div>}>
    <div className="summary"><span><b>{endpoints.length}</b>已登记接口</span><span><b>{modules.length}</b>路径模块</span><span><b>{methods.length}</b>请求方法</span><span><b>{specs.length}</b>数据来源</span></div>
    <div className="card query"><div className="query__inner">
      <label className="query__search"><Icon name="search" /><input id="interface-catalog-search" type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索路径、名称、方法或来源..." aria-label="搜索接口" /></label>
      <div className="query__selects">
        <Select label="请求方法" value={methodFilter} set={setMethodFilter}><option value="">全部方法</option>{methods.map((v) => <option key={v}>{v}</option>)}</Select>
        <Select label="路径模块" value={moduleFilter} set={setModuleFilter}><option value="">全部模块</option>{modules.map((v) => <option key={v}>{v}</option>)}</Select>
        <Select label="数据来源" value={sourceFilter} set={setSourceFilter}><option value="">全部来源</option>{specs.map((v) => <option key={v.id} value={v.id}>{v.title}</option>)}</Select>
      </div>
    </div></div>
    <div className="card listcard"><div className="listcard__head"><span className="listcard__title">接口列表</span><span className="listcard__count">{filtered.length} / {endpoints.length} 个接口</span></div>
      <div className="table-wrap" ref={list}><table className="table">
        <colgroup>{['31%', '26%', '13%', '8%', '22%'].map((width) => <col key={width} style={{ width }} />)}</colgroup>
        <thead><tr><th>接口名称</th><th>请求方法 / 路径</th><th>更新时间</th><th style={{ textAlign: 'center' }}>用例数</th><th>操作</th></tr></thead>
        <tbody>{filtered.map((item) => {
          const linked = cases.filter((c) => isCaseLinkedToEndpoint(c, item.id))
          return <tr key={item.id}>
            <td><div className="api__name"><button className="api-name-button" title="调试接口" onClick={() => setTrialEndpoint(item)}>{item.summary || item.operationId || item.path}</button></div><div className="api__module">{item.tags.join(' / ') || '未分组'}</div></td>
            <td><div className="route"><Method method={item.method} /><span className="route__path">{item.path}</span></div></td>
            <td><Stamp date={item.updatedAt || specsById.get(item.specId)?.importedAt} /></td>
            <td className="num-cell"><a title="查看相关用例" href={'#/cases?endpoint=' + encodeURIComponent(item.id)}>{linked.length}</a></td>
            <td><div className="ops"><button className="btn" onClick={() => setSelectedId(item.id)}>详情</button>
              {linked.length ? <button className="btn" disabled={busy} onClick={() => { if (window.confirm('确认在「' + (activeEnvironment?.name || '当前环境') + '」中运行此接口关联的 ' + linked.length + ' 条用例？将跳过不适用或停用的用例。')) void onRun(linked.map((c) => c.id)) }}>运行全部用例</button> : <button className="btn" onClick={() => onGenerateSingle(item)}>生成用例</button>}
            </div></td>
          </tr>
        })}
        {!filtered.length && <tr className="empty-row"><td colSpan={5}><div className="empty__title">{!loaded ? '正在加载接口…' : !ready ? '接口列表加载失败' : '没有匹配的接口'}</div><p>换个关键词，或点右上角「导入接口文档」把文档里的接口登记进来。</p></td></tr>}
        </tbody>
      </table></div>
    </div>
    {selected && <Modal title="接口详情" subtitle={selected.summary} variant="endpoint-info" onClose={() => setSelectedId(null)}><EndpointDetail endpoint={selected} activeEnvironment={activeEnvironment} onGenerate={() => { setSelectedId(null); onGenerateSingle(selected) }} onPage={(page) => { if (page === 'cases') location.hash = '/cases?endpoint=' + encodeURIComponent(selected.id); else onPage(page) }} /></Modal>}
    {trialEndpoint && <EndpointTrialDialog endpoint={trialEndpoint} activeEnvironment={activeEnvironment} onClose={() => setTrialEndpoint(null)} onPage={onPage} />}
    {creating && <NewEndpoint endpoints={endpoints} close={() => setCreating(false)} done={async () => { setCreating(false); await onRefresh(); notify('已新建接口') }} />}
    {diffOpen && <SpecDiffModal onClose={() => setDiffOpen(false)} onRunImpacted={(ids) => { setDiffOpen(false); void onRun(ids) }} busy={busy} />}
  </Frame>
}

function SpecDiffModal({ onClose, onRunImpacted, busy }: { onClose: () => void; onRunImpacted: (ids: string[]) => void; busy: boolean }) {
  const [diffs, setDiffs] = useState<SpecDiffSummary[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [detail, setDetail] = useState<SpecDiffDetail | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    setLoading(true)
    void api<{ items: SpecDiffSummary[] }>('/specs/diffs?limit=30')
      .then(({ items }) => {
        setDiffs(items)
        if (items[0]) setSelectedId(items[0].id)
      })
      .finally(() => setLoading(false))
  }, [])

  useEffect(() => {
    if (!selectedId) { setDetail(null); return }
    void api<SpecDiffDetail>(`/specs/diffs/${selectedId}`).then(setDetail).catch(() => setDetail(null))
  }, [selectedId])

  const runnableImpacted = (detail?.impactedCases || []).filter((item) => item.enabled).map((item) => item.caseId)

  return (
    <Modal title="OpenAPI 接口变更 Diff 与影响分析" subtitle="每次导入或 CI 同步新版接口文档时自动生成变更记录与受影响用例清单。" onClose={onClose} variant="endpoint-info">
      {loading ? (
        <Empty>正在读取变更记录…</Empty>
      ) : !diffs.length ? (
        <Empty>暂无变更记录。导入或 CI 同步同名接口文档的新版本后，此处将自动展示新增、变更、移除接口与受影响用例。</Empty>
      ) : (
        <div className="split">
          <div className="card">
            <div className="card__head"><div className="card__title">变更历史 ({diffs.length})</div></div>
            <ul className="list">
              {diffs.map((item) => (
                <li
                  key={item.id}
                  className={item.id === selectedId ? 'clickable is-active' : 'clickable'}
                  onClick={() => setSelectedId(item.id)}
                >
                  <span className="t">
                    <strong>{item.title}</strong>
                    <span>
                      +{item.addedCount} / ~{item.changedCount} / -{item.removedCount}
                      {item.breakingCount > 0 ? ` · ${item.breakingCount} 项破坏性` : ''} · 影响 {item.impactedCaseCount} 条用例 · {formatDate(item.createdAt)}
                    </span>
                  </span>
                  {item.breakingCount > 0 && <Tag value="破坏性" />}
                </li>
              ))}
            </ul>
          </div>
          <div className="stack-4">
            {detail ? (
              <>
                <div className="card">
                  <div className="card__head">
                    <div className="card__title">{detail.title} · 变更明细</div>
                    <span className="small muted">{detail.sourceLabel}</span>
                  </div>
                  <div className="card__body diff-list">
                    {detail.diff.removed.map((ep) => (
                      <div key={`rm-${ep.method}-${ep.path}`} className="diff-entry diff-entry--removed">
                        <div className="diff-entry__head">
                          <Tag value="移除" />
                          <MethodPill method={ep.method} />
                          <code className="diff-entry__path">{ep.path}</code>
                          <span className="small muted">{ep.summary}</span>
                        </div>
                      </div>
                    ))}
                    {detail.diff.changed.map((ep) => (
                      <div key={`ch-${ep.method}-${ep.path}`} className={'diff-entry' + (ep.breaking ? ' diff-entry--breaking' : '')}>
                        <div className="diff-entry__head">
                          <Tag value={ep.breaking ? '破坏性变更' : '变更'} />
                          <MethodPill method={ep.method} />
                          <code className="diff-entry__path">{ep.path}</code>
                        </div>
                        <ul className="diff-entry__changes">
                          {ep.changes.map((line, i) => <li key={i}>{line}</li>)}
                        </ul>
                      </div>
                    ))}
                    {detail.diff.added.map((ep) => (
                      <div key={`add-${ep.method}-${ep.path}`} className="diff-entry diff-entry--added">
                        <div className="diff-entry__head">
                          <Tag value="新增" />
                          <MethodPill method={ep.method} />
                          <code className="diff-entry__path">{ep.path}</code>
                          <span className="small muted">{ep.summary}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
                <div className="card">
                  <div className="card__head">
                    <div className="card__title">受影响用例 ({detail.impactedCases.length})</div>
                    {runnableImpacted.length > 0 && (
                      <button className="btn btn--primary btn--sm" disabled={busy} onClick={() => onRunImpacted(runnableImpacted)}>
                        <Play size={12} />回归受影响用例 ({runnableImpacted.length})
                      </button>
                    )}
                  </div>
                  {detail.impactedCases.length ? (
                    <ul className="list">
                      {detail.impactedCases.map((item) => (
                        <li key={item.caseId}>
                          <span className="t">
                            <strong>{item.name}</strong>
                            <span>{item.method} {item.path} · {item.reasons.join('；')}</span>
                          </span>
                          <Tag value={item.breaking ? '需核对' : '已关联'} />
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <Empty>本次接口变更未影响已有测试用例</Empty>
                  )}
                </div>
              </>
            ) : (
              <Empty>选择左侧变更记录查看详情</Empty>
            )}
          </div>
        </div>
      )}
    </Modal>
  )
}

function NewEndpoint({ endpoints, close, done }: { endpoints: Endpoint[]; close: () => void; done: () => Promise<void> }) {
  const [name, setName] = useState('')
  const [method, setMethod] = useState('GET')
  const [path, setPath] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const submit = async () => {
    const route = path.trim()
    if (!/^\/(?!\/)[^?#\s]*$/.test(route)) return setError('请填写以 / 开头的路径，不含查询参数。')
    if (endpoints.some((e) => e.method === method && e.path === route)) return setError('已存在同方法和路径的接口。')
    setSaving(true)
    try {
      const parameters = [...route.matchAll(/\{(\w+)\}/g)].map((m) => ({ name: m[1], in: 'path', required: true, schema: { type: 'string' } }))
      const spec = { openapi: '3.0.3', info: { title: name.trim(), version: '1' }, paths: { [route]: { [method.toLowerCase()]: { summary: name.trim(), parameters, responses: { 200: { description: 'OK' } } } } } }
      const form = new FormData()
      form.append('file', new File([JSON.stringify(spec)], 'manual-' + Date.now() + '.json', { type: 'application/json' }))
      await api('/specs/import-file', { method: 'POST', body: form })
      await done()
    } catch (e) { setError(e instanceof Error ? e.message : '保存失败') } finally { setSaving(false) }
  }
  return <Modal title="新建接口" subtitle="登记接口名称、请求方法和路径，默认预期 HTTP 200。" onClose={close}>
    <label className="form-field">接口名称<input value={name} onChange={(e) => setName(e.target.value)} /></label>
    <div className="form-grid two"><label className="form-field">请求方法<select value={method} onChange={(e) => setMethod(e.target.value)}>{['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].map((v) => <option key={v}>{v}</option>)}</select></label>
      <label className="form-field">接口路径<input value={path} placeholder="/api/orders" onChange={(e) => setPath(e.target.value)} /></label></div>
    {error && <div className="form-error">{error}</div>}
    <div className="modal-actions"><button className="btn" onClick={close}>取消</button><Primary disabled={!name.trim() || !path || saving} onClick={submit}>保存接口</Primary></div>
  </Modal>
}

function EndpointDetail({ endpoint, activeEnvironment, onGenerate, onPage }: { endpoint: Endpoint; activeEnvironment?: TestEnvironment; onGenerate: () => void; onPage: (page: PageKey) => void }) {
  const [parameterValues, setParameterValues] = useState<Record<string, string>>(() => initialParameterValues(endpoint.params))
  const [bodyValue, setBodyValue] = useState(() => formatJson(schemaExample(endpoint.body?.schema)))
  useEffect(() => {
    setParameterValues(initialParameterValues(endpoint.params))
    setBodyValue(formatJson(schemaExample(endpoint.body?.schema)))
  }, [endpoint.id, endpoint.params, endpoint.body])
  const responseEntries = Object.entries(endpoint.responses || {})
  const bodyFieldCount = requestBodyFields(endpoint.body?.schema).length
  const parameterCount = endpoint.params.length + apiKeyParameterSchemes(endpoint).length
  const resetRequest = () => {
    setParameterValues(initialParameterValues(endpoint.params))
    setBodyValue(formatJson(schemaExample(endpoint.body?.schema)))
  }
  const consoleSection = useRef<HTMLDivElement>(null)
  const previewQuery = endpoint.params.filter((item) => item.in === 'query').map((item) => `${item.name}=${parameterValues[parameterKey(item)] || `{${item.name}}`}`).join('&')
  const previewPath = endpoint.path.replace(/\{([^}]+)\}/g, (_, name: string) => parameterValues[`path:${name}`] || `{${name}}`)
  return <div className="endpoint-detail">
    <div className="endpoint-detail-head">
      <div className="endpoint-detail-title"><MethodPill method={endpoint.method} /><code>{endpoint.path}</code><span>{endpoint.summary || endpoint.operationId || '未命名接口'}</span></div>
      <div className="endpoint-detail-actions"><button className="button-primary" onClick={() => consoleSection.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })}><Play size={14} />调试接口</button><button className="button-secondary" onClick={onGenerate}><Zap size={14} />生成测试用例</button><button className="button-quiet" onClick={() => onPage('cases')}><TestTube2 size={13} />查看相关用例<ArrowUpRight size={12} /></button></div>
    </div>
    <div className="endpoint-detail-meta"><span><b>operationId</b>{endpoint.operationId || '未提供'}</span><span><b>模块</b>{endpoint.tags.join(' / ') || '默认模块'}</span><span><b>请求预览</b><code>{endpoint.method} {previewPath}{previewQuery ? `?${previewQuery}` : ''}</code></span></div>
    <div className="endpoint-detail-grid">
      <div className="endpoint-request-panel">
        <div className="detail-section-title"><div><h3>请求参数与字段约束</h3><p>导入接口文档时同步带出参数、字段类型及校验规则</p></div><span>{parameterCount} 个参数{bodyFieldCount ? ` · ${bodyFieldCount} 个字段` : ''}</span></div>
        <EndpointRequestFields endpoint={endpoint} parameterValues={parameterValues} bodyValue={bodyValue}
          onParameterChange={(key, value) => setParameterValues((current) => ({ ...current, [key]: value }))}
          onBodyChange={setBodyValue} onPage={onPage} />
      </div>
      <div className="endpoint-response-panel">
        <div className="detail-section-title"><div><h3>响应定义</h3><p>状态码、响应示例与响应头均来自接口文档</p></div><span>{responseEntries.length} 个状态</span></div>
        {responseEntries.length ? <div className="response-list">{responseEntries.map(([status, response]) => <ResponseCard key={status} status={status} response={response} />)}</div> : <div className="detail-empty"><AlertTriangle size={15} /><span>文档未提供响应定义。</span></div>}
      </div>
    </div>
    <div ref={consoleSection}><EndpointTryIt endpoint={endpoint} environment={activeEnvironment}
      parameterValues={parameterValues} bodyValue={bodyValue} onReset={resetRequest} onPageChange={(page) => setParameterValues((current) => ({ ...current, 'query:page': String(page) }))}
      onConfigureEnvironment={() => onPage('environment')} /></div>
  </div>
}

function SchemaConstraintTags({ schema }: { schema?: Schema }) {
  const labels = schemaConstraintLabels(schema)
  if (!labels.length) return null
  return <span className="schema-constraint-tags">{labels.map((label) => <code key={label}>{label}</code>)}</span>
}

function RequestBodyFieldConstraints({ schema, mediaType }: { schema?: Schema; mediaType?: string }) {
  const fields = requestBodyFields(schema)
  if (!fields.length) return null
  return <div className="request-body-constraints">
    <div className="request-body-constraints-head">
      <span>请求体字段与约束</span>
      <small>{mediaType || 'application/json'} · {fields.length} 个字段</small>
    </div>
    <div className="request-body-constraints-scroll">
      <table>
        <thead><tr><th>字段</th><th>类型</th><th>要求</th><th>约束</th><th>说明</th></tr></thead>
        <tbody>{fields.map((field) => <tr key={field.path}>
          <td><code style={{ paddingLeft: field.depth * 12 }}>{field.name}</code></td>
          <td><span>{field.type}</span></td>
          <td><span className={field.required ? 'field-required' : 'field-optional'}>{field.required ? '必填' : '可选'}</span></td>
          <td>{field.constraints.length ? <span className="schema-constraint-tags compact">{field.constraints.map((label) => <code key={label}>{label}</code>)}</span> : <span className="field-optional">无额外约束</span>}</td>
          <td>{field.description || '—'}</td>
        </tr>)}</tbody>
      </table>
    </div>
  </div>
}

function RequestBodyValueFields({ schema, bodyValue, onBodyChange }: {
  schema?: Schema
  bodyValue: string
  onBodyChange: (value: string) => void
}) {
  const objectSchema = preferredSchema(schema)
  const properties = Object.entries(objectSchema.properties || {})
  if (!properties.length) return null
  const required = new Set(objectSchema.required || [])
  const body = parseBodyObject(bodyValue) || {}

  const setField = (name: string, rawValue: string, field: Schema) => {
    const nextBody = { ...body }
    if (rawValue === '') {
      delete nextBody[name]
    } else if (field.type === 'integer') {
      nextBody[name] = Number.parseInt(rawValue, 10)
    } else if (field.type === 'number') {
      nextBody[name] = Number(rawValue)
    } else if (field.type === 'boolean') {
      nextBody[name] = rawValue === 'true'
    } else {
      nextBody[name] = rawValue
    }
    onBodyChange(formatJson(nextBody))
  }

  return <div className="request-body-values">
    <div className="request-body-values-head">
      <span>请求体参数</span>
      <small>直接填写字段值；清空会从 JSON 中移除该字段</small>
    </div>
    <div className="request-body-value-list">
      {properties.map(([name, rawField]) => {
        const field = preferredSchema(rawField)
        const current = body[name]
        const displayValue = current === null || current === undefined ? '' : String(current)
        return <label className="request-body-value-field" key={name}>
          <span>
            <b>{name}</b>
            {required.has(name) ? <em>必填</em> : <i>可选</i>}
            <small>{field.description || schemaDisplayType(rawField)}</small>
            <SchemaConstraintTags schema={rawField} />
          </span>
          {field.enum?.length ? <select value={displayValue} onChange={(event) => setField(name, event.target.value, field)}>
            <option value="">不提交</option>
            {field.enum.map((option) => <option key={String(option)} value={String(option)}>{String(option)}</option>)}
          </select> : field.type === 'boolean' ? <select value={displayValue} onChange={(event) => setField(name, event.target.value, field)}>
            <option value="">不提交</option><option value="true">true</option><option value="false">false</option>
          </select> : field.type === 'string' || field.type === 'integer' || field.type === 'number' ? <input
            type={field.type === 'integer' || field.type === 'number' ? 'number' : 'text'}
            step={field.type === 'integer' ? '1' : field.type === 'number' ? 'any' : undefined}
            value={displayValue}
            onChange={(event) => setField(name, event.target.value, field)}
            placeholder="不提交"
          /> : <span className="request-body-complex-field">复杂字段，请在下方 JSON 中填写</span>}
        </label>
      })}
    </div>
  </div>
}

function apiKeyParameterSchemes(endpoint: Endpoint): EndpointAuthScheme[] {
  const declared = new Set(endpoint.params.map((parameter) => `${parameter.in}:${parameter.name}`))
  return (endpoint.authSchemes || []).filter((scheme) => scheme.type === 'apiKey' && scheme.paramName
    && ['header', 'query', 'cookie'].includes(scheme.in || '') && !declared.has(`${scheme.in}:${scheme.paramName}`))
}

function authSchemeLocation(scheme: EndpointAuthScheme) {
  if (scheme.type === 'apiKey' && scheme.paramName) {
    const location = scheme.in === 'header' ? 'Header' : scheme.in === 'query' ? 'Query' : scheme.in === 'cookie' ? 'Cookie' : scheme.in
    return location ? `${location} · ${scheme.paramName}` : scheme.paramName
  }
  if (scheme.type === 'http' && scheme.scheme) {
    return `${scheme.scheme.toUpperCase()}${scheme.bearerFormat ? ` · ${scheme.bearerFormat}` : ''}`
  }
  return scheme.type || ''
}

function AuthSchemeDescription({ text }: { text: string }) {
  return <small>{text.split(/(`[^`]+`)/g).map((part, index) => part.length > 2 && part.startsWith('`') && part.endsWith('`')
    ? <code key={index}>{part.slice(1, -1)}</code>
    : part)}</small>
}

function EndpointRequestFields({ endpoint, parameterValues, bodyValue, onParameterChange, onBodyChange, onPage }: {
  endpoint: Endpoint
  parameterValues: Record<string, string>
  bodyValue: string
  onParameterChange: (key: string, value: string) => void
  onBodyChange: (value: string) => void
  onPage: (page: PageKey) => void
}) {
  const grouped = ['path', 'query', 'header', 'cookie'].map((location) => ({
    location,
    label: parameterLocationLabel(location),
    items: endpoint.params.filter((item) => item.in === location),
  })).filter((group) => group.items.length)
  const apiKeySchemes = apiKeyParameterSchemes(endpoint)
  const authSchemes: EndpointAuthScheme[] = endpoint.authSchemes?.length
    ? endpoint.authSchemes
    : endpoint.security.map((name) => ({ name }))
  return <>
    {endpoint.security.length > 0 && <div className="detail-auth">
      <LockKeyhole size={15} />
      <div>
        <b>需要认证</b>
        <div className="auth-scheme-list">{authSchemes.map((scheme) => {
          const location = authSchemeLocation(scheme)
          return <div className="auth-scheme" key={scheme.name}>
            <span><b>{scheme.name}</b>{location && <code>{location}</code>}</span>
            {scheme.description && <AuthSchemeDescription text={scheme.description} />}
          </div>
        })}</div>
        {!apiKeySchemes.length && <span>单接口测试会读取当前环境凭据</span>}
      </div>
      <button className="button-quiet" onClick={() => onPage('environment')}>配置认证</button>
    </div>}
    {apiKeySchemes.length > 0 && <div className="parameter-groups">
      <div className="parameter-group">
        <div className="parameter-group-title">认证参数<span>{apiKeySchemes.length}</span></div>
        {apiKeySchemes.map((scheme) => {
          const key = `${scheme.in}:${scheme.paramName}`
          return <label className="parameter-field" key={scheme.name + ':' + key}>
            <span><b>{scheme.paramName}</b><em>必填</em><small>来自安全方案 {scheme.name}，支持 {'${变量名}'} 引用环境变量</small></span>
            <input aria-label={`${scheme.paramName} API Key`} value={parameterValues[key] || ''}
              onChange={(event) => onParameterChange(key, event.target.value)} placeholder="输入 API Key" autoComplete="off" />
          </label>
        })}
      </div>
    </div>}
    {grouped.length ? <div className="parameter-groups">{grouped.map((group) => <div className="parameter-group" key={group.location}><div className="parameter-group-title">{group.label}<span>{group.items.length}</span></div>{group.items.map((parameter) => <label className="parameter-field" key={parameterKey(parameter)}><span><b>{parameter.name}</b>{parameter.required && <em>必填</em>}<small>{parameter.description || schemaHint(parameter.schema)}</small><SchemaConstraintTags schema={parameter.schema} /></span><input value={parameterValues[parameterKey(parameter)] || ''} onChange={(event) => onParameterChange(parameterKey(parameter), event.target.value)} placeholder={parameterPlaceholder(parameter)} /></label>)}</div>)}</div> : apiKeySchemes.length ? null : <div className="detail-empty"><Braces size={15} /><span>此接口没有路径、查询、Header 或 Cookie 业务参数，可以直接发送请求。</span></div>}
    {endpoint.body && <div className="request-body-block"><div className="parameter-group-title">请求体<span>{endpoint.body.required ? '必填' : '可选'} · {endpoint.body.mediaType || 'application/json'}</span></div><RequestBodyFieldConstraints schema={endpoint.body.schema} mediaType={endpoint.body.mediaType} /><RequestBodyValueFields schema={endpoint.body.schema} bodyValue={bodyValue} onBodyChange={onBodyChange} /><textarea value={bodyValue} onChange={(event) => onBodyChange(event.target.value)} aria-label="请求体 JSON" spellCheck={false} /><small>{endpoint.body.description || '字段约束来自导入的 OpenAPI / Swagger Schema，下方可继续调整原始请求体。'}</small></div>}
  </>
}

function EndpointTrialDialog({ endpoint, activeEnvironment, onClose, onPage }: {
  endpoint: Endpoint
  activeEnvironment?: TestEnvironment
  onClose: () => void
  onPage: (page: PageKey) => void
}) {
  const [parameterValues, setParameterValues] = useState<Record<string, string>>(() => initialParameterValues(endpoint.params))
  const [bodyValue, setBodyValue] = useState(() => formatJson(schemaExample(endpoint.body?.schema)))
  const bodyFieldCount = requestBodyFields(endpoint.body?.schema).length
  const parameterCount = endpoint.params.length + apiKeyParameterSchemes(endpoint).length
  const resetRequest = () => {
    setParameterValues(initialParameterValues(endpoint.params))
    setBodyValue(formatJson(schemaExample(endpoint.body?.schema)))
  }
  return <Modal title="单接口测试" subtitle="填写本次请求参数，直接向当前激活环境发送请求并查看实时响应。"
    variant="endpoint-trial" onClose={onClose}>
    <div className="endpoint-trial-dialog">
      <div className="endpoint-trial-route">
        <div><MethodPill method={endpoint.method} /><code>{endpoint.path}</code><span>{endpoint.summary || endpoint.operationId || '未命名接口'}</span></div>
        <div className="endpoint-trial-environment"><i />{activeEnvironment?.name || '未激活环境'}<span>{activeEnvironment?.baseUrl || '请先配置 Base URL'}</span></div>
      </div>
      <div className="endpoint-trial-workspace">
        <section className="endpoint-trial-request">
          <div className="detail-section-title"><div><h3>填写请求参数与约束</h3><p>参数、请求体字段、必填项和校验规则均来自导入文档。</p></div><span>{parameterCount} 个参数{bodyFieldCount ? ` · ${bodyFieldCount} 个字段` : ''}</span></div>
          <EndpointRequestFields endpoint={endpoint} parameterValues={parameterValues} bodyValue={bodyValue}
            onParameterChange={(key, value) => setParameterValues((current) => ({ ...current, [key]: value }))}
            onBodyChange={setBodyValue} onPage={onPage} />
        </section>
        <EndpointTryIt endpoint={endpoint} environment={activeEnvironment} parameterValues={parameterValues}
          bodyValue={bodyValue} onReset={resetRequest} onPageChange={(page) => setParameterValues((current) => ({ ...current, 'query:page': String(page) }))} onConfigureEnvironment={() => onPage('environment')} />
      </div>
    </div>
  </Modal>
}

function ResponseCard({ status, response }: { status: string; response: EndpointResponse }) {
  const contentEntries = Object.entries(response.content || {})
  const headers = Object.entries(response.headers || {})
  return <article className={`response-card response-${status.startsWith('2') ? 'success' : status.startsWith('4') ? 'warning' : 'error'}`}>
    <div className="response-card-head"><span className="response-status">{status}</span><span>{response.description || '未提供说明'}</span></div>
    {contentEntries.map(([mediaType, media]) => {
      const examples = Object.entries(media.examples || {}).filter(([, item]) => item.value !== undefined)
      const samples = examples.length
        ? examples.map(([name, item]) => ({ label: `文档示例 · ${item.summary || name}`, value: item.value }))
        : media.example !== undefined
          ? [{ label: '文档示例', value: media.example }]
          : media.schema
            ? [{ label: '根据 Schema 生成的示例', value: schemaExample(media.schema) }]
            : []
      return <div className="response-content" key={mediaType}>
        <div className="response-content-type">{mediaType}</div>
        {samples.map((sample, index) => <div className="response-example" key={`${mediaType}-${index}`}>
          <small>{sample.label}</small>
          <pre>{formatJson(sample.value)}</pre>
        </div>)}
      </div>
    })}
    {headers.length > 0 && <div className="response-headers">响应头：{headers.map(([name]) => <code key={name}>{name}</code>)}</div>}
  </article>
}
