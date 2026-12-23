import { useCallback, useMemo, useState } from 'react'
import { Database, LoaderCircle, Plus, Search, Trash2, Upload, Zap } from 'lucide-react'
import { Icon } from './reference/Layout'
import { GenerationAiOptions, useGenerationAi } from './GenerationAiOptions'
import { GenerationEndpointList } from './GenerationEndpointList'
import type { SpecSummary } from './InterfacesPage'
import { MethodPill, Modal } from './WorkbenchUI'
import { api, jsonBody } from './lib/api'
import {
  editorTypes,
  editorValuePlaceholder,
  generationFieldValue,
  parameterLocationLabel,
  schemaExample,
  schemaType,
  type EditableBodyField,
  type EditableParameter,
} from './lib/schemaForm'
import type { Endpoint, Schema } from './types'

export type DatasetSummary = { id: string; name: string; source: string; rowCount: number; updatedAt: string }

function EditorTypeOptions({ type }: { type: string }) {
  return <>
    {!Object.hasOwn(editorTypes, type) && <option value={type}>{type}</option>}
    {Object.entries(editorTypes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
  </>
}

export function ImportModal({ onClose, onDone }: { onClose: () => void; onDone: (message: string) => Promise<void> }) {
  const [tab, setTab] = useState<'file' | 'url'>('file')
  const [url, setUrl] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const submit = async () => {
    setBusy(true); setError('')
    try {
      let result: { title: string; endpointCount: number }
      if (tab === 'url') {
        result = await api('/specs/import-url', jsonBody({ url }))
      } else {
        if (!file) throw new Error('请选择 OpenAPI / Swagger 文件')
        const form = new FormData()
        form.append('file', file)
        result = await api('/specs/import-file', { method: 'POST', body: form })
      }
      await onDone(`已导入「${result.title}」，解析出 ${result.endpointCount} 个接口`)
    } catch (reason) { setError(reason instanceof Error ? reason.message : '导入失败') }
    finally { setBusy(false) }
  }
  const [expanded, setExpanded] = useState(true)
  return <div className="dlg" onKeyDown={(event) => { if (event.key === 'Escape' && !busy) onClose() }}>
    <div className="dlg__mask" onClick={busy ? undefined : onClose} />
    <section className="dlg__panel" role="dialog" aria-modal="true" aria-labelledby="import-title">
      <div className="dlg__head"><h2 className="dlg__title" id="import-title">导入接口文档</h2><button className="dlg__close" aria-label="关闭" onClick={onClose} disabled={busy}><Icon name="x" /></button></div>
      <div className="dlg__body"><p className="dlg__lead">文档将在<strong>当前项目</strong>解析，登记为可调试的接口定义。</p>
        <div className="tabs" role="tablist">{(['file', 'url'] as const).map((key) => <button key={key} className={'tab' + (tab === key ? ' is-active' : '')} role="tab" aria-selected={tab === key} onClick={() => { setTab(key); setError('') }}>{key === 'file' ? '本地文件' : '在线地址'}</button>)}</div>
        {tab === 'file' ? <><label className="dropzone" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); setFile(e.dataTransfer.files[0] || null) }}>
          <span className="dropzone__icon"><Icon name="upload" /></span><span className="dropzone__acts"><span className="pick">选择文件<input type="file" accept=".json,.yaml,.yml,application/json,text/yaml" onChange={(e) => setFile(e.target.files?.[0] || null)} /></span></span>
          <span className="dropzone__hint">{file ? file.name + ' · ' + (file.size / 1024).toFixed(1) + ' KB' : 'JSON、YAML'}</span>
        </label><p className="dlg__tip">支持 OpenAPI 3.x 和 Swagger 2.0 单文件文档，最大 5 MB。</p></> : <>
          <div className="url-box"><input aria-label="文档地址" type="url" placeholder="粘贴在线文档地址（Swagger UI、OpenAPI 等）" value={url} onChange={(e) => setUrl(e.target.value)} /></div>
          <p className="dlg__tip">可粘贴 Swagger UI 页面地址，或直接输入 JSON / YAML 文档地址。</p></>}
        {error && <div role="alert" className="readout is-error">{error}</div>}
        <div className="fold"><button className="fold__btn" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}><Icon name="chevron-down" />导入说明</button>
          {expanded && <div className="fold__box">按请求方法和路径登记接口，同步请求参数、响应定义、示例和来源。在线导入时会读取页面引用的同站点接口定义。导入完成后可以查看详情、调试接口或生成测试用例。</div>}
        </div>
      </div>
      <div className="dlg__foot"><button className="btn btn--lg" onClick={onClose} disabled={busy}>取消</button><button className="btn btn--lg btn--cta" disabled={busy || (tab === 'url' ? !url.trim() : !file)} onClick={submit}>{busy ? '正在解析…' : '解析并导入'}<Icon name="chevron-right" /></button></div>
    </section>
  </div>
}

