import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Database, LoaderCircle, Plus, Search, Trash2, Upload, Zap } from 'lucide-react'
import { Icon } from './reference/Layout'
import { GenerationAiOptions, useGenerationAi } from './GenerationAiOptions'
import { GenerationEndpointList } from './GenerationEndpointList'
import type { SpecSummary } from './InterfacesPage'
import { MethodPill, Modal } from './WorkbenchUI'
import { api, jsonBody, streamGenerateCases, type GenerateStreamEvent } from './lib/api'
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

type SpecAuthVarInfo = {
  name: string
  secret: boolean
  purpose: string
  status: 'configured' | 'placeholder' | 'missing'
  matchedBy?: string | null
  scheme: string
  in?: string
  paramName?: string
  authField?: boolean
}

type SpecAuthRequirements = {
  recommendedAuthType: string
  activeEnvironmentId?: string | null
  activeEnvironmentName?: string | null
  activeAuthType: string
  authTypeMismatch: boolean
  loginEndpoints: string[]
  adminEndpointCount: number
  schemes: Array<{
    name: string
    kind: string
    in?: string
    paramName?: string
    endpointCount: number
    description?: string
    variables: SpecAuthVarInfo[]
  }>
  missingVariables: SpecAuthVarInfo[]
  placeholderVariables: SpecAuthVarInfo[]
  notes: string[]
}

type SpecImportPreview = {
  projectId: string
  projectName: string
  title: string
  version: string
  description: string
  sourceLabel: string
  sourceType: string
  sourceUrl?: string | null
  sourceFormat: string
  endpointCount: number
  identicalSpecExists: boolean
  sameTitleSpecExists: boolean
  newCount: number
  identicalCount: number
  updatedCount: number
  sampleOverlapCount: number
  authRequirements?: SpecAuthRequirements
  endpoints: Array<{
    method: string
    path: string
    summary: string
    status: 'new' | 'identical' | 'updated'
    deprecated?: boolean
    hasDescription?: boolean
    existingSpecTitle?: string | null
  }>
}

type SpecImportResult = {
  title: string
  endpointCount: number
  projectName?: string
  deduplicated?: boolean
  mergedEndpointCount?: number
  envSync?: {
    environmentId: string
    environmentName: string
    addedVariables: string[]
    updatedAuthType?: string | null
  }
}

const PREVIEW_STATUS_LABEL: Record<'new' | 'identical' | 'updated', string> = {
  new: '新增',
  identical: '重复去重',
  updated: '更新覆盖',
}

const AUTH_VAR_STATUS_LABEL: Record<SpecAuthVarInfo['status'], string> = {
  configured: '已就绪',
  placeholder: '已占位待填值',
  missing: '缺失（将自动补齐）',
}

type ProjectDocItem = {
  id: string
  title: string
  docType: 'prd' | 'business_rule' | 'architecture' | 'api_note' | 'other'
  sourceName: string
  summary: string
  charCount: number
  updatedAt: string
}

const DOC_TYPE_LABELS: Record<ProjectDocItem['docType'], string> = {
  prd: 'PRD 需求文档',
  business_rule: '业务规则',
  architecture: '架构说明',
  api_note: '接口补充说明',
  other: '其他文档',
}

