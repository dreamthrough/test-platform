import { Fragment, useEffect, useMemo, useState } from 'react'
import {
  Bug,
  Camera,
  ChevronDown,
  ChevronRight,
  Compass,
  Eye,
  Pencil,
  Play,
  Plus,
  Search,
  ShieldCheck,
  Sparkles,
  Trash2,
  Wand2,
} from 'lucide-react'
import { Empty, Frame } from './reference/Layout'
import { api, jsonBody } from './lib/api'
import type { TestEnvironment } from './types'
import './ui-automation.css'

type UiTab = 'page_list' | 'cases' | 'pages' | 'runs' | 'runtime'

type UiRuntime = {
  installed: boolean
  engine: string
  browser: string
  installCommand: string
  message: string
}

type UiPage = { id: string; name: string; urlPath: string; description: string; updatedAt?: string }
type UiElement = {
  id: string
  pageId: string
  name: string
  locatorType: string
  locatorValue: string
  fallbackLocators: string[]
  description: string
}
type UiStep = {
  action: string
  locatorType?: string
  target?: string
  value?: string
  description?: string
  fallbackLocators?: string[]
}
type UiCase = {
  id: string
  name: string
  description: string
  startUrl: string
  steps: UiStep[]
  tags: string[]
  lastStatus?: string | null
  lastRunId?: string | null
  updatedAt: string
}
type UiStepResult = {
  index: number
  action: string
  description: string
  target?: string
  passed: boolean
  durationMs?: number
  error?: string
  actual?: string
  healed?: { from: string; to: string }
  screenshotBase64?: string
}
type UiRun = {
  id: string
  caseId: string
  caseName: string
  environmentName: string
  baseUrl: string
  status: string
  stepResults: UiStepResult[]
  consoleErrors?: string[]
  failedRequests?: { url: string; status: number }[]
  healedCount: number
  durationMs: number
  error?: string | null
  startedAt: string
}

const STATUS_TEXT: Record<string, string> = {
  passed: '通过',
  failed: '失败',
  error: '错误',
  unavailable: '待安装引擎',
  running: '执行中',
  queued: '排队中',
}

const LOCATOR_LABEL: Record<string, string> = {
  css: 'CSS 定位',
  xpath: 'XPath 定位',
  role: 'Role 定位',
  text: 'Text 定位',
  testid: 'TestID 定位',
  placeholder: 'Placeholder 定位',
}

function StatusPill({ status }: { status?: string | null }) {
  const key = status || 'idle'
  const label = status ? (STATUS_TEXT[status] || status) : '未执行'
  return <span className={`ui-pill is-${key}`}>{label}</span>
}