export function GenerateModal({ endpoints, specs, datasets, onClose, onDone, onConfigureAi }: {
  endpoints: Endpoint[]
  specs: SpecSummary[]
  datasets: DatasetSummary[]
  onClose: () => void
  onDone: (message: string) => Promise<void>
  onConfigureAi: () => void
}) {
  const [selected, setSelected] = useState<string[]>([])
  const [search, setSearch] = useState('')
  const [methodFilter, setMethodFilter] = useState('')
  const [moduleFilter, setModuleFilter] = useState('')
  const [sourceFilter, setSourceFilter] = useState('')
  const [selectedDatasets, setSelectedDatasets] = useState<string[]>([])
  const [categories, setCategories] = useState(['正向场景', '参数校验', '权限校验', '异常处理'])
  const generationAi = useGenerationAi()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const endpointIndex = useMemo(() => {
    const sources = new Map(specs.map((spec) => [spec.id, spec.title]))
    const modules = new Set<string>()
    const entries = endpoints.map((item) => {
      item.tags.forEach((tag) => modules.add(tag))
      const text = `${item.path} ${item.summary} ${item.operationId || ''} ${item.tags.join(' ')} ${item.method} ${sources.get(item.specId) || ''}`.toLowerCase()
      return { item, text }
    })
    return { entries, modules: Array.from(modules) }
  }, [endpoints, specs])
  const filteredEndpoints = useMemo(() => {
    const query = search.trim().toLowerCase()
    const sourceId = Number(sourceFilter)
    return endpointIndex.entries.filter(({ item, text }) => (!query || text.includes(query))
      && (!methodFilter || item.method === methodFilter)
      && (!moduleFilter || item.tags.includes(moduleFilter))
      && (!sourceFilter || item.specId === sourceId)).map(({ item }) => item)
  }, [endpointIndex, search, methodFilter, moduleFilter, sourceFilter])
  const selectedIds = useMemo(() => new Set(selected), [selected])
  const toggleEndpoint = useCallback((id: string, checked: boolean) => {
    setSelected((current) => checked ? [...current, id] : current.filter((selectedId) => selectedId !== id))
  }, [])
  const toggle = (value: string) => setCategories((current) => current.includes(value) ? current.filter((item) => item !== value) : [...current, value])
  const selectFiltered = () => setSelected((current) => Array.from(new Set([...current, ...filteredEndpoints.map((item) => item.id)])))
  const autoSelect = generationAi.enabled && selected.length === 0
  const canGenerate = categories.length > 0 && (selected.length > 0 || (autoSelect && generationAi.hasContext && endpoints.length > 0))
  const submit = async () => {
    if (busy || generationAi.blocked || !canGenerate) return
    setBusy(true); setError('')
    try {
      const result = await api<{ count: number; mode: string; endpointCount?: number }>('/cases/generate', jsonBody({ endpointIds: selected, categories, datasetIds: selectedDatasets, ...generationAi.requestFields }))
      await onDone(result.endpointCount !== undefined ? `已为 ${result.endpointCount} 个接口生成 ${result.count} 条用例（AI）`
        : `生成 ${result.count} 条用例${result.mode === 'rules' ? '（Schema 规则）' : '（AI）'}`)
    } catch (reason) { setError(reason instanceof Error ? reason.message : '生成失败') }
    finally { setBusy(false) }
  }
  return <Modal title="生成测试用例" subtitle="根据接口定义和参数 Schema 构造可执行场景" onClose={onClose} variant="generation batch-generation">
    <div className="generation-mode"><span className="generation-orb"><Zap size={17} /></span><div><b>测试场景规划</b><small>默认在本地按接口 Schema 生成；也可接入 OpenAI 兼容模型</small></div><span className="mode-badge">本地优先</span></div>
    <GenerationAiOptions ai={generationAi} busy={busy} onConfigure={onConfigureAi} allowAutoSelect />
    <div className="form-field"><span>生成场景</span><div className="scenario-options">{['正向场景', '参数校验', '权限校验', '异常处理'].map((item) => <label className="checkbox-chip" key={item}><input type="checkbox" checked={categories.includes(item)} onChange={() => toggle(item)} /><span>{item}</span></label>)}</div></div>
    {datasets.length > 0 && <div className="form-field"><span>可选测试数据 <em>用于扩展正向场景</em></span><div className="dataset-choices">{datasets.map((dataset) => <label className="checkbox-chip" key={dataset.id}><input type="checkbox" checked={selectedDatasets.includes(dataset.id)} onChange={() => setSelectedDatasets((current) => current.includes(dataset.id) ? current.filter((id) => id !== dataset.id) : [...current, dataset.id])} /><span>{dataset.name} · {dataset.rowCount} 行</span></label>)}</div></div>}
    <div className="form-field endpoint-picker">
      <div className="endpoint-picker-heading"><span>选择接口 <em>{autoSelect && endpoints.length > 0 ? 'AI 自动匹配 · ' : ''}{selected.length} / {endpoints.length} 已选 · {filteredEndpoints.length} 个匹配</em></span><div><button type="button" onClick={selectFiltered} disabled={filteredEndpoints.length === 0}>全选匹配</button><button type="button" onClick={() => setSelected([])} disabled={selected.length === 0}>清空</button></div></div>
      <div className="endpoint-picker-filters">
        <label className="filter-search"><Search size={14} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="搜索路径、名称、operationId 或标签" /></label>
        <select value={methodFilter} onChange={(event) => setMethodFilter(event.target.value)} aria-label="按请求方法筛选"><option value="">全部方法</option>{['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((method) => <option key={method}>{method}</option>)}</select>
        <select value={moduleFilter} onChange={(event) => setModuleFilter(event.target.value)} aria-label="按模块筛选"><option value="">全部模块</option>{endpointIndex.modules.map((tag) => <option key={tag} value={tag}>{tag}</option>)}</select>
        <select value={sourceFilter} onChange={(event) => setSourceFilter(event.target.value)} aria-label="按文档来源筛选"><option value="">全部来源</option>{specs.map((spec) => <option key={spec.id} value={spec.id}>{spec.title}</option>)}</select>
      </div>
      <GenerationEndpointList endpoints={filteredEndpoints} selectedIds={selectedIds} onToggle={toggleEndpoint} />
    </div>
    {error && <div role="alert" className="form-error">{error}</div>}
    <div className="modal-actions"><button className="button-quiet" onClick={onClose}>取消</button><button className="button-primary" disabled={busy || generationAi.blocked || !canGenerate} onClick={() => void submit()}>{busy ? <LoaderCircle size={14} className="spin" /> : <Zap size={14} />}{busy ? '正在生成…' : '开始生成'}</button></div>
  </Modal>
}

export function SingleGenerateModal({ endpoint, datasets, onClose, onDone, onConfigureAi }: {
  endpoint: Endpoint
  datasets: DatasetSummary[]
  onClose: () => void
  onDone: (message: string) => Promise<void>
  onConfigureAi: () => void
}) {
  const [path, setPath] = useState(endpoint.path)
  const [params, setParams] = useState<EditableParameter[]>(() => endpoint.params.map((item, index) => ({
    id: `param-${index}`, name: item.name, location: item.in, required: !!item.required,
    type: schemaType(item.schema), value: '', suggestedValue: item.example !== undefined ? item.example : schemaExample(item.schema),
    description: item.description || '', schema: item.schema || {},
  })))
  const initialBodySchema = endpoint.body?.schema || { type: 'object', properties: {} }
  const initialBodyExample = schemaExample(initialBodySchema)
  const initialBodyObject = initialBodyExample && typeof initialBodyExample === 'object' && !Array.isArray(initialBodyExample) ? initialBodyExample as Record<string, unknown> : {}
  const initialProperties = initialBodySchema.properties || {}
  const [bodyEnabled, setBodyEnabled] = useState(!!endpoint.body)
  const [bodyRequired, setBodyRequired] = useState(!!endpoint.body?.required)
  const [bodyFields, setBodyFields] = useState<EditableBodyField[]>(() => {
    const properties = { ...initialProperties }
    if (!Object.keys(properties).length) {
      for (const [name, value] of Object.entries(initialBodyObject)) {
        const type = Array.isArray(value) ? 'array' : value === null ? 'string' : typeof value
        properties[name] = { type }
      }
    }
    return Object.entries(properties).map(([name, schema], index) => ({
      id: `body-${index}`, name, required: !!initialBodySchema.required?.includes(name), type: schemaType(schema),
      value: '', suggestedValue: initialBodyObject[name] !== undefined ? initialBodyObject[name] : schemaExample(schema),
      description: schema.description || '', schema,
    }))
  })
  const [rawBody, setRawBody] = useState('')
  const [categories, setCategories] = useState(['正向场景', '参数校验', '权限校验', '异常处理'])
  const [selectedDatasets, setSelectedDatasets] = useState<string[]>([])
  const generationAi = useGenerationAi()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const toggleCategory = (value: string) => setCategories((current) => current.includes(value) ? current.filter((item) => item !== value) : [...current, value])

  const updateParam = (id: string, change: Partial<EditableParameter>) => {
    setParams((current) => current.map((item) => item.id === id ? { ...item, ...change } : item))
    const current = params.find((item) => item.id === id)
    if (current && change.name !== undefined && current.location === 'path') {
      setPath((value) => value.replace(`{${current.name}}`, `{${change.name}}`))
    }
    if (current && change.location === 'path' && current.location !== 'path' && current.name) {
      setPath((value) => value.includes(`{${current.name}}`) ? value : `${value.replace(/\/$/, '')}/{${current.name}}`)
    }
  }
  const removeParam = (id: string) => {
    const item = params.find((row) => row.id === id)
    setParams((current) => current.filter((row) => row.id !== id))
    if (item?.location === 'path') setPath((value) => value.replace(`{${item.name}}`, ''))
  }
  const addParam = () => setParams((current) => [...current, { id: `param-${Date.now()}-${Math.random()}`, name: '', location: 'query', required: false, type: 'string', value: '', description: '', schema: { type: 'string' } }])
  const addBodyField = () => setBodyFields((current) => [...current, { id: `body-${Date.now()}-${Math.random()}`, name: '', required: false, type: 'string', value: '', description: '', schema: { type: 'string' } }])
  const removeBodyField = (id: string) => {
    if (bodyFields.length === 1) setRawBody('{}')
    setBodyFields((current) => current.filter((item) => item.id !== id))
  }

  const submit = async () => {
    if (busy || generationAi.blocked) return
    setBusy(true); setError('')
    try {
      const names = params.map((item) => `${item.location}:${item.name.trim()}`)
      if (params.some((item) => !item.name.trim())) throw new Error('参数名称不能为空')
      if (new Set(names).size !== names.length) throw new Error('同一位置的参数名称不能重复')
      const endpointParams = params.map((item) => ({
        name: item.name.trim(), in: item.location, required: item.required, description: item.description,
        schema: { ...item.schema, type: item.type, example: generationFieldValue(item) },
      }))
      let bodyOverride: { required: boolean; schema: Schema } | null = null
      if (bodyEnabled) {
        if (bodyFields.length) {
          if (bodyFields.some((item) => !item.name.trim())) throw new Error('请求体字段名称不能为空')
          if (new Set(bodyFields.map((item) => item.name.trim())).size !== bodyFields.length) throw new Error('请求体字段名称不能重复')
          const example = Object.fromEntries(bodyFields.map((item) => [item.name.trim(), generationFieldValue(item)]))
          const properties = Object.fromEntries(bodyFields.map((item) => [item.name.trim(), { ...item.schema, type: item.type, example: example[item.name.trim()] }]))
          bodyOverride = { required: bodyRequired, schema: { ...initialBodySchema, type: 'object', properties, required: bodyFields.filter((item) => item.required).map((item) => item.name.trim()), example } }
        } else {
          let parsedBody = initialBodyExample
          if (rawBody.trim()) {
            try { parsedBody = JSON.parse(rawBody) } catch { throw new Error('请求体必须是有效 JSON') }
          }
          bodyOverride = { required: bodyRequired, schema: { ...initialBodySchema, example: parsedBody } }
        }
      }
      const result = await api<{ count: number; mode: string }>('/cases/generate', jsonBody({
        endpointIds: [endpoint.id], categories, datasetIds: selectedDatasets,
        endpointOverrides: { [endpoint.id]: { path, params: endpointParams, body: bodyOverride } },
        replaceExisting: false,
        ...generationAi.requestFields,
      }))
      await onDone(`已为「${endpoint.summary || endpoint.path}」追加 ${result.count} 条用例${result.mode === 'rules' ? '（Schema 规则）' : '（AI）'}`)
    } catch (reason) { setError(reason instanceof Error ? reason.message : '生成失败') }
    finally { setBusy(false) }
  }

  return <Modal title="单接口生成测试用例" subtitle={`${endpoint.method} ${endpoint.path} · 生成结果将追加到用例库`} onClose={onClose} variant="generation single-generation">
    <div className="single-endpoint-summary"><MethodPill method={endpoint.method} /><code>{endpoint.path}</code><span>{endpoint.summary || endpoint.operationId || '未命名接口'}</span></div>
    <label className="form-field"><span>请求路径</span><input value={path} onChange={(event) => setPath(event.target.value)} /></label>
    <p className="single-editor-hint">直接输入测试值。接口文档中的参数留空时，生成用例会使用示例值或自动取值。</p>
    <div className="form-field single-editor-field"><div className="single-editor-heading"><span>路径、查询与请求头参数</span><button type="button" className="button-quiet" onClick={addParam}><Plus size={13} />添加参数</button></div>
      {params.length ? <div className="parameter-editor-list">{params.map((item) => <div className="parameter-editor-row" key={item.id}>
        <input aria-label="参数名称" value={item.name} placeholder="参数名称" onChange={(event) => updateParam(item.id, { name: event.target.value })} />
        <select aria-label="参数位置" value={item.location} onChange={(event) => updateParam(item.id, { location: event.target.value })}>{['path', 'query', 'header', 'cookie'].map((location) => <option key={location} value={location}>{parameterLocationLabel(location)}</option>)}</select>
        <select aria-label="参数类型" value={item.type} onChange={(event) => updateParam(item.id, { type: event.target.value })}><EditorTypeOptions type={item.type} /></select>
        <input aria-label={item.name ? `参数值 ${item.name}` : '参数值'} value={item.value} placeholder={editorValuePlaceholder(item.type)} onChange={(event) => updateParam(item.id, { value: event.target.value })} />
        <label className="required-toggle"><input type="checkbox" checked={item.required} onChange={(event) => updateParam(item.id, { required: event.target.checked })} />必填</label>
        <button type="button" className="icon-button small danger-icon" aria-label="删除参数" title="删除参数" onClick={() => removeParam(item.id)}><Trash2 size={14} /></button>
        {item.description && <small className="parameter-editor-description">{item.description}</small>}
      </div>)}</div> : <div className="detail-empty">该接口未定义路径、查询、Header 或 Cookie 参数。</div>}
    </div>
    <div className="form-field single-editor-field">
      <div className="single-editor-heading"><label className="checkbox-line"><input type="checkbox" checked={bodyEnabled} onChange={(event) => setBodyEnabled(event.target.checked)} /><span>包含请求体</span></label>{bodyEnabled && <label className="required-toggle"><input type="checkbox" checked={bodyRequired} onChange={(event) => setBodyRequired(event.target.checked)} />请求体必填</label>}</div>
      {bodyEnabled && (bodyFields.length > 0 ? <><div className="single-editor-heading"><span>请求体字段</span><button type="button" className="button-quiet" onClick={addBodyField}><Plus size={13} />添加字段</button></div><div className="parameter-editor-list body-field-list">{bodyFields.map((item) => <div className="parameter-editor-row body-field-row" key={item.id}>
        <input aria-label="字段名称" value={item.name} placeholder="字段名称" onChange={(event) => setBodyFields((current) => current.map((row) => row.id === item.id ? { ...row, name: event.target.value } : row))} />
        <select aria-label="字段类型" value={item.type} onChange={(event) => setBodyFields((current) => current.map((row) => row.id === item.id ? { ...row, type: event.target.value } : row))}><EditorTypeOptions type={item.type} /></select>
        <input aria-label={item.name ? `字段值 ${item.name}` : '字段值'} value={item.value} placeholder={editorValuePlaceholder(item.type)} onChange={(event) => setBodyFields((current) => current.map((row) => row.id === item.id ? { ...row, value: event.target.value } : row))} />
        <label className="required-toggle"><input type="checkbox" checked={item.required} onChange={(event) => setBodyFields((current) => current.map((row) => row.id === item.id ? { ...row, required: event.target.checked } : row))} />必填</label>
        <button type="button" className="icon-button small danger-icon" aria-label="删除字段" title="删除字段" onClick={() => removeBodyField(item.id)}><Trash2 size={14} /></button>
      </div>)}</div></> : <><div className="single-editor-heading"><span>请求体 JSON</span><button type="button" className="button-quiet" onClick={addBodyField}><Plus size={13} />添加字段</button></div><textarea className="single-raw-body" value={rawBody} onChange={(event) => setRawBody(event.target.value)} aria-label="请求体 JSON" placeholder="输入 JSON" spellCheck={false} /></>)}
    </div>
    <GenerationAiOptions ai={generationAi} busy={busy} onConfigure={onConfigureAi} />
    <div className="form-field"><span>生成场景</span><div className="scenario-options">{['正向场景', '参数校验', '权限校验', '异常处理'].map((item) => <label className="checkbox-chip" key={item}><input type="checkbox" checked={categories.includes(item)} onChange={() => toggleCategory(item)} /><span>{item}</span></label>)}</div></div>
    {datasets.length > 0 && <div className="form-field"><span>可选测试数据</span><div className="dataset-choices">{datasets.map((dataset) => <label className="checkbox-chip" key={dataset.id}><input type="checkbox" checked={selectedDatasets.includes(dataset.id)} onChange={() => setSelectedDatasets((current) => current.includes(dataset.id) ? current.filter((id) => id !== dataset.id) : [...current, dataset.id])} /><span>{dataset.name} · {dataset.rowCount} 行</span></label>)}</div></div>}
    {error && <div className="form-error">{error}</div>}
    <div className="modal-actions"><button className="button-quiet" onClick={onClose}>取消</button><button className="button-primary" disabled={busy || generationAi.blocked || categories.length === 0} onClick={() => void submit()}>{busy ? <LoaderCircle size={14} className="spin" /> : <Zap size={14} />}生成并添加用例</button></div>
  </Modal>
}

export function DatasetModal({ onClose, onDone }: { onClose: () => void; onDone: (message: string) => Promise<void> }) {
  const [name, setName] = useState('')
  const [json, setJson] = useState('[\n  {\n    "case": "正常数据",\n    "value": "example"\n  }\n]')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const submit = async () => {
    setBusy(true); setError('')
    try {
      const rows = JSON.parse(json)
      const result = await api<{ rowCount: number }>('/datasets', jsonBody({ name, rows }))
      await onDone(`已导入 ${result.rowCount} 行测试数据`)
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'JSON 格式不正确') }
    finally { setBusy(false) }
  }
  return <Modal title="导入测试数据" subtitle="数据集以 JSON 格式保存在当前项目工作区" onClose={onClose}>
    <label className="form-field"><span>数据集名称</span><input value={name} onChange={(event) => setName(event.target.value)} placeholder="例如：订单边界数据" /></label>
    <label className="local-file-choice"><input type="file" accept=".json,application/json" onChange={async (event) => { const file = event.target.files?.[0]; if (!file) return; try { const parsed = JSON.parse(await file.text()); setJson(JSON.stringify(parsed, null, 2)); setName((current) => current || file.name.replace(/\.json$/i, '')) } catch { setError('所选文件不是有效 JSON') } }} /><Upload size={13} />从本地选择 JSON</label>
    <label className="form-field json-editor-label"><span>JSON 数据 <em>数组或对象</em></span><textarea className="json-editor" spellCheck={false} value={json} onChange={(event) => setJson(event.target.value)} /></label>
    {error && <div className="form-error">{error}</div>}
    <div className="modal-actions"><button className="button-quiet" onClick={onClose}>取消</button><button className="button-primary" disabled={busy || !name.trim()} onClick={() => void submit()}>{busy ? <LoaderCircle size={14} className="spin" /> : <Database size={14} />}保存数据集</button></div>
  </Modal>
}