export function ImportModal({ projectName = '默认项目', onClose, onDone }: {
  projectName?: string
  onClose: () => void
  onDone: (message: string) => Promise<void>
}) {
  const [tab, setTab] = useState<'file' | 'url' | 'prd'>('file')
  const [url, setUrl] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<SpecImportPreview | null>(null)
  const [syncEnvAuth, setSyncEnvAuth] = useState(true)
  const [docTitle, setDocTitle] = useState('')
  const [docType, setDocType] = useState<ProjectDocItem['docType']>('prd')
  const [docFile, setDocFile] = useState<File | null>(null)
  const [docText, setDocText] = useState('')
  const [projectDocs, setProjectDocs] = useState<ProjectDocItem[]>([])
  const [docMessage, setDocMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const loadProjectDocs = useCallback(async () => {
    try {
      const res = await api<{ items: ProjectDocItem[] }>('/project-docs')
      setProjectDocs(res.items || [])
    } catch {
      // Ignore transient errors inside modal
    }
  }, [])

  useEffect(() => {
    if (tab === 'prd') void loadProjectDocs()
  }, [tab, loadProjectDocs])

  const submitProjectDoc = async () => {
    setBusy(true); setError(''); setDocMessage('')
    try {
      let saved: ProjectDocItem & { deduplicated?: boolean }
      if (docFile) {
        const form = new FormData()
        form.append('file', docFile)
        form.append('title', docTitle.trim())
        form.append('docType', docType)
        saved = await api<ProjectDocItem & { deduplicated?: boolean }>('/project-docs/upload', { method: 'POST', body: form })
      } else {
        if (!docTitle.trim() || !docText.trim()) throw new Error('请填写文档标题与内容，或上传 Markdown/TXT 文件')
        saved = await api<ProjectDocItem & { deduplicated?: boolean }>('/project-docs', jsonBody({
          title: docTitle.trim(),
          docType,
          content: docText.trim(),
        }))
      }
      setDocTitle('')
      setDocFile(null)
      setDocText('')
      setDocMessage(saved.deduplicated ? `已去重更新项目文档「${saved.title}」` : `已导入项目文档「${saved.title}」，测试 Agent 与后续分析可自动引用。`)
      await loadProjectDocs()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '导入项目文档失败')
    } finally {
      setBusy(false)
    }
  }

  const removeProjectDoc = async (id: string) => {
    setBusy(true); setError('')
    try {
      await api(`/project-docs/${encodeURIComponent(id)}`, { method: 'DELETE' })
      await loadProjectDocs()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '删除文档失败')
    } finally {
      setBusy(false)
    }
  }

  const runPreview = async () => {
    setBusy(true); setError('')
    try {
      let data: SpecImportPreview
      if (tab === 'url') {
        data = await api<SpecImportPreview>('/specs/preview-url', jsonBody({ url }))
      } else {
        if (!file) throw new Error('请选择 OpenAPI / Swagger 文件')
        const form = new FormData()
        form.append('file', file)
        data = await api<SpecImportPreview>('/specs/preview-file', { method: 'POST', body: form })
      }
      setPreview(data)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '解析失败')
    } finally {
      setBusy(false)
    }
  }

  const confirmImport = async () => {
    setBusy(true); setError('')
    try {
      let result: SpecImportResult
      if (tab === 'url') {
        result = await api<SpecImportResult>('/specs/import-url', jsonBody({ url, syncEnvAuth }))
      } else {
        if (!file) throw new Error('请选择 OpenAPI / Swagger 文件')
        const form = new FormData()
        form.append('file', file)
        form.append('syncEnvAuth', syncEnvAuth ? 'true' : 'false')
        result = await api<SpecImportResult>('/specs/import-file', { method: 'POST', body: form })
      }
      const targetName = result.projectName || preview?.projectName || projectName
      const dedupText = result.deduplicated
        ? '（检测到完全相同文档，已自动去重并刷新记录）'
        : result.mergedEndpointCount
          ? `（已自动去重合并 ${result.mergedEndpointCount} 个重复接口）`
          : ''
      const syncParts: string[] = []
      if (result.envSync?.addedVariables?.length) {
        syncParts.push(`补齐前置变量 ${result.envSync.addedVariables.join('、')}`)
      }
      if (result.envSync?.updatedAuthType) {
        syncParts.push(`认证方式设为 ${result.envSync.updatedAuthType}`)
      }
      const syncText = syncParts.length
        ? `；已同步到「${result.envSync?.environmentName || '当前环境'}」：${syncParts.join('，')}`
        : ''
      await onDone(`已导入「${result.title}」到项目「${targetName}」，解析出 ${result.endpointCount} 个接口${dedupText}${syncText}`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '导入失败')
    } finally {
      setBusy(false)
    }
  }

  const [expanded, setExpanded] = useState(true)
  const targetProjectName = preview?.projectName || projectName
  return <div className="dlg" onKeyDown={(event) => { if (event.key === 'Escape' && !busy) onClose() }}>
    <div className="dlg__mask" onClick={busy ? undefined : onClose} />
    <section className="dlg__panel" role="dialog" aria-modal="true" aria-labelledby="import-title">
      <div className="dlg__head">
        <h2 className="dlg__title" id="import-title">{preview ? '二次确认导入接口文档' : tab === 'prd' ? '导入 PRD / 项目文档' : '导入接口文档'}</h2>
        <button className="dlg__close" aria-label="关闭" onClick={onClose} disabled={busy}><Icon name="x" /></button>
      </div>
      <div className="dlg__body">
        {!preview ? <>
          <p className="dlg__lead">当前目标项目：<strong>{projectName}</strong>。{tab === 'prd' ? '导入 PRD、业务规则或架构说明，帮助测试 Agent 更准确地理解项目上下文。' : '解析后将展示项目与去重核对清单，二次确认后再写入。'}</p>
          <div className="tabs" role="tablist">
            {([['file', '本地接口文档'], ['url', '在线接口地址'], ['prd', 'PRD / 项目文档']] as const).map(([key, label]) => (
              <button key={key} className={'tab' + (tab === key ? ' is-active' : '')} role="tab" aria-selected={tab === key} onClick={() => { setTab(key); setError(''); setDocMessage('') }}>
                {label}
              </button>
            ))}
          </div>
          {tab === 'file' ? <><label className="dropzone" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); setFile(e.dataTransfer.files[0] || null) }}>
            <span className="dropzone__icon"><Icon name="upload" /></span><span className="dropzone__acts"><span className="pick">选择文件<input type="file" accept=".json,.yaml,.yml,application/json,text/yaml" onChange={(e) => setFile(e.target.files?.[0] || null)} /></span></span>
            <span className="dropzone__hint">{file ? file.name + ' · ' + (file.size / 1024).toFixed(1) + ' KB' : 'JSON、YAML'}</span>
          </label><p className="dlg__tip">支持 OpenAPI 3.x 和 Swagger 2.0 单文件文档，最大 5 MB。</p></> : tab === 'url' ? <>
            <div className="url-box"><input aria-label="文档地址" type="url" placeholder="粘贴在线文档地址（Swagger UI、OpenAPI 等）" value={url} onChange={(e) => setUrl(e.target.value)} /></div>
            <p className="dlg__tip">可粘贴 Swagger UI 页面地址，或直接输入 JSON / YAML 文档地址。</p></> : <div className="stack-3">
            <div className="form-grid two">
              <label className="form-field">文档类型
                <select value={docType} onChange={(e) => setDocType(e.target.value as ProjectDocItem['docType'])}>
                  {Object.entries(DOC_TYPE_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </select>
              </label>
              <label className="form-field">文档标题（上传文件时可选）
                <input value={docTitle} onChange={(e) => setDocTitle(e.target.value)} placeholder="例如：订单状态机与风控 PRD" />
              </label>
            </div>
            <label className="dropzone" style={{ minHeight: 74, padding: '10px 12px' }} onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); setDocFile(e.dataTransfer.files[0] || null) }}>
              <span className="dropzone__acts"><span className="pick">上传文本文件<input type="file" accept=".md,.markdown,.txt,.yaml,.yml,.json,.csv" onChange={(e) => setDocFile(e.target.files?.[0] || null)} /></span></span>
              <span className="dropzone__hint">{docFile ? `${docFile.name} · ${(docFile.size / 1024).toFixed(1)} KB` : '支持 Markdown / TXT / YAML / JSON / CSV（≤512 KB，自动拦截明文密钥）'}</span>
            </label>
            {!docFile && (
              <label className="form-field">或直接粘贴文档内容
                <textarea
                  rows={5}
                  value={docText}
                  onChange={(e) => setDocText(e.target.value)}
                  placeholder="粘贴 PRD 需求说明、状态流转规则、字段业务约束、角色权限矩阵等（请勿包含真实密码或 Token）…"
                />
              </label>
            )}
            {docMessage && <div className="small" style={{ color: '#1f6b53', fontWeight: 600 }}>{docMessage}</div>}
            {projectDocs.length > 0 && (
              <div className="import-confirm-list">
                <div className="import-confirm-list-head">当前项目已导入文档（{projectDocs.length}）</div>
                <ul>
                  {projectDocs.map((d) => (
                    <li key={d.id} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                      <em className="import-ep-badge is-new">{DOC_TYPE_LABELS[d.docType] || d.docType}</em>
                      <strong style={{ fontSize: 12.5 }}>{d.title}</strong>
                      <span className="import-ep-summary" style={{ flex: 1 }}>{d.summary}</span>
                      <button type="button" className="btn--link small" disabled={busy} onClick={() => void removeProjectDoc(d.id)}>删除</button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>}
          {error && <div role="alert" className="readout is-error">{error}</div>}
          {tab !== 'prd' && (
            <div className="fold"><button className="fold__btn" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}><Icon name="chevron-down" />导入说明</button>
              {expanded && <div className="fold__box">完整记录接口描述、参数约束、请求体示例、响应错误码表与原始文档定义；同项目重复文档与同名文档同路径接口会自动去重并迁移已有用例引用。</div>}
            </div>
          )}
        </> : <div className="import-confirm">
          <div className="import-confirm-project" role="status">
            <strong>请确认目标项目：您正在导入到「{targetProjectName}」</strong>
            <span>确认无误后再提交，避免将接口文档误导入到其他项目。</span>
          </div>
          <div className="import-confirm-meta">
            <div><small>文档名称</small><b>{preview.title}{preview.version ? ` v${preview.version}` : ''}</b></div>
            <div><small>导入来源</small><b>{preview.sourceLabel}</b></div>
            <div><small>接口总数</small><b>{preview.endpointCount} 个</b></div>
            <div><small>文档格式</small><b>{preview.sourceFormat.toUpperCase()}</b></div>
          </div>
          <div className="import-confirm-stats">
            <span className="import-stat is-new">新增接口：{preview.newCount} 个</span>
            <span className="import-stat is-dup">重复自动去重：{preview.identicalCount} 个</span>
            <span className="import-stat is-upd">同路径更新覆盖：{preview.updatedCount} 个</span>
          </div>
          {preview.identicalSpecExists && <div className="import-confirm-warn" role="alert">
            当前项目「{targetProjectName}」中已存在内容完全相同的接口文档。继续导入不会重复创建文档或接口，仅刷新同步时间与完整字段信息。
          </div>}
          {!preview.identicalSpecExists && preview.sameTitleSpecExists && <div className="import-confirm-warn">
            当前项目「{targetProjectName}」已存在同名文档「{preview.title}」。继续导入将按方法与路径自动去重覆盖旧版本接口定义，并保留变更对比记录与已有用例关联。
          </div>}
          {preview.sampleOverlapCount > 0 && <div className="import-confirm-note">
            其中 {preview.sampleOverlapCount} 个路径与内置演示文档重名，导入后生成用例将优先采用真实导入文档。
          </div>}
          {preview.authRequirements && preview.authRequirements.schemes.length > 0 && (
            <div className="import-auth-card">
              <div className="import-auth-head">
                <strong>鉴权与前置变量识别</strong>
                <span>
                  目标环境：{preview.authRequirements.activeEnvironmentName || '未激活环境'}
                  {preview.authRequirements.recommendedAuthType !== 'none' && ` · 推荐认证 ${preview.authRequirements.recommendedAuthType}`}
                </span>
              </div>
              <div className="import-auth-schemes">
                {preview.authRequirements.schemes.map((scheme) => (
                  <div key={scheme.name} className="import-auth-scheme">
                    <div className="import-auth-scheme-head">
                      <b>{scheme.name}</b>
                      <code className="mono">
                        {scheme.kind === 'apiKey' ? `${scheme.in} · ${scheme.paramName}` : scheme.kind.toUpperCase()}
                      </code>
                      <span>覆盖 {scheme.endpointCount} 个接口</span>
                    </div>
                    <div className="import-auth-vars">
                      {scheme.variables.map((v) => (
                        <div key={`${scheme.name}:${v.name}`} className="import-auth-var">
                          <code className="mono">{v.name}</code>
                          <span className="import-auth-var-purpose">{v.purpose}</span>
                          <em className={`import-auth-var-badge is-${v.status}`}>
                            {v.status === 'configured' && v.matchedBy && v.matchedBy !== v.name
                              ? `已就绪（复用 ${v.matchedBy}）`
                              : AUTH_VAR_STATUS_LABEL[v.status]}
                          </em>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
              {preview.authRequirements.notes.map((note, idx) => (
                <div key={idx} className="import-auth-note">{note}</div>
              ))}
              {preview.authRequirements.activeEnvironmentId && (preview.authRequirements.missingVariables.length > 0 || preview.authRequirements.authTypeMismatch) && (
                <label className="import-auth-sync">
                  <input
                    type="checkbox"
                    checked={syncEnvAuth}
                    onChange={(event) => setSyncEnvAuth(event.target.checked)}
                    disabled={busy}
                  />
                  <span>
                    导入时自动为「{preview.authRequirements.activeEnvironmentName}」
                    {preview.authRequirements.missingVariables.length > 0
                      ? `补齐 ${preview.authRequirements.missingVariables.map((v) => v.name).join('、')} 前置变量占位`
                      : ''}
                    {preview.authRequirements.missingVariables.length > 0 && preview.authRequirements.authTypeMismatch ? '，并' : ''}
                    {preview.authRequirements.authTypeMismatch
                      ? `将认证类型设为 ${preview.authRequirements.recommendedAuthType}`
                      : ''}
                  </span>
                </label>
              )}
            </div>
          )}
          {preview.endpoints.length > 0 && <div className="import-confirm-list">
            <div className="import-confirm-list-head">接口预览（展示前 {preview.endpoints.length} / {preview.endpointCount} 个）</div>
            <ul>
              {preview.endpoints.map((ep, idx) => <li key={`${ep.method}:${ep.path}:${idx}`}>
                <MethodPill method={ep.method} />
                <code>{ep.path}</code>
                <span className="import-ep-summary">{ep.summary}</span>
                <em className={`import-ep-badge is-${ep.status}`}>{PREVIEW_STATUS_LABEL[ep.status]}</em>
              </li>)}
            </ul>
          </div>}
          {error && <div role="alert" className="readout is-error">{error}</div>}
        </div>}
      </div>
      <div className="dlg__foot">
        {preview ? <>
          <button className="btn btn--lg" onClick={() => { setPreview(null); setError('') }} disabled={busy}>返回修改</button>
          <button className="btn btn--lg btn--cta" disabled={busy} onClick={confirmImport}>
            {busy ? '正在导入…' : `确认导入到「${targetProjectName}」`}
            <Icon name="chevron-right" />
          </button>
        </> : tab === 'prd' ? <>
          <button className="btn btn--lg" onClick={onClose} disabled={busy}>关闭</button>
          <button className="btn btn--lg btn--cta" disabled={busy || (!docFile && (!docTitle.trim() || !docText.trim()))} onClick={() => void submitProjectDoc()}>
            {busy ? '正在导入…' : '导入项目文档'}
            <Icon name="chevron-right" />
          </button>
        </> : <>
          <button className="btn btn--lg" onClick={onClose} disabled={busy}>取消</button>
          <button className="btn btn--lg btn--cta" disabled={busy || (tab === 'url' ? !url.trim() : !file)} onClick={runPreview}>
            {busy ? '正在解析预检…' : '下一步：预检并确认'}
            <Icon name="chevron-right" />
          </button>
        </>}
      </div>
    </section>
  </div>
}

type ProgressLogEntry = { time: string; message: string; level?: 'info' | 'done' | 'error' }

function nowClock() {
  const d = new Date()
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':')
}

function useGenerationProgress() {
  const [statusText, setStatusText] = useState('')
  const [logs, setLogs] = useState<ProgressLogEntry[]>([])
  const [running, setRunning] = useState(false)

  const start = (initialMessage: string) => {
    setStatusText(initialMessage)
    setLogs([{ time: nowClock(), message: initialMessage, level: 'info' }])
    setRunning(true)
  }

  const handleEvent = (event: GenerateStreamEvent) => {
    if (event.type === 'progress') {
      setStatusText(event.message)
      setLogs((prev) => [...prev, { time: nowClock(), message: event.message, level: 'info' }])
    } else if (event.type === 'done') {
      setStatusText(event.message)
      setLogs((prev) => [...prev, { time: nowClock(), message: event.message, level: 'done' }])
      setRunning(false)
    } else if (event.type === 'error') {
      setLogs((prev) => [...prev, { time: nowClock(), message: event.detail, level: 'error' }])
      setRunning(false)
    }
  }

  const fail = (message: string) => {
    setRunning(false)
    setLogs((prev) => (prev[prev.length - 1]?.message === message ? prev : [...prev, { time: nowClock(), message, level: 'error' }]))
  }

  const finish = () => setRunning(false)

  return { statusText, logs, running, start, handleEvent, fail, finish }
}

function GenerationProgressPanel({ progress }: { progress: ReturnType<typeof useGenerationProgress> }) {
  const logRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [progress.logs.length])
  if (!progress.running && !progress.logs.length) return null
  return (
    <div className="gen-progress" role="status" aria-live="polite">
      <div className="gen-progress__head">
        <span className="gen-progress__status">
          {progress.running && <LoaderCircle size={13} className="spin" aria-hidden="true" />}
          <strong>{progress.statusText || '正在生成…'}</strong>
        </span>
      </div>
      <div className="gen-progress__logs" ref={logRef}>
        {progress.logs.map((entry, idx) => (
          <div key={idx} className={`gen-progress__log${entry.level ? ` is-${entry.level}` : ''}`}>
            <span className="mono">{entry.time}</span>
            <span>{entry.message}</span>
          </div>
        ))}
      </div>
    </div>
  )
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
  const progress = useGenerationProgress()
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
    progress.start(autoSelect ? '已提交 AI 生成任务，准备匹配接口…' : '已提交生成任务…')
    try {
      const result = await streamGenerateCases(
        { endpointIds: selected, categories, datasetIds: selectedDatasets, ...generationAi.requestFields },
        progress.handleEvent,
      )
      const dupSuffix = result.skippedDuplicates ? `，已自动跳过 ${result.skippedDuplicates} 条重复用例` : ''
      if (result.count === 0 && result.skippedDuplicates) {
        await onDone(`本次生成的 ${result.skippedDuplicates} 条用例均已存在，未重复创建`)
      } else {
        await onDone(result.endpointCount !== undefined
          ? `已为 ${result.endpointCount} 个接口生成 ${result.count} 条用例（AI）${dupSuffix}`
          : `生成 ${result.count} 条用例${result.mode === 'rules' ? '（Schema 规则）' : '（AI）'}${dupSuffix}`)
      }
    } catch (reason) {
      const msg = reason instanceof Error ? reason.message : '生成失败'
      setError(msg)
      progress.fail(msg)
    } finally {
      progress.finish()
      setBusy(false)
    }
  }
  return <Modal title="生成测试用例" subtitle="根据接口定义、项目测试规范与参数 Schema 构造可执行场景" onClose={onClose} variant="generation batch-generation">
    <div className="generation-mode"><span className="generation-orb"><Zap size={17} /></span><div><b>测试场景规划</b><small>默认按接口 Schema 与「测试规范」生成；启用 AI 时自动注入项目测试规范与记忆</small></div><span className="mode-badge">规范联动</span></div>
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
    <div className="modal-generation-footer">
      <GenerationProgressPanel progress={progress} />
      {error && <div role="alert" className="form-error">{error}</div>}
      <div className="modal-actions"><button className="button-quiet" onClick={onClose} disabled={busy}>取消</button><button className="button-primary" disabled={busy || generationAi.blocked || !canGenerate} onClick={() => void submit()}>{busy ? <LoaderCircle size={14} className="spin" /> : <Zap size={14} />}{busy ? (autoSelect ? 'AI 匹配并生成中…' : '正在生成…') : '开始生成'}</button></div>
    </div>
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
  const progress = useGenerationProgress()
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
      progress.start(generationAi.enabled ? '已提交单接口 AI 生成任务…' : '已提交单接口生成任务…')
      const result = await streamGenerateCases(
        {
          endpointIds: [endpoint.id], categories, datasetIds: selectedDatasets,
          endpointOverrides: { [endpoint.id]: { path, params: endpointParams, body: bodyOverride } },
          replaceExisting: false,
          ...generationAi.requestFields,
        },
        progress.handleEvent,
      )
      const dupSuffix = result.skippedDuplicates ? `，已自动跳过 ${result.skippedDuplicates} 条重复用例` : ''
      if (result.count === 0 && result.skippedDuplicates) {
        await onDone(`「${endpoint.summary || endpoint.path}」本次生成的 ${result.skippedDuplicates} 条用例均已存在，未重复创建`)
      } else {
        await onDone(`已为「${endpoint.summary || endpoint.path}」追加 ${result.count} 条用例${result.mode === 'rules' ? '（Schema 规则）' : '（AI）'}${dupSuffix}`)
      }
    } catch (reason) {
      const msg = reason instanceof Error ? reason.message : '生成失败'
      setError(msg)
      progress.fail(msg)
    } finally {
      progress.finish()
      setBusy(false)
    }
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
    <div className="modal-generation-footer">
      <GenerationProgressPanel progress={progress} />
      {error && <div role="alert" className="form-error">{error}</div>}
      <div className="modal-actions"><button className="button-quiet" onClick={onClose} disabled={busy}>取消</button><button className="button-primary" disabled={busy || generationAi.blocked || categories.length === 0} onClick={() => void submit()}>{busy ? <LoaderCircle size={14} className="spin" /> : <Zap size={14} />}{busy ? '正在生成…' : '生成并添加用例'}</button></div>
    </div>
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