export function UiAutomationPage({
  environments,
  activeEnvironment,
  initialTab = 'cases',
}: {
  environments: TestEnvironment[]
  activeEnvironment?: TestEnvironment
  initialTab?: UiTab
}) {
  const [tab, setTab] = useState<UiTab>(initialTab)
  useEffect(() => {
    setTab(initialTab)
  }, [initialTab])

  const [runtime, setRuntime] = useState<UiRuntime | null>(null)
  const [pages, setPages] = useState<UiPage[]>([])
  const [elements, setElements] = useState<UiElement[]>([])
  const [cases, setCases] = useState<UiCase[]>([])
  const [runs, setRuns] = useState<UiRun[]>([])
  const [selectedEnvId, setSelectedEnvId] = useState(activeEnvironment?.id || '')
  const [selectedPageId, setSelectedPageId] = useState('')
  const [message, setMessage] = useState('')
  const [isErrorMsg, setIsErrorMsg] = useState(false)
  const [busyId, setBusyId] = useState('')

  // Dedicated UI Agent command bar state (strictly isolated from API Agent)
  const [goal, setGoal] = useState('')
  const [startUrl, setStartUrl] = useState('/')
  const [generating, setGenerating] = useState(false)
  const [exploring, setExploring] = useState(false)
  const [graphRunning, setGraphRunning] = useState(false)
  const [graphTrace, setGraphTrace] = useState<{ node: string; status: string; durationMs: number; summary: string }[]>([])

  // UI-isolated memory state
  const [uiMemories, setUiMemories] = useState<{ id: number; content: string; updatedAt: string }[]>([])
  const [uiMemoryScope, setUiMemoryScope] = useState('')
  const [newUiMemory, setNewUiMemory] = useState('')

  // Page & element creation state
  const [pageQuery, setPageQuery] = useState('')
  const [pageModal, setPageModal] = useState<{ mode: 'create' | 'edit'; id?: string; name: string; urlPath: string; description: string } | null>(null)
  const [elemQuery, setElemQuery] = useState('')
  const [elemModal, setElemModal] = useState<{
    mode: 'create' | 'edit'
    id?: string
    pageId: string
    name: string
    locatorType: string
    locatorValue: string
    fallbackText: string
    description: string
  } | null>(null)

  // Step preview / dual-mode visual & JSON editor state
  const [editingCaseId, setEditingCaseId] = useState('')
  const [editorMode, setEditorMode] = useState<'visual' | 'json'>('visual')
  const [editingSteps, setEditingSteps] = useState<UiStep[]>([])
  const [editingStepsJson, setEditingStepsJson] = useState('')

  // Report filters & preview
  const [runFilter, setRunFilter] = useState<'all' | 'passed' | 'failed' | 'unavailable'>('all')
  const [runQuery, setRunQuery] = useState('')
  const [expandedRunId, setExpandedRunId] = useState('')
  const [previewImg, setPreviewImg] = useState<{ src: string; caption: string } | null>(null)

  const notify = (text: string, error = false) => {
    setMessage(text)
    setIsErrorMsg(error)
  }

  const loadAll = async () => {
    try {
      const [rtRes, pRes, eRes, cRes, rRes, mRes] = await Promise.all([
        api<UiRuntime>('/ui/status'),
        api<{ items: UiPage[] }>('/ui/pages'),
        api<{ items: UiElement[] }>('/ui/elements'),
        api<{ items: UiCase[] }>('/ui/cases'),
        api<{ items: UiRun[] }>('/ui/runs'),
        api<{ scope: string; items: { id: number; content: string; updatedAt: string }[] }>('/ui/memories'),
      ])
      setRuntime(rtRes)
      setPages(pRes.items)
      setElements(eRes.items)
      setCases(cRes.items)
      setRuns(rRes.items)
      setUiMemoryScope(mRes.scope)
      setUiMemories(mRes.items)
      if (!expandedRunId && rRes.items[0]) setExpandedRunId(rRes.items[0].id)
    } catch (e) {
      notify(e instanceof Error ? e.message : '加载 UI 自动化数据失败', true)
    }
  }

  useEffect(() => {
    void loadAll()
  }, [])

  useEffect(() => {
    if (!selectedEnvId && activeEnvironment?.id) setSelectedEnvId(activeEnvironment.id)
  }, [activeEnvironment?.id, selectedEnvId])

  const pageNameById = useMemo(() => {
    const map: Record<string, string> = {}
    for (const p of pages) map[p.id] = p.name
    return map
  }, [pages])

  const elemCountByPage = useMemo(() => {
    const map: Record<string, number> = {}
    for (const el of elements) {
      map[el.pageId] = (map[el.pageId] || 0) + 1
    }
    return map
  }, [elements])

  const visibleElements = useMemo(() => {
    const q = elemQuery.trim().toLowerCase()
    return elements.filter((el) => {
      if (selectedPageId && el.pageId !== selectedPageId) return false
      if (!q) return true
      return [el.name, el.locatorValue, el.locatorType, el.description || '', pageNameById[el.pageId] || '']
        .join(' ')
        .toLowerCase()
        .includes(q)
    })
  }, [elements, selectedPageId, elemQuery, pageNameById])

  const exploreLivePage = async () => {
    const raw = (startUrl.trim() && startUrl.trim() !== '/' ? startUrl.trim() : '')
      || goal.match(/https?:\/\/[^\s,，;；"']+/)?.[0]
      || '/'
    setExploring(true)
    notify('')
    try {
      const res = await api<{ ok: boolean; title?: string; urlPath?: string; pageId?: string; syncedElements?: number; elements?: unknown[]; error?: string }>(
        '/ui/explore',
        jsonBody({ url: raw, environmentId: selectedEnvId || undefined, maxElements: 30 }),
      )
      if (!res.ok) {
        notify(res.error || '探索页面失败', true)
      } else {
        notify(`已探索「${res.title || res.urlPath}」，识别 ${res.elements?.length || 0} 个可交互元素，新增入库 ${res.syncedElements || 0} 个`)
        if (res.pageId) setSelectedPageId(res.pageId)
        setTab('pages')
        await loadAll()
      }
    } catch (e) {
      notify(e instanceof Error ? e.message : '探索页面失败', true)
    } finally {
      setExploring(false)
    }
  }

  const saveMemory = async () => {
    if (!newUiMemory.trim()) return
    try {
      await api('/ui/memories', jsonBody({ content: newUiMemory.trim() }))
      setNewUiMemory('')
      notify('已保存到 UI 专属记忆库')
      await loadAll()
    } catch (e) {
      notify(e instanceof Error ? e.message : '保存 UI 记忆失败', true)
    }
  }

  const runLangGraphLoop = async () => {
    if (!goal.trim()) return
    setGraphRunning(true)
    setGraphTrace([])
    notify('')
    try {
      const res = await api<{
        framework: string
        status: string
        runId?: string
        planner: string
        attempts: number
        graphTrace: { node: string; status: string; durationMs: number; summary: string }[]
        synced: { syncedPages: number; syncedElements: number }
      }>(
        '/ui/agent/run-graph',
        jsonBody({
          goal: goal.trim(),
          startUrl: startUrl.trim() || '/',
          environmentId: selectedEnvId || undefined,
          headless: true,
          maxAttempts: 2,
        }),
      )
      setGraphTrace(res.graphTrace || [])
      if (res.runId) setExpandedRunId(res.runId)
      notify(
        `LangGraph 闭环完成：${STATUS_TEXT[res.status] || res.status}（规划 ${res.planner}，尝试 ${res.attempts} 次，同步 ${res.synced.syncedPages} 页面 / ${res.synced.syncedElements} 元素）`,
        res.status === 'failed' || res.status === 'error' || res.status === 'unavailable',
      )
      setTab('runs')
      await loadAll()
    } catch (e) {
      notify(e instanceof Error ? e.message : 'LangGraph 闭环执行失败', true)
    } finally {
      setGraphRunning(false)
    }
  }

  const runCase = async (item: UiCase) => {
    setBusyId(item.id)
    notify('')
    try {
      const run = await api<UiRun & { syncedPages?: number; syncedElements?: number }>(
        `/ui/cases/${item.id}/run`,
        jsonBody({ environmentId: selectedEnvId || undefined, headless: true }),
      )
      const syncHint = (run.syncedPages || run.syncedElements)
        ? ` · 已同步 ${run.syncedPages || 0} 页面 / ${run.syncedElements || 0} 元素`
        : ''
      notify(
        run.status === 'unavailable'
          ? '本机尚未安装 Playwright，请前往「环境与自愈」按指引安装后再执行。'
          : `执行完成：${STATUS_TEXT[run.status] || run.status}（${run.durationMs}ms，自愈 ${run.healedCount} 处）${syncHint}`,
        run.status === 'failed' || run.status === 'error' || run.status === 'unavailable',
      )
      setExpandedRunId(run.id)
      setTab('runs')
      await loadAll()
    } catch (e) {
      notify(e instanceof Error ? e.message : '执行失败', true)
    } finally {
      setBusyId('')
    }
  }

  const generateCase = async (andRun = false) => {
    if (!goal.trim()) return
    setGenerating(true)
    notify('')
    try {
      const created = await api<UiCase & { planner?: string }>(
        '/ui/cases/generate',
        jsonBody({
          goal: goal.trim(),
          startUrl: startUrl.trim() || '/',
          pageId: selectedPageId || undefined,
          save: true,
        }),
      )
      setGoal('')
      const plannerLabel = created.planner === 'llm' ? 'LLM 规划' : '规则模板'
      notify(`已生成 UI 用例「${created.name}」（共 ${created.steps.length} 步 · ${plannerLabel}）`)
      if (andRun) {
        await runCase(created)
        return
      }
      setTab('cases')
      await loadAll()
    } catch (e) {
      notify(e instanceof Error ? e.message : '生成 UI 用例失败', true)
    } finally {
      setGenerating(false)
    }
  }

  const deleteCase = async (id: string) => {
    await api(`/ui/cases/${id}`, { method: 'DELETE' })
    if (editingCaseId === id) setEditingCaseId('')
    await loadAll()
  }

  const openStepEditor = (item: UiCase) => {
    if (editingCaseId === item.id) {
      setEditingCaseId('')
      return
    }
    const copy = (item.steps || []).map((s) => ({ ...s }))
    setEditingCaseId(item.id)
    setEditorMode('visual')
    setEditingSteps(copy)
    setEditingStepsJson(JSON.stringify(copy, null, 2))
  }

  const switchEditorMode = (next: 'visual' | 'json') => {
    if (next === 'json') {
      setEditingStepsJson(JSON.stringify(editingSteps, null, 2))
      setEditorMode('json')
    } else {
      try {
        const parsed = JSON.parse(editingStepsJson)
        if (!Array.isArray(parsed)) throw new Error('步骤必须是 JSON 数组')
        setEditingSteps(parsed)
        setEditorMode('visual')
      } catch (e) {
        notify(e instanceof Error ? e.message : 'JSON 格式有误，无法切回可视化视图', true)
      }
    }
  }

  const updateVisualStep = (idx: number, patch: Partial<UiStep>) => {
    setEditingSteps((prev) => prev.map((s, i) => (i === idx ? { ...s, ...patch } : s)))
  }

  const moveVisualStep = (idx: number, dir: -1 | 1) => {
    setEditingSteps((prev) => {
      const target = idx + dir
      if (target < 0 || target >= prev.length) return prev
      const next = [...prev]
      const [item] = next.splice(idx, 1)
      next.splice(target, 0, item)
      return next
    })
  }

  const saveSteps = async (caseId: string) => {
    try {
      const payloadSteps = editorMode === 'json' ? JSON.parse(editingStepsJson) : editingSteps
      if (!Array.isArray(payloadSteps)) throw new Error('步骤必须是 JSON 数组')
      await api(`/ui/cases/${caseId}`, { ...jsonBody({ steps: payloadSteps }), method: 'PATCH' })
      notify(`已保存 UI 用例步骤（共 ${payloadSteps.length} 步）`)
      setEditingCaseId('')
      await loadAll()
    } catch (e) {
      notify(e instanceof Error ? e.message : '保存步骤失败，请检查 JSON 格式', true)
    }
  }

  const adoptHealed = async (fromLoc: string, toLoc: string) => {
    try {
      const res = await api<{ updated: number; from: string; to: string }>(
        '/ui/elements/adopt-heal',
        jsonBody({ fromLocator: fromLoc, toLocator: toLoc }),
      )
      notify(
        res.updated > 0
          ? `已将 ${res.updated} 个元素的主定位器更新为 ${res.to}（原定位器保留在备选列表）`
          : `未找到主定位器为 ${res.from} 的元素记录`,
      )
      await loadAll()
    } catch (e) {
      notify(e instanceof Error ? e.message : '采纳新定位器失败', true)
    }
  }

  const convertRunToDefect = async (r: UiRun) => {
    try {
      const defect = await api<{ id: string; title: string }>(
        '/defects',
        jsonBody({
          title: `[UI缺陷] ${r.caseName}`,
          severity: 'major',
          caseId: r.caseId,
          caseName: r.caseName,
          environmentName: r.environmentName,
          summary: r.error || `Playwright UI 执行失败（runId: ${r.id}）`,
          evidence: {
            uiRunId: r.id,
            baseUrl: r.baseUrl,
            failedSteps: r.stepResults.filter((s) => !s.passed).map((s) => ({
              index: s.index, action: s.action, description: s.description, target: s.target, error: s.error,
            })),
          },
        }),
      )
      notify(`已创建缺陷 #${defect.id}：${defect.title}`)
    } catch (e) {
      notify(e instanceof Error ? e.message : '转缺陷失败', true)
    }
  }

  const deletePage = async (id: string) => {
    await api(`/ui/pages/${id}`, { method: 'DELETE' })
    if (selectedPageId === id) setSelectedPageId('')
    await loadAll()
  }

  const submitPageModal = async () => {
    if (!pageModal || !pageModal.name.trim()) return
    try {
      if (pageModal.mode === 'create') {
        const created = await api<UiPage>('/ui/pages', jsonBody({
          name: pageModal.name.trim(),
          urlPath: pageModal.urlPath.trim() || '/',
          description: pageModal.description.trim(),
        }))
        setSelectedPageId(created.id)
        notify(`已新建页面「${created.name}」`)
      } else if (pageModal.id) {
        await api(`/ui/pages/${pageModal.id}`, {
          ...jsonBody({
            name: pageModal.name.trim(),
            urlPath: pageModal.urlPath.trim() || '/',
            description: pageModal.description.trim(),
          }),
          method: 'PATCH',
        })
        notify(`已更新页面「${pageModal.name.trim()}」`)
      }
      setPageModal(null)
      await loadAll()
    } catch (e) {
      notify(e instanceof Error ? e.message : '保存页面失败', true)
    }
  }

  const submitElemModal = async () => {
    if (!elemModal || !elemModal.pageId || !elemModal.name.trim() || !elemModal.locatorValue.trim()) return
    const fallbacks = elemModal.fallbackText.split(',').map((s) => s.trim()).filter(Boolean)
    try {
      const payload = {
        pageId: elemModal.pageId,
        name: elemModal.name.trim(),
        locatorType: elemModal.locatorType,
        locatorValue: elemModal.locatorValue.trim(),
        fallbackLocators: fallbacks,
        description: elemModal.description.trim(),
      }
      if (elemModal.mode === 'create') {
        await api('/ui/elements', jsonBody(payload))
        notify(`已新建元素「${payload.name}」`)
      } else if (elemModal.id) {
        await api(`/ui/elements/${elemModal.id}`, { ...jsonBody(payload), method: 'PATCH' })
        notify(`已更新元素「${payload.name}」`)
      }
      setElemModal(null)
      await loadAll()
    } catch (e) {
      notify(e instanceof Error ? e.message : '保存元素失败', true)
    }
  }

  const deleteElement = async (id: string) => {
    await api(`/ui/elements/${id}`, { method: 'DELETE' })
    await loadAll()
  }

  return (
    <Frame
      count={`${cases.length} 条用例 · ${pages.length} 页面 · ${elements.length} 元素`}
      onRefresh={loadAll}
      actions={
        <div className="ui-env-picker">
          <span>目标环境</span>
          <select
            className="ui-select"
            aria-label="UI 执行环境"
            value={selectedEnvId}
            onChange={(e) => setSelectedEnvId(e.target.value)}
          >
            <option value="">默认 / 使用完整 URL</option>
            {environments.map((env) => (
              <option key={env.id} value={env.id}>
                {env.name}{env.baseUrl ? ` (${env.baseUrl})` : ''}
              </option>
            ))}
          </select>
        </div>
      }
    >
      <div className="ui-stack">
        {/* Dedicated UI Agent Input Bar — isolated from API Test Agent */}
        <section className="ui-agent-bar" aria-label="UI 自动化自然语言需求输入框">
          <div className="ui-agent-bar__head">
            <div className="ui-agent-bar__title">
              <span className="ui-agent-bar__icon" aria-hidden="true"><Sparkles size={14} /></span>
              <span>Playwright UI Agent</span>
              <span className="ui-agent-bar__badge">与接口测试隔离</span>
            </div>
            <span className="ui-agent-bar__sub">
              先「探索真实页面」提取定位器，再描述业务目标自动生成可执行步骤
            </span>
          </div>
          <div className="ui-agent-bar__controls">
            <input
              type="text"
              className="ui-input"
              value={goal}
              onChange={(e) => setGoal(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter' && goal.trim() && !generating) void generateCase(false) }}
              placeholder="例如：打开 https://shop.mstest.vip/products 搜索商品并校验列表可见"
            />
            <input
              type="text"
              className="ui-input mono"
              value={startUrl}
              onChange={(e) => setStartUrl(e.target.value)}
              placeholder="起始路径如 /products"
            />
            <div className="ui-agent-bar__actions">
              <button type="button" className="btn" disabled={exploring} onClick={() => void exploreLivePage()}>
                <Compass size={14} />
                {exploring ? '探索中…' : '探索页面'}
              </button>
              <button type="button" className="btn btn--primary" disabled={generating || !goal.trim()} onClick={() => void generateCase(false)}>
                <Wand2 size={14} />
                {generating ? '生成中…' : '生成用例'}
              </button>
              <button type="button" className="btn" disabled={generating || graphRunning || !goal.trim()} onClick={() => void generateCase(true)}>
                <Play size={14} />
                生成并跑
              </button>
              <button type="button" className="btn" disabled={graphRunning || generating || !goal.trim()} onClick={() => void runLangGraphLoop()} title="使用 LangGraph StateGraph 自动执行 explore → plan → run → heal/sync 闭环">
                <Sparkles size={14} />
                {graphRunning ? '闭环中…' : 'Graph 闭环'}
              </button>
            </div>
          </div>
          {graphTrace.length > 0 && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', paddingTop: 2 }}>
              <span className="small muted" style={{ fontWeight: 500 }}>LangGraph 轨迹：</span>
              {graphTrace.map((t, idx) => (
                <span key={`${t.node}-${idx}`} className="ui-locator-chip" title={t.summary}>
                  <span className="ui-locator-chip__type">{t.node}</span>
                  <span>{t.durationMs}ms</span>
                </span>
              ))}
            </div>
          )}
          {message && (
            <div className={`ui-agent-bar__notice${isErrorMsg ? ' is-error' : ''}`}>
              <span>{message}</span>
            </div>
          )}
        </section>

        {/* Sub-view switcher kept light and crisp */}
        <div className="toolbar" style={{ padding: 0 }}>
          <div className="segbar" role="tablist" aria-label="UI 自动化视图">
            <button type="button" className={'seg' + (tab === 'page_list' ? ' is-active' : '')} onClick={() => setTab('page_list')}>
              页面管理 ({pages.length})
            </button>
            <button type="button" className={'seg' + (tab === 'pages' ? ' is-active' : '')} onClick={() => setTab('pages')}>
              元素管理 ({elements.length})
            </button>
            <button type="button" className={'seg' + (tab === 'cases' ? ' is-active' : '')} onClick={() => setTab('cases')}>
              UI 用例 ({cases.length})
            </button>
            <button type="button" className={'seg' + (tab === 'runs' ? ' is-active' : '')} onClick={() => setTab('runs')}>
              测试报告 ({runs.length})
            </button>
            <button type="button" className={'seg' + (tab === 'runtime' ? ' is-active' : '')} onClick={() => setTab('runtime')}>
              引擎与记忆 {runtime ? (runtime.installed ? '· 就绪' : '· 待装') : ''}
            </button>
          </div>
        </div>

        {/* Tab: Page Management Table */}
        {tab === 'page_list' && (() => {
          const q = pageQuery.trim().toLowerCase()
          const filteredPages = pages.filter((p) => {
            if (!q) return true
            return [p.name, p.urlPath, p.description || '', p.id].join(' ').toLowerCase().includes(q)
          })
          return (
            <div className="ui-stack">
              <section className="card">
                <div className="toolbar" style={{ flexWrap: 'wrap', gap: 12 }}>
                  <span className="small muted" style={{ fontWeight: 500 }}>关键词</span>
                  <div style={{ position: 'relative', width: 280 }}>
                    <Search size={14} style={{ position: 'absolute', left: 10, top: 11, color: 'var(--muted)' }} />
                    <input
                      type="search"
                      className="ui-input"
                      value={pageQuery}
                      onChange={(e) => setPageQuery(e.target.value)}
                      placeholder="搜索页面名称或URL"
                      style={{ paddingLeft: 32 }}
                    />
                  </div>
                  <button
                    type="button"
                    className="btn btn--primary"
                    onClick={() => setPageModal({ mode: 'create', name: '', urlPath: '/', description: '' })}
                  >
                    <Plus size={14} />新建页面
                  </button>
                  <span className="grow" />
                  <span className="small muted">共 {filteredPages.length} 个页面</span>
                </div>
              </section>

              <section className="card">
                {filteredPages.length ? (
                  <div className="ui-table-wrap">
                    <table className="ui-table">
                      <thead>
                        <tr>
                          <th>页面名称</th>
                          <th>URL路径</th>
                          <th>描述</th>
                          <th style={{ textAlign: 'center', width: 96 }}>元素数</th>
                          <th style={{ width: 170 }}>更新时间</th>
                          <th style={{ textAlign: 'right', width: 240 }}>操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredPages.map((p) => (
                          <tr key={p.id}>
                            <td>
                              <button
                                type="button"
                                className="ui-page-link"
                                onClick={() => { setSelectedPageId(p.id); setTab('pages') }}
                              >
                                {p.name}
                              </button>
                            </td>
                            <td><code className="mono">{p.urlPath}</code></td>
                            <td className="small muted">{p.description || p.name}</td>
                            <td style={{ textAlign: 'center' }}>
                              <span className="ui-count-box">{elemCountByPage[p.id] || 0}</span>
                            </td>
                            <td className="small muted mono">
                              {p.updatedAt ? p.updatedAt.slice(0, 19).replace('T', ' ') : '—'}
                            </td>
                            <td style={{ textAlign: 'right' }}>
                              <div className="ui-actions">
                                <button
                                  type="button"
                                  className="btn btn--sm"
                                  onClick={() => { setSelectedPageId(p.id); setTab('pages') }}
                                >
                                  <Eye size={12} />详情
                                </button>
                                <button
                                  type="button"
                                  className="btn btn--sm"
                                  onClick={() => setPageModal({
                                    mode: 'edit',
                                    id: p.id,
                                    name: p.name,
                                    urlPath: p.urlPath,
                                    description: p.description || '',
                                  })}
                                >
                                  <Pencil size={12} />编辑
                                </button>
                                <button
                                  type="button"
                                  className="btn btn--sm ui-btn-danger"
                                  onClick={() => void deletePage(p.id)}
                                >
                                  <Trash2 size={12} />删除
                                </button>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <Empty>{pages.length ? '未找到匹配的页面' : '暂无页面记录，点击「新建页面」或顶部「探索页面」自动登记'}</Empty>
                )}
              </section>
            </div>
          )
        })()}

        {/* Tab: Cases */}
        {tab === 'cases' && (
          <section className="card">
            <div className="card__head">
              <div className="card__title">UI 自动化用例</div>
              <span className="small muted">共 {cases.length} 条</span>
            </div>
            {cases.length ? (
              <div className="ui-table-wrap">
                <table className="ui-table">
                  <thead>
                    <tr>
                      <th>用例名称 / 描述</th>
                      <th>起始路径</th>
                      <th>步骤数</th>
                      <th>最近状态</th>
                      <th>更新时间</th>
                      <th style={{ textAlign: 'right' }}>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {cases.map((item) => {
                      const isEditing = editingCaseId === item.id
                      return (
                        <Fragment key={item.id}>
                          <tr className={isEditing ? 'is-selected' : undefined}>
                            <td>
                              <div className="ui-case-cell">
                                <strong>{item.name}</strong>
                                <span>{item.description || `ID ${item.id}`}</span>
                              </div>
                            </td>
                            <td><code className="mono">{item.startUrl}</code></td>
                            <td className="mono">{item.steps.length} 步</td>
                            <td><StatusPill status={item.lastStatus} /></td>
                            <td className="small muted mono">{item.updatedAt.slice(0, 16).replace('T', ' ')}</td>
                            <td style={{ textAlign: 'right' }}>
                              <div className="ui-actions">
                                <button type="button" className="btn btn--sm" onClick={() => openStepEditor(item)}>
                                  {isEditing ? '收起' : '步骤'}
                                </button>
                                <button
                                  type="button"
                                  className="btn btn--sm btn--primary"
                                  disabled={busyId === item.id}
                                  onClick={() => void runCase(item)}
                                >
                                  <Play size={12} />
                                  {busyId === item.id ? '执行中' : '执行'}
                                </button>
                                <button
                                  type="button"
                                  className="btn btn--sm"
                                  aria-label={`删除 ${item.name}`}
                                  onClick={() => void deleteCase(item.id)}
                                >
                                  <Trash2 size={12} />
                                </button>
                              </div>
                            </td>
                          </tr>
                          {isEditing && (
                            <tr>
                              <td colSpan={6} style={{ padding: 0 }}>
                                <div className="ui-editor-drawer">
                                  <div className="ui-editor-drawer__head">
                                    <div className="row" style={{ gap: 10 }}>
                                      <div className="segbar" role="group" aria-label="步骤编辑模式">
                                        <button type="button" className={'seg' + (editorMode === 'visual' ? ' is-active' : '')} onClick={() => switchEditorMode('visual')}>可视化编排</button>
                                        <button type="button" className={'seg' + (editorMode === 'json' ? ' is-active' : '')} onClick={() => switchEditorMode('json')}>JSON 模式</button>
                                      </div>
                                      <span className="small muted">共 {editorMode === 'visual' ? editingSteps.length : editingStepsJson.split('"action"').length - 1} 步</span>
                                    </div>
                                    <span className="mono">#{item.id}</span>
                                  </div>

                                  {editorMode === 'visual' ? (
                                    <div className="ui-step-list">
                                      {editingSteps.map((st, idx) => (
                                        <div key={idx} className="ui-step-row">
                                          <span className="ui-step-idx">{String(idx + 1).padStart(2, '0')}</span>
                                          <select
                                            className="ui-select mono"
                                            value={st.action}
                                            onChange={(e) => updateVisualStep(idx, { action: e.target.value })}
                                          >
                                            {['goto', 'click', 'fill', 'press', 'select', 'wait', 'assert_visible', 'assert_text', 'assert_url', 'screenshot'].map((act) => (
                                              <option key={act} value={act}>{act}</option>
                                            ))}
                                          </select>
                                          <select
                                            className="ui-select"
                                            aria-label="从元素管理引用"
                                            value=""
                                            onChange={(e) => {
                                              const el = elements.find((x) => x.id === e.target.value)
                                              if (el) {
                                                updateVisualStep(idx, {
                                                  locatorType: el.locatorType,
                                                  target: el.locatorValue,
                                                  fallbackLocators: el.fallbackLocators,
                                                  description: st.description || `${st.action} ${el.name}`,
                                                })
                                              }
                                            }}
                                          >
                                            <option value="">引用元素库…</option>
                                            {elements.map((el) => (
                                              <option key={el.id} value={el.id}>
                                                [{pageNameById[el.pageId] || '页面'}] {el.name}
                                              </option>
                                            ))}
                                          </select>
                                          <input
                                            type="text"
                                            className="ui-input mono"
                                            value={st.target || ''}
                                            onChange={(e) => updateVisualStep(idx, { target: e.target.value })}
                                            placeholder={st.action === 'goto' ? 'URL 路径如 /products' : '定位器值或留空'}
                                          />
                                          <input
                                            type="text"
                                            className="ui-input"
                                            value={st.value || ''}
                                            onChange={(e) => updateVisualStep(idx, { value: e.target.value })}
                                            placeholder={st.action === 'wait' ? '毫秒如 1000' : '输入值/断言值'}
                                          />
                                          <div className="ui-actions" style={{ justifyContent: 'flex-end' }}>
                                            <button type="button" className="btn btn--sm" disabled={idx === 0} onClick={() => moveVisualStep(idx, -1)} title="上移">↑</button>
                                            <button type="button" className="btn btn--sm" disabled={idx === editingSteps.length - 1} onClick={() => moveVisualStep(idx, 1)} title="下移">↓</button>
                                            <button type="button" className="btn btn--sm ui-btn-danger" onClick={() => setEditingSteps((prev) => prev.filter((_, i) => i !== idx))} title="删除步骤">
                                              <Trash2 size={12} />
                                            </button>
                                          </div>
                                        </div>
                                      ))}
                                      <div>
                                        <button
                                          type="button"
                                          className="btn btn--sm"
                                          onClick={() => setEditingSteps((prev) => [...prev, { action: 'click', locatorType: 'css', target: '', value: '', description: '新步骤' }])}
                                        >
                                          <Plus size={12} />添加步骤
                                        </button>
                                      </div>
                                    </div>
                                  ) : (
                                    <textarea
                                      className="ui-textarea"
                                      value={editingStepsJson}
                                      onChange={(e) => setEditingStepsJson(e.target.value)}
                                      rows={11}
                                    />
                                  )}

                                  <div className="ui-actions" style={{ justifyContent: 'flex-end' }}>
                                    <button type="button" className="btn btn--sm" onClick={() => setEditingCaseId('')}>取消</button>
                                    <button type="button" className="btn btn--sm btn--primary" onClick={() => void saveSteps(item.id)}>保存步骤</button>
                                  </div>
                                </div>
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty>暂无 UI 用例，请在上方输入自然语言目标点击「生成用例」</Empty>
            )}
          </section>
        )}

        {/* Tab: Element Management (Full-width table matching reference) */}
        {tab === 'pages' && (
          <div className="ui-stack">
            <section className="card">
              <div className="toolbar" style={{ flexWrap: 'wrap', gap: 12 }}>
                <span className="small muted" style={{ fontWeight: 500 }}>所属页面</span>
                <select
                  className="ui-select"
                  aria-label="按所属页面筛选"
                  value={selectedPageId}
                  onChange={(e) => setSelectedPageId(e.target.value)}
                  style={{ width: 200 }}
                >
                  <option value="">全部页面</option>
                  {pages.map((p) => (
                    <option key={p.id} value={p.id}>{p.name} ({p.urlPath})</option>
                  ))}
                </select>
                <span className="small muted" style={{ fontWeight: 500 }}>关键词</span>
                <div style={{ position: 'relative', width: 260 }}>
                  <Search size={14} style={{ position: 'absolute', left: 10, top: 11, color: 'var(--muted)' }} />
                  <input
                    type="search"
                    className="ui-input"
                    value={elemQuery}
                    onChange={(e) => setElemQuery(e.target.value)}
                    placeholder="搜索元素名称或定位参数"
                    style={{ paddingLeft: 32 }}
                  />
                </div>
                <button
                  type="button"
                  className="btn btn--primary"
                  disabled={!pages.length}
                  onClick={() => setElemModal({
                    mode: 'create',
                    pageId: selectedPageId || pages[0]?.id || '',
                    name: '',
                    locatorType: 'css',
                    locatorValue: '',
                    fallbackText: '',
                    description: '',
                  })}
                >
                  <Plus size={14} />新建元素
                </button>
                <span className="grow" />
                <span className="small muted">共 {visibleElements.length} 个元素</span>
              </div>
            </section>

            <section className="card">
              {visibleElements.length ? (
                <div className="ui-table-wrap">
                  <table className="ui-table">
                    <thead>
                      <tr>
                        <th>元素名称</th>
                        <th style={{ width: 150 }}>所属页面</th>
                        <th style={{ width: 138 }}>定位方法</th>
                        <th>定位参数</th>
                        <th>描述</th>
                        <th style={{ textAlign: 'right', width: 170 }}>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleElements.map((el) => (
                        <tr key={el.id}>
                          <td>
                            <button
                              type="button"
                              className="ui-page-link"
                              onClick={() => setElemModal({
                                mode: 'edit',
                                id: el.id,
                                pageId: el.pageId,
                                name: el.name,
                                locatorType: el.locatorType,
                                locatorValue: el.locatorValue,
                                fallbackText: el.fallbackLocators.join(', '),
                                description: el.description || '',
                              })}
                            >
                              {el.name}
                            </button>
                          </td>
                          <td className="small">{pageNameById[el.pageId] || el.pageId}</td>
                          <td>
                            <span className="ui-locator-chip" style={{ background: '#fff' }}>
                              {LOCATOR_LABEL[el.locatorType] || el.locatorType}
                            </span>
                          </td>
                          <td>
                            <code className="mono" style={{ fontSize: 12, color: 'var(--text-2)' }}>{el.locatorValue}</code>
                            {el.fallbackLocators.length > 0 && (
                              <div className="ui-fallback-list">
                                {el.fallbackLocators.map((fb, idx) => (
                                  <span key={idx} className="ui-fallback-tag">{fb}</span>
                                ))}
                              </div>
                            )}
                          </td>
                          <td className="small muted">{el.description || el.name}</td>
                          <td style={{ textAlign: 'right' }}>
                            <div className="ui-actions">
                              <button
                                type="button"
                                className="btn btn--sm"
                                onClick={() => setElemModal({
                                  mode: 'edit',
                                  id: el.id,
                                  pageId: el.pageId,
                                  name: el.name,
                                  locatorType: el.locatorType,
                                  locatorValue: el.locatorValue,
                                  fallbackText: el.fallbackLocators.join(', '),
                                  description: el.description || '',
                                })}
                              >
                                <Pencil size={12} />编辑
                              </button>
                              <button
                                type="button"
                                className="btn btn--sm ui-btn-danger"
                                onClick={() => void deleteElement(el.id)}
                              >
                                <Trash2 size={12} />删除
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <Empty>{elements.length ? '未找到匹配的元素' : '暂无元素，可在顶部点击「探索页面」自动抓取或「+ 新建元素」'}</Empty>
              )}
            </section>
          </div>
        )}

        {/* Tab: Rich Reports */}
        {tab === 'runs' && (() => {
          const totalRuns = runs.length
          const passedRuns = runs.filter((r) => r.status === 'passed').length
          const failedRuns = runs.filter((r) => r.status === 'failed' || r.status === 'error').length
          const totalHealed = runs.reduce((acc, r) => acc + (r.healedCount || 0), 0)
          const avgDuration = totalRuns ? Math.round(runs.reduce((acc, r) => acc + (r.durationMs || 0), 0) / totalRuns) : 0
          const passRate = totalRuns ? Math.round((passedRuns / totalRuns) * 100) : 0
          const filteredRuns = runs.filter((r) => {
            if (runFilter === 'passed' && r.status !== 'passed') return false
            if (runFilter === 'failed' && r.status !== 'failed' && r.status !== 'error') return false
            if (runFilter === 'unavailable' && r.status !== 'unavailable') return false
            const q = runQuery.trim().toLowerCase()
            if (!q) return true
            return [r.caseName, r.id, r.baseUrl, r.environmentName, r.error || ''].join(' ').toLowerCase().includes(q)
          })

          return (
            <div className="ui-stack">
              <div className="metrics">
                <div className="metric">
                  <span className="metric__label">UI 执行总数</span>
                  <span className="metric__num">{totalRuns}<small>次</small></span>
                  <span className="metric__foot">平均耗时 {avgDuration} ms</span>
                </div>
                <div className="metric metric--ok">
                  <span className="metric__label">通过率</span>
                  <span className="metric__num">{passRate}<small>%</small></span>
                  <span className="metric__foot">通过 {passedRuns} / 总计 {totalRuns}</span>
                </div>
                <div className="metric">
                  <span className="metric__label">失败记录</span>
                  <span className="metric__num">{failedRuns}<small>次</small></span>
                  <span className="metric__foot">支持一键转缺陷追踪</span>
                </div>
                <div className="metric metric--blue">
                  <span className="metric__label">定位器自愈</span>
                  <span className="metric__num">{totalHealed}<small>次</small></span>
                  <span className="metric__foot">备选定位器自动命中</span>
                </div>
              </div>

              <section className="card">
                <div className="toolbar" style={{ flexWrap: 'wrap', gap: 10 }}>
                  <div style={{ position: 'relative', flex: '1 1 260px' }}>
                    <Search size={14} style={{ position: 'absolute', left: 10, top: 11, color: 'var(--muted)' }} />
                    <input
                      type="search"
                      className="ui-input"
                      value={runQuery}
                      onChange={(e) => setRunQuery(e.target.value)}
                      placeholder="搜索用例名称、报告 ID、URL 或报错信息…"
                      style={{ paddingLeft: 32 }}
                    />
                  </div>
                  <div className="segbar" role="group" aria-label="报告状态筛选">
                    {([
                      ['all', '全部'],
                      ['passed', '通过'],
                      ['failed', '失败'],
                      ['unavailable', '待安装'],
                    ] as const).map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        className={'seg' + (runFilter === key ? ' is-active' : '')}
                        onClick={() => setRunFilter(key)}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>

                {filteredRuns.length ? (
                  <div className="ui-report-list">
                    {filteredRuns.map((r) => {
                      const isOpen = expandedRunId === r.id
                      const stepPassed = r.stepResults.filter((s) => s.passed).length
                      const screenshots = r.stepResults.filter((s) => s.screenshotBase64)
                      const cardState = r.status === 'passed' ? 'is-passed' : r.status === 'unavailable' ? '' : 'is-failed'
                      return (
                        <article key={r.id} className={`ui-report-card ${cardState}${isOpen ? ' is-open' : ''}`}>
                          <div className="ui-report-card__head" onClick={() => setExpandedRunId(isOpen ? '' : r.id)}>
                            <span className="ui-chevron" aria-hidden="true">
                              {isOpen ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                            </span>
                            <span className="ui-report-card__title">{r.caseName}</span>
                            <StatusPill status={r.status} />
                            {r.healedCount > 0 && <span className="ui-heal-note">自愈 {r.healedCount} 处</span>}
                            <span className="ui-report-card__meta">
                              {r.environmentName || r.baseUrl || '默认'} · {stepPassed}/{r.stepResults.length} 步 · {r.durationMs}ms · {r.startedAt.slice(0, 19).replace('T', ' ')}
                            </span>
                            <span className="grow" />
                            <span className="small mono muted">#{r.id}</span>
                            {(r.status === 'failed' || r.status === 'error') && (
                              <button
                                type="button"
                                className="btn btn--sm"
                                onClick={(e) => { e.stopPropagation(); void convertRunToDefect(r) }}
                              >
                                <Bug size={12} />转缺陷
                              </button>
                            )}
                          </div>

                          {isOpen && (
                            <div className="ui-report-card__body">
                              {r.error && (
                                <div className="ui-error-banner">
                                  <strong>失败原因：</strong>{r.error}
                                </div>
                              )}

                              {((r.consoleErrors?.length || 0) > 0 || (r.failedRequests?.length || 0) > 0) && (
                                <div className="ui-info-grid">
                                  {(r.consoleErrors?.length || 0) > 0 && (
                                    <div style={{ border: '1px solid #f3d2ce', borderRadius: 8, padding: 10, background: '#fff7f6' }}>
                                      <div className="ui-section-label" style={{ color: 'var(--danger)' }}>
                                        前端控制台报错（{r.consoleErrors!.length}）
                                      </div>
                                      {r.consoleErrors!.map((msg, idx) => (
                                        <div key={idx} className="mono" style={{ fontSize: 11.5, color: 'var(--danger)', wordBreak: 'break-word', marginTop: 4 }}>
                                          {msg}
                                        </div>
                                      ))}
                                    </div>
                                  )}
                                  {(r.failedRequests?.length || 0) > 0 && (
                                    <div style={{ border: '1px solid #f5d8b2', borderRadius: 8, padding: 10, background: 'var(--warning-weak)' }}>
                                      <div className="ui-section-label" style={{ color: 'var(--warning)' }}>
                                        失败网络请求 HTTP ≥ 400（{r.failedRequests!.length}）
                                      </div>
                                      {r.failedRequests!.map((req, idx) => (
                                        <div key={idx} className="mono" style={{ fontSize: 11.5, color: 'var(--warning)', wordBreak: 'break-word', marginTop: 4 }}>
                                          [{req.status}] {req.url}
                                        </div>
                                      ))}
                                    </div>
                                  )}
                                </div>
                              )}

                              {r.stepResults.length > 0 && (
                                <div className="ui-table-wrap" style={{ border: '1px solid var(--line)', borderRadius: 8 }}>
                                  <table className="ui-table">
                                    <thead>
                                      <tr>
                                        <th>#</th>
                                        <th>动作</th>
                                        <th>步骤说明</th>
                                        <th>定位器 / 目标</th>
                                        <th>实际结果 / 报错</th>
                                        <th>耗时</th>
                                        <th>状态</th>
                                      </tr>
                                    </thead>
                                    <tbody>
                                      {r.stepResults.map((s) => (
                                        <tr key={s.index} className={s.passed ? undefined : 'is-fail'}>
                                          <td className="mono small muted">{String(s.index).padStart(2, '0')}</td>
                                          <td><code className="mono">{s.action}</code></td>
                                          <td>{s.description}</td>
                                          <td>
                                            <code className="mono" style={{ fontSize: 12 }}>{s.target || '—'}</code>
                                            {s.healed && (
                                              <div>
                                                <span className="ui-heal-note">
                                                  {s.healed.from} → {s.healed.to}
                                                </span>
                                                <button
                                                  type="button"
                                                  className="ui-heal-adopt-btn"
                                                  onClick={() => void adoptHealed(s.healed!.from, s.healed!.to)}
                                                >
                                                  采纳新定位器
                                                </button>
                                              </div>
                                            )}
                                          </td>
                                          <td style={{ color: s.passed ? 'var(--text-2)' : 'var(--danger)', maxWidth: 280, wordBreak: 'break-word' }}>
                                            {s.error || s.actual || '—'}
                                          </td>
                                          <td className="mono small muted" style={{ whiteSpace: 'nowrap' }}>
                                            {s.durationMs != null ? `${s.durationMs} ms` : '—'}
                                          </td>
                                          <td><StatusPill status={s.passed ? 'passed' : 'failed'} /></td>
                                        </tr>
                                      ))}
                                    </tbody>
                                  </table>
                                </div>
                              )}

                              {screenshots.length > 0 && (
                                <div>
                                  <div className="ui-section-label">
                                    <Camera size={12} style={{ verticalAlign: -2, marginRight: 4 }} />
                                    页面截图证据（点击放大）
                                  </div>
                                  <div className="ui-shot-grid">
                                    {screenshots.map((s) => {
                                      const src = `data:image/png;base64,${s.screenshotBase64}`
                                      const caption = `步骤 ${s.index}：${s.description}`
                                      return (
                                        <figure key={s.index} className="ui-shot-card" onClick={() => setPreviewImg({ src, caption })}>
                                          <img src={src} alt={caption} />
                                          <figcaption>{caption}</figcaption>
                                        </figure>
                                      )
                                    })}
                                  </div>
                                </div>
                              )}
                            </div>
                          )}
                        </article>
                      )
                    })}
                  </div>
                ) : (
                  <Empty>{runs.length ? '没有符合筛选条件的 UI 报告' : '暂无 UI 执行报告'}</Empty>
                )}
              </section>

              {previewImg && (
                <div className="ui-lightbox" role="dialog" aria-label="截图预览" onClick={() => setPreviewImg(null)}>
                  <div className="ui-lightbox__inner" onClick={(e) => e.stopPropagation()}>
                    <img src={previewImg.src} alt={previewImg.caption} />
                    <div className="ui-lightbox__cap">{previewImg.caption}</div>
                  </div>
                </div>
              )}
            </div>
          )
        })()}

        {/* Tab: Runtime & Isolated UI Memories */}
        {tab === 'runtime' && (
          <div className="ui-info-grid">
            <section className="card card__body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              <div className="row" style={{ gap: 10 }}>
                <ShieldCheck size={16} color="var(--primary)" />
                <div className="card__title">Playwright 执行引擎</div>
                <StatusPill status={runtime?.installed ? 'passed' : 'unavailable'} />
              </div>
              <p className="small muted" style={{ margin: 0 }}>{runtime?.message || '正在检测本机环境…'}</p>
              {runtime?.installCommand && (
                <div>
                  <div className="ui-section-label">安装命令</div>
                  <pre className="ui-code-block">{runtime.installCommand}</pre>
                </div>
              )}
              <div>
                <div className="ui-section-label">定位器自愈策略</div>
                <p className="small muted" style={{ margin: 0 }}>
                  按 <code className="mono">testid → css#id → placeholder → name → text → role</code> 优先级生成主定位器。执行期若主定位器超时，自动依次尝试备选定位器并在报告中记录自愈轨迹。
                </p>
              </div>
            </section>

            <section className="card card__body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div className="row" style={{ gap: 8 }}>
                <div className="card__title">UI 专属记忆库</div>
                <span className="ui-agent-bar__badge mono">{uiMemoryScope || 'ui:default'}</span>
              </div>
              <p className="small muted" style={{ margin: 0 }}>
                与接口测试 <code className="mono">project:*</code> 记忆域完全隔离，仅用于沉淀 UI 定位器偏好、等待策略与弹窗处理经验。
              </p>
              <div className="ui-form-row">
                <input
                  type="text"
                  className="ui-input"
                  value={newUiMemory}
                  onChange={(e) => setNewUiMemory(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter') void saveMemory() }}
                  placeholder="例如：商品列表搜索框优先使用 placeholder=搜索商品"
                />
                <button type="button" className="btn btn--primary" onClick={() => void saveMemory()} style={{ flexShrink: 0 }}>
                  保存记忆
                </button>
              </div>
              {uiMemories.length ? (
                <div>
                  {uiMemories.map((m) => (
                    <div key={m.id} className="ui-memory-item">
                      <span>{m.content}</span>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="small muted">暂无 UI 专属记忆</div>
              )}
            </section>
          </div>
        )}
      </div>

      {elemModal && (
        <div className="ui-modal-backdrop" role="dialog" aria-label={elemModal.mode === 'create' ? '新建元素' : '编辑元素'} onClick={() => setElemModal(null)}>
          <div className="ui-modal" onClick={(e) => e.stopPropagation()}>
            <div className="ui-modal__head">
              <span>{elemModal.mode === 'create' ? '新建元素' : '编辑元素'}</span>
              <button type="button" className="btn btn--sm" onClick={() => setElemModal(null)}>关闭</button>
            </div>
            <div className="ui-modal__body">
              <div className="ui-field">
                <label>所属页面</label>
                <select className="ui-select" value={elemModal.pageId} onChange={(e) => setElemModal({ ...elemModal, pageId: e.target.value })}>
                  {pages.map((p) => <option key={p.id} value={p.id}>{p.name} ({p.urlPath})</option>)}
                </select>
              </div>
              <div className="ui-field">
                <label>元素名称</label>
                <input
                  type="text"
                  className="ui-input"
                  value={elemModal.name}
                  onChange={(e) => setElemModal({ ...elemModal, name: e.target.value })}
                  placeholder="例如：登录按钮、搜索输入框"
                  autoFocus
                />
              </div>
              <div className="ui-field">
                <label>定位方法</label>
                <select className="ui-select" value={elemModal.locatorType} onChange={(e) => setElemModal({ ...elemModal, locatorType: e.target.value })}>
                  <option value="role">Role 定位</option>
                  <option value="testid">TestID 定位</option>
                  <option value="placeholder">Placeholder 定位</option>
                  <option value="text">Text 定位</option>
                  <option value="css">CSS 定位</option>
                  <option value="xpath">XPath 定位</option>
                </select>
              </div>
              <div className="ui-field">
                <label>定位参数（主定位器）</label>
                <input
                  type="text"
                  className="ui-input mono"
                  value={elemModal.locatorValue}
                  onChange={(e) => setElemModal({ ...elemModal, locatorValue: e.target.value })}
                  placeholder="例如：logo 或 button[type='submit']"
                />
              </div>
              <div className="ui-field">
                <label>备选定位器（逗号分隔，用于自愈）</label>
                <input
                  type="text"
                  className="ui-input mono"
                  value={elemModal.fallbackText}
                  onChange={(e) => setElemModal({ ...elemModal, fallbackText: e.target.value })}
                  placeholder="例如：text=登录, role=button"
                />
              </div>
              <div className="ui-field">
                <label>描述</label>
                <input
                  type="text"
                  className="ui-input"
                  value={elemModal.description}
                  onChange={(e) => setElemModal({ ...elemModal, description: e.target.value })}
                  placeholder="元素用途说明"
                />
              </div>
            </div>
            <div className="ui-modal__foot">
              <button type="button" className="btn" onClick={() => setElemModal(null)}>取消</button>
              <button
                type="button"
                className="btn btn--primary"
                disabled={!elemModal.pageId || !elemModal.name.trim() || !elemModal.locatorValue.trim()}
                onClick={() => void submitElemModal()}
              >
                保存
              </button>
            </div>
          </div>
        </div>
      )}

      {pageModal && (
        <div className="ui-modal-backdrop" role="dialog" aria-label={pageModal.mode === 'create' ? '新建页面' : '编辑页面'} onClick={() => setPageModal(null)}>
          <div className="ui-modal" onClick={(e) => e.stopPropagation()}>
            <div className="ui-modal__head">
              <span>{pageModal.mode === 'create' ? '新建页面' : '编辑页面'}</span>
              <button type="button" className="btn btn--sm" onClick={() => setPageModal(null)}>关闭</button>
            </div>
            <div className="ui-modal__body">
              <div className="ui-field">
                <label>页面名称</label>
                <input
                  type="text"
                  className="ui-input"
                  value={pageModal.name}
                  onChange={(e) => setPageModal({ ...pageModal, name: e.target.value })}
                  placeholder="例如：登录页、商品列表页"
                  autoFocus
                />
              </div>
              <div className="ui-field">
                <label>URL 路径</label>
                <input
                  type="text"
                  className="ui-input mono"
                  value={pageModal.urlPath}
                  onChange={(e) => setPageModal({ ...pageModal, urlPath: e.target.value })}
                  placeholder="例如：/login 或 /products"
                />
              </div>
              <div className="ui-field">
                <label>描述</label>
                <input
                  type="text"
                  className="ui-input"
                  value={pageModal.description}
                  onChange={(e) => setPageModal({ ...pageModal, description: e.target.value })}
                  placeholder="页面职责或业务说明"
                />
              </div>
            </div>
            <div className="ui-modal__foot">
              <button type="button" className="btn" onClick={() => setPageModal(null)}>取消</button>
              <button type="button" className="btn btn--primary" disabled={!pageModal.name.trim()} onClick={() => void submitPageModal()}>
                保存
              </button>
            </div>
          </div>
        </div>
      )}
    </Frame>
  )
}
