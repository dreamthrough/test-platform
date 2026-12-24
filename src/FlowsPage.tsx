import { useContext } from 'react'
import { Frame, Platform, Stamp, Empty, Primary, SearchBox, Pills, Tag, Method, Icon, percent } from './reference/Layout'
import { Table } from './reference/Table'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { ArrowLeft, CheckCircle2, Copy, GripVertical, Link2, LoaderCircle, Plus, Save, Search, SlidersHorizontal, Sparkles, Trash2, Workflow, X } from 'lucide-react'
import { api, jsonBody, streamAiGenerateFlow, type FlowGenerateStreamEvent } from './lib/api'
import { connectionLabel, readAiConnection } from './lib/ai'
import { CaseAssertionsEditor, extractResponseJsonPointers } from './CasesPage'
import { draftRequest, FlowStepParameters, readRequest, requestFieldSummary, requestVariables, type RequestDraft } from './FlowStepParameters'
import { DetailEditor, EditorEndpointDefinition, EditorEnvironment, EditorPriority, EditorRequestRoute, VariableReferences, WorkbenchHeader, WorkbenchNode, WorkbenchSaveBar } from './CaseWorkbench'
import type { AiProvider, CaseAssertion, CasePriority, DependencyGraphData, Endpoint, FlowDraftSeed, FlowStep, FlowWireInfo, ResponseCapture, TestEnvironment, TestFlow } from './types'
import { MethodPill, Modal } from './WorkbenchUI'

export function FlowsPage({ flows, environments, environment, busy, onCreate, onCreateDraft, onEdit, onRun, onRefresh, onConfigureAi }: {
  flows: TestFlow[]; environments: TestEnvironment[]; environment?: TestEnvironment; busy: boolean
  onCreate: () => void; onCreateDraft: (draft: FlowDraftSeed) => void; onEdit: (flow: TestFlow) => void; onRun: (flow: TestFlow) => void
  onRefresh: () => Promise<void>; onConfigureAi: () => void
}) {
  const {cases, runs, notify} = useContext(Platform)
  const [query,setQuery] = useState('')
  const [state,setState] = useState('全部')
  const [id,setId] = useState('')
  const [aiModalOpen, setAiModalOpen] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const verify = (f:TestFlow) => !f.enabled ? '已停用' : cases.find(c => c.id === f.caseId)?.verified ? '已验证' : '待验证'
  const matches = flows.filter(f => f.name.toLowerCase().includes(query.trim().toLowerCase()))
  const rows = matches.filter(f => state === '全部' || state === verify(f))
  const current = rows.find(f => f.id === id) ?? rows[0]

  const duplicateFlow = async (flow: TestFlow) => {
    if (actionBusy) return
    setActionBusy(true)
    try {
      const res = await api<{ id: string; name: string }>(`/flows/${flow.id}/duplicate`, { method: 'POST' })
      await onRefresh()
      notify(`已复制流程「${res.name}」`)
    } catch (reason) {
      notify(reason instanceof Error ? reason.message : '复制流程失败')
    } finally {
      setActionBusy(false)
    }
  }

  const removeFlow = async (flow: TestFlow) => {
    if (actionBusy) return
    if (!window.confirm(`确定删除业务流程「${flow.name}」及其关联流程用例吗？`)) return
    setActionBusy(true)
    try {
      await api(`/flows/${flow.id}`, { method: 'DELETE' })
      await onRefresh()
      notify(`已删除业务流程「${flow.name}」`)
    } catch (reason) {
      notify(reason instanceof Error ? reason.message : '删除流程失败')
    } finally {
      setActionBusy(false)
    }
  }

  return <Frame count={flows.length + ' 个流程'} actions={<div className="row" style={{gap:8}}>
    <button type="button" className="btn" onClick={() => setAiModalOpen(true)}><Sparkles size={14} />AI 生成流程</button>
    <Primary onClick={onCreate}>新建流程</Primary>
  </div>}>
    <div className="split split--wide"><div className="stack-4"><div className="card">
      <div className="toolbar"><SearchBox value={query} set={setQuery} label="搜索流程" placeholder="搜索流程名称..." /><Pills values={matches.map(verify)} value={state} set={setState} /><span className="grow" /><a className="btn" href="#/dependencies"><Icon name="sparkle" />从图谱一键生成</a></div>
      <Table view="flows" empty={!rows.length ? '暂无匹配的业务流程' : undefined}>{rows.map(flow => {
        const compatible = !flow.environmentId || flow.environmentId === environment?.id
        const history = runs.filter(r => r.kind === 'flow' && r.name === flow.name && !!r.finishedAt)
        return <tr key={flow.id} className="clickable" onClick={() => setId(flow.id)}>
          <td><button className="link-name strong" title={flow.name}>{flow.name}</button><span className="sub">{flow.description || flow.endpointNames.join(' → ')}</span></td>
          <td className="num">{flow.stepCount}</td><td><Tag value={verify(flow)} /></td><td className="num">{percent(history.filter(r => r.status === 'passed').length,history.length)}</td><td><Stamp date={flow.updatedAt} /></td>
          <td className="actions" onClick={(e) => e.stopPropagation()}>
            <button className="btn--link small" disabled={busy || !flow.enabled || !compatible} title={!compatible ? '与当前环境不匹配' : '运行业务流'} onClick={() => onRun(flow)}>执行</button>
            <button className="btn--link small" onClick={() => onEdit(flow)}>编辑</button>
            <button className="btn--link small" disabled={actionBusy} onClick={() => void duplicateFlow(flow)}>复制</button>
            <button className="btn--link small danger-text" disabled={actionBusy} onClick={() => void removeFlow(flow)}>删除</button>
          </td>
        </tr>
      })}</Table></div></div>
      <div className="card">{current ? <><div className="card__head"><div><div className="card__title">{current.name}</div><div className="card__sub" style={{marginTop:2}}>{current.stepCount} 个步骤 · {current.steps.flatMap(s => s.captures || []).length} 个数据传递 · {current.steps.flatMap(s => s.assertions || []).length} 条步骤断言</div></div><span className="topbar__spacer"/><Tag value={verify(current)} /></div>
        {current.steps.map((step,i) => <div key={i} className="step"><span className="step__no">{i+1}</span><div className="step__body"><div className="step__name">{step.name}</div>
          <div className="step__meta"><Method method={step.method}/><span className="mono">{step.path}</span></div>
          <div className="step__meta">{step.captures?.map(c => <span key={c.name}>提取 {c.name} ({c.pointer})</span>)}<span>断言 HTTP {step.expectedStatus}</span>{(step.assertions?.length || 0) > 0 && <span>+{step.assertions!.length} 条自定义断言</span>}</div>
        </div><div className="step__side"><button className="icon-btn" aria-label="编辑流程" onClick={() => onEdit(current)}><Icon name="more" /></button></div></div>)}
        <div className="card__body small muted">用例环境 · {environments.find(e => e.id === current.environmentId)?.name || '不限'}</div></> : <Empty>选择流程查看步骤</Empty>}</div>
    </div>
    {aiModalOpen && (
      <AiFlowGeneratorModal
        environments={environments}
        activeEnvironment={environment}
        onClose={() => setAiModalOpen(false)}
        onOpenEditor={(draft) => {
          setAiModalOpen(false)
          onCreateDraft(draft)
        }}
        onSavedDirectly={async (savedName) => {
          setAiModalOpen(false)
          await onRefresh()
          notify(`已直接保存业务流程「${savedName}」`)
        }}
        onConfigureAi={() => {
          setAiModalOpen(false)
          onConfigureAi()
        }}
      />
    )}
  </Frame>
}

function clockNow() {
  const d = new Date()
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':')
}

function AiFlowGeneratorModal({
  environments,
  activeEnvironment,
  onClose,
  onOpenEditor,
  onSavedDirectly,
  onConfigureAi,
}: {
  environments: TestEnvironment[]
  activeEnvironment?: TestEnvironment
  onClose: () => void
  onOpenEditor: (draft: FlowDraftSeed) => void
  onSavedDirectly: (name: string) => Promise<void>
  onConfigureAi: () => void
}) {
  const localAi = readAiConnection()
  const [serverAiLabel, setServerAiLabel] = useState('')
  const [aiChecked, setAiChecked] = useState(false)
  const [goal, setGoal] = useState('')
  const [autoIncludeLogin, setAutoIncludeLogin] = useState(true)
  const [applySpecAssertions, setApplySpecAssertions] = useState(true)
  const [quickPrompts, setQuickPrompts] = useState<string[]>([
    '登录后新增收货地址、查询详情、修改并删除',
    '登录后查询商品详情、加入购物车、创建订单并查询订单详情',
    '登录后领取优惠券并查看我的优惠券列表',
  ])
  const [busy, setBusy] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [statusText, setStatusText] = useState('')
  const [logs, setLogs] = useState<Array<{ time: string; message: string; level?: 'info' | 'done' | 'error' }>>([])
  const [draft, setDraft] = useState<FlowDraftSeed | null>(null)
  const [draftName, setDraftName] = useState('')
  const [draftEnvId, setDraftEnvId] = useState(activeEnvironment?.id || '')

  useEffect(() => {
    let active = true
    void api<{ items: AiProvider[] }>('/ai/providers')
      .then(({ items }) => {
        if (!active) return
        const def = items.find((p) => p.isDefault) || items[0]
        if (def) setServerAiLabel(`${def.name} (${def.model})`)
      })
      .catch(() => undefined)
      .finally(() => { if (active) setAiChecked(true) })

    void api<DependencyGraphData>('/dependencies/graph')
      .then((graph) => {
        if (!active || !graph.recommendedFlows?.length) return
        const dynamicPrompts = graph.recommendedFlows.slice(0, 4).map((rec) => {
          const stepsText = rec.stepsPreview.slice(0, 5).map((s) => s.summary).join(' → ')
          return `${rec.name}：${stepsText}`
        })
        if (dynamicPrompts.length) setQuickPrompts(dynamicPrompts)
      })
      .catch(() => undefined)
    return () => { active = false }
  }, [])

  const hasAi = !!localAi || !!serverAiLabel
  const aiDisplay = localAi ? connectionLabel(localAi) : serverAiLabel ? `服务端默认 · ${serverAiLabel}` : ''

  const generate = async () => {
    if (busy || !goal.trim()) return
    setBusy(true)
    setError('')
    setDraft(null)
    setStatusText('已提交 AI 流程编排任务，正在连接引擎…')
    setLogs([{ time: clockNow(), message: '已提交 AI 流程编排任务…', level: 'info' }])
    try {
      const result = await streamAiGenerateFlow<FlowDraftSeed>(
        {
          goal: goal.trim(),
          autoIncludeLogin,
          applySpecAssertions,
          ...(localAi ? { llm: localAi } : { useServerAi: true }),
        },
        (evt: FlowGenerateStreamEvent<FlowDraftSeed>) => {
          if (evt.type === 'progress') {
            setStatusText(evt.message)
            setLogs((prev) => [...prev, { time: clockNow(), message: evt.message, level: 'info' }])
          } else if (evt.type === 'done') {
            setStatusText(evt.message)
            setLogs((prev) => [...prev, { time: clockNow(), message: evt.message, level: 'done' }])
          } else if (evt.type === 'error') {
            setLogs((prev) => [...prev, { time: clockNow(), message: evt.detail, level: 'error' }])
          }
        },
      )
      setDraft(result)
      setDraftName(result.name)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'AI 生成流程失败')
    } finally {
      setBusy(false)
    }
  }

  const saveDirectly = async () => {
    if (!draft || saving || !draftName.trim()) return
    setSaving(true)
    setError('')
    try {
      await api('/flows', jsonBody({
        name: draftName.trim(),
        description: draft.description || '',
        environmentId: draftEnvId || null,
        priority: 'medium',
        enabled: true,
        endpointIds: draft.endpointIds,
        steps: draft.steps,
      }))
      await onSavedDirectly(draftName.trim())
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存业务流程失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      title={draft ? '预览并确认 AI 编排的业务流程' : 'AI 一句话生成业务流程'}
      subtitle={draft ? '核对生成的步骤、变量串联与断言后，可直接保存或进入编排器精细调整' : '结合当前项目接口文档、测试规范、项目记忆与依赖图谱自动编排完整链路'}
      onClose={() => { if (!busy && !saving) onClose() }}
      variant="generation"
    >
      {!draft ? (
        <div className="ai-flow-modal">
          <div className={'ai-flow-engine-bar' + (!hasAi && aiChecked ? ' is-warn' : '')}>
            <div className="ai-flow-engine-info">
              <Sparkles size={15} />
              <span>
                {hasAi
                  ? <>当前模型：<strong>{aiDisplay}</strong> · 已自动联动测试规范与项目记忆</>
                  : aiChecked
                    ? <>尚未配置 AI 模型，请先配置后再使用（或前往「依赖图谱」免费一键生成）</>
                    : '正在检查可用 AI 模型配置…'}
              </span>
            </div>
            <button type="button" className="btn--link small" onClick={onConfigureAi}>
              {hasAi ? '切换模型' : '去配置 AI'}
            </button>
          </div>

          <label className="form-field">
            <div className="ai-flow-label-row">
              <span>描述你想串联的业务链路</span>
              <small className="muted">{goal.length} / 2000</small>
            </div>
            <textarea
              className="ai-flow-textarea"
              rows={4}
              maxLength={2000}
              value={goal}
              onChange={(e) => { setGoal(e.target.value); setError('') }}
              onKeyDown={(e) => {
                if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && goal.trim() && !busy) {
                  e.preventDefault()
                  void generate()
                }
              }}
              placeholder="例如：登录后查询商品详情、加入购物车、新增收货地址、创建订单并查询订单详情（⌘/Ctrl + Enter 快速生成）"
              disabled={busy}
            />
          </label>

          <div className="ai-flow-options">
            <label className="checkbox-line">
              <input type="checkbox" checked={autoIncludeLogin} disabled={busy} onChange={(e) => setAutoIncludeLogin(e.target.checked)} />
              <span>后续步骤需要鉴权时自动补齐前置登录</span>
            </label>
            <label className="checkbox-line">
              <input type="checkbox" checked={applySpecAssertions} disabled={busy} onChange={(e) => setApplySpecAssertions(e.target.checked)} />
              <span>按「测试规范」自动补齐 $.code 业务码断言与响应路径纠偏</span>
            </label>
          </div>

          <div className="ai-flow-examples">
            <span className="ai-flow-examples-title">基于当前项目接口推荐的快捷描述（点击填入）：</span>
            <div className="ai-flow-example-chips">
              {quickPrompts.map((sample) => (
                <button key={sample} type="button" className="flow-var-chip" disabled={busy} onClick={() => { setGoal(sample); setError('') }}>
                  {sample}
                </button>
              ))}
            </div>
          </div>

          {(busy || logs.length > 0) && (
            <div className="gen-progress" role="status" aria-live="polite">
              <div className="gen-progress-head">
                <span className="gen-progress-status">
                  {busy && <LoaderCircle size={13} className="spin" />}
                  <strong>{statusText || '正在处理…'}</strong>
                </span>
              </div>
              <div className="gen-progress-logs">
                {logs.map((entry, idx) => (
                  <div key={idx} className={`gen-progress-log is-${entry.level || 'info'}`}>
                    <span>{entry.time}</span>
                    <em>{entry.message}</em>
                  </div>
                ))}
              </div>
            </div>
          )}

          {error && (
            <div role="alert" className="form-error">
              {error}
              {error.includes('接入 AI') && <button type="button" className="btn--link small" style={{ marginLeft: 8 }} onClick={onConfigureAi}>去配置 AI</button>}
            </div>
          )}

          <div className="modal-actions">
            <button type="button" className="button-quiet" disabled={busy} onClick={onClose}>取消</button>
            <button type="button" className="button-primary" disabled={busy || !goal.trim() || (!hasAi && aiChecked)} onClick={() => void generate()}>
              {busy ? <LoaderCircle size={14} className="spin" /> : <Sparkles size={14} />}
              {busy ? 'AI 正在编排链路…' : '开始 AI 编排'}
            </button>
          </div>
        </div>
      ) : (
        <div className="ai-flow-preview">
          <div className="ai-flow-preview-top">
            <label className="form-field" style={{ flex: 1 }}>
              <span>业务流程名称</span>
              <input value={draftName} onChange={(e) => setDraftName(e.target.value)} disabled={saving} />
            </label>
            <label className="form-field" style={{ width: 180 }}>
              <span>关联运行环境</span>
              <select value={draftEnvId} onChange={(e) => setDraftEnvId(e.target.value)} disabled={saving}>
                <option value="">不限环境</option>
                {environments.map((env) => <option key={env.id} value={env.id}>{env.name}</option>)}
              </select>
            </label>
          </div>

          <div className="import-confirm-stats">
            <span className="import-stat is-new"><CheckCircle2 size={12} style={{ marginRight: 4 }} />{draft.steps.length} 个接口步骤</span>
            <span className="import-stat is-upd">{draft.wires?.length || 0} 处上下游变量串联</span>
            <span className="import-stat is-dup">{draft.assertionCount ?? draft.steps.reduce((n, s) => n + (s.assertions?.length || 0), 0)} 条步骤断言</span>
          </div>

          {draft.notes && draft.notes.length > 0 && (
            <div className="ai-flow-notes">
              {draft.notes.map((note, idx) => <div key={idx}>• {note}</div>)}
            </div>
          )}

          <div className="ai-flow-step-list">
            {draft.steps.map((step, idx) => {
              const stepWires = (draft.wires || []).filter((w) => w.toStep === idx + 1)
              return (
                <div key={idx} className="ai-flow-step-card">
                  <span className="ai-flow-step-no">{idx + 1}</span>
                  <div className="ai-flow-step-body">
                    <div className="ai-flow-step-head">
                      <MethodPill method={step.method} />
                      <code>{step.path}</code>
                      <strong>{step.name}</strong>
                    </div>
                    <div className="ai-flow-step-meta">
                      <span>预期 HTTP {step.expectedStatus}</span>
                      {(step.assertions?.length || 0) > 0 && <span>· {step.assertions!.length} 条断言</span>}
                      {(step.captures || []).map((c) => (
                        <em key={c.name} className="ai-flow-cap-pill">提取 {c.name} ← {c.pointer}</em>
                      ))}
                      {stepWires.map((w, wi) => (
                        <em key={`${w.variable}-${wi}`} className="ai-flow-wire-pill">引用 ${'{'}flow.{w.variable}{'}'} (来自步骤 {w.fromStep})</em>
                      ))}
                    </div>
                  </div>
                </div>
              )
            })}
          </div>

          {error && <div role="alert" className="form-error">{error}</div>}

          <div className="modal-actions ai-flow-preview-actions">
            <button type="button" className="button-quiet" disabled={saving} onClick={() => { setDraft(null); setError('') }}>
              <ArrowLeft size={14} />返回调整描述
            </button>
            <div className="row" style={{ gap: 8 }}>
              <button
                type="button"
                className="button-secondary"
                disabled={saving}
                onClick={() => onOpenEditor({ ...draft, name: draftName.trim() || draft.name })}
              >
                <SlidersHorizontal size={14} />进入编排器微调
              </button>
              <button type="button" className="button-primary" disabled={saving || !draftName.trim()} onClick={() => void saveDirectly()}>
                {saving ? <LoaderCircle size={14} className="spin" /> : <Save size={14} />}
                {saving ? '正在保存…' : '直接保存流程'}
              </button>
            </div>
          </div>
        </div>
      )}
    </Modal>
  )
}

type DraftStep = Omit<FlowStep, keyof RequestDraft> & RequestDraft & { key: number; endpointId: string; assertions: CaseAssertion[] }
type SavedFlow = { id: string; caseId: string }
const MAX_FLOW_STEPS = 100
const TEMPLATE_CONCURRENCY = 6

function draftStep(step: FlowStep, endpointId: string, key: number): DraftStep {
  return { ...step, endpointId: step.endpointId || endpointId, key, assertions: step.assertions || [], ...draftRequest(step) }
}

export function FlowEditor({ flow, initialDraft, endpoints, environments, activeEnvironment, runBusy, backLabel, onClose, onSaved, onOpenCase, onRun }: {
  flow?: TestFlow; initialDraft?: FlowDraftSeed | null; endpoints: Endpoint[]; environments: TestEnvironment[]; activeEnvironment?: TestEnvironment; runBusy: boolean
  backLabel: string; onClose: () => void; onSaved: (message: string, result: SavedFlow, showCase: boolean) => Promise<void>; onOpenCase: (caseId: string) => void; onRun: (id: string) => void
}) {
  const seed = flow ? null : initialDraft
  const [name, setName] = useState(flow?.name || seed?.name || '')
  const [description, setDescription] = useState(flow?.description || seed?.description || '')
  const [environmentId, setEnvironmentId] = useState(flow?.environmentId || '')
  const [priority, setPriority] = useState<CasePriority>(flow?.priority || 'medium')
  const [enabled, setEnabled] = useState(flow?.enabled ?? true)
  const [endpointSearch, setEndpointSearch] = useState('')
  const [endpointModule, setEndpointModule] = useState<string | null>(null)
  const [showSelected, setShowSelected] = useState(false)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const pickerId = useId()
  const pickerDialog = useRef<HTMLDialogElement>(null)
  const pickerSearch = useRef<HTMLInputElement>(null)
  const endpointResults = useRef<HTMLUListElement>(null)
  const detailAnchor = useRef<HTMLDivElement>(null)
  const [steps, setSteps] = useState<DraftStep[]>(() => {
    if (flow) return flow.steps.map((step, index) => draftStep(step, flow.endpointIds[index] || '', index))
    if (seed) return seed.steps.map((step, index) => draftStep(step, seed.endpointIds[index] || '', index))
    return []
  })
  const nextKey = useRef(steps.length)
  const [openStep, setOpenStep] = useState<number | null>(steps[0]?.key ?? null)
  const [adding, setAdding] = useState(false)
  const [wiring, setWiring] = useState(false)
  const [wireNotice, setWireNotice] = useState(() => seed?.wires?.length ? `已自动编排 ${seed.steps.length} 步并串联 ${seed.wires.length} 处变量传递，核对后保存即可执行。` : '')
  const [dragIndex, setDragIndex] = useState<number | null>(null)
  const [saving, setSaving] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [saved, setSaved] = useState<SavedFlow | undefined>(flow)
  const [error, setError] = useState('')
  const [addError, setAddError] = useState('')
  const signature = JSON.stringify([name, description, environmentId, priority, enabled, steps])
  const [savedSignature, setSavedSignature] = useState(flow ? signature : '')
  const dirty = signature !== savedSignature || selectedIds.length > 0
  const saveStatus = !saved ? '未保存' : dirty ? '有未保存的修改' : '已保存版本'

  const { endpointById, modules, searchIndex } = useMemo(() => ({
    endpointById: new Map(endpoints.map((endpoint) => [endpoint.id, endpoint])),
    modules: Array.from(new Set(endpoints.flatMap((endpoint) => endpoint.tags.length ? endpoint.tags : ['']))),
    searchIndex: endpoints.map((endpoint) => ({
      endpoint,
      text: [endpoint.summary, endpoint.method, endpoint.path, endpoint.operationId,
        ...(endpoint.tags.length ? endpoint.tags : ['默认模块'])].join(' ').toLowerCase(),
    })),
  }), [endpoints])
  const selectedOrder = new Map(selectedIds.map((id, index) => [id, index + 1]))
  const terms = endpointSearch.toLowerCase().trim().split(/\s+/).filter(Boolean)
  const matchingEndpoints = showSelected
    ? selectedIds.flatMap((id) => endpointById.get(id) ?? [])
    : searchIndex.filter(({ endpoint, text }) => (
      (endpointModule === null || (endpointModule === '' ? !endpoint.tags.length : endpoint.tags.includes(endpointModule)))
      && terms.every((term) => text.includes(term))
    )).map(({ endpoint }) => endpoint)
  const visibleSelectedCount = matchingEndpoints.filter((endpoint) => selectedOrder.has(endpoint.id)).length
  const allVisibleSelected = matchingEndpoints.length > 0 && visibleSelectedCount === matchingEndpoints.length
  const exceedsLimit = selectedIds.length > 0 && steps.length + selectedIds.length > MAX_FLOW_STEPS
  const pickerBusy = adding || saving

  useEffect(() => {
    const dialog = pickerDialog.current
    if (!dialog) return
    if (pickerOpen && !dialog.open) {
      dialog.showModal()
      pickerSearch.current?.focus()
    } else if (!pickerOpen && dialog.open) {
      dialog.close()
    }
  }, [pickerOpen])

  const closePicker = () => {
    if (pickerBusy) return
    setSelectedIds([])
    setAddError('')
    setShowSelected(false)
    setPickerOpen(false)
  }
  const resetResultScroll = () => {
    if (endpointResults.current) endpointResults.current.scrollTop = 0
  }
  const toggleEndpoint = (id: string, checked: boolean) => {
    setAddError('')
    setSelectedIds((ids) => checked ? [...ids, id] : ids.filter((item) => item !== id))
  }
  const toggleResults = (checked: boolean) => {
    const visibleIds = new Set(matchingEndpoints.map((endpoint) => endpoint.id))
    setAddError('')
    setSelectedIds((ids) => checked ? Array.from(new Set([...ids, ...visibleIds])) : ids.filter((id) => !visibleIds.has(id)))
  }

  const addEndpoints = async () => {
    if (pickerBusy || !selectedIds.length || exceedsLimit) return
    setAdding(true)
    setAddError('')
    try {
      const newSteps: DraftStep[] = []
      const failedIds: string[] = []
      // Limit concurrent requests while keeping template results in selection order.
      for (let index = 0; index < selectedIds.length; index += TEMPLATE_CONCURRENCY) {
        const batch = selectedIds.slice(index, index + TEMPLATE_CONCURRENCY)
        const results = await Promise.allSettled(batch.map((endpointId) =>
          api<FlowStep>('/flows/step-template?' + new URLSearchParams({ endpointId })),
        ))
        results.forEach((result, offset) => {
          const endpointId = batch[offset]
          if (result.status === 'fulfilled') newSteps.push(draftStep(result.value, endpointId, nextKey.current++))
          else failedIds.push(endpointId)
        })
      }
      setSteps((items) => [...items, ...newSteps])
      if (newSteps.length) setOpenStep((current) => current ?? newSteps[0].key)
      setSelectedIds(failedIds)
      if (failedIds.length) setAddError(`${failedIds.length} 个接口添加失败，已保留在已选列表。`)
      else setPickerOpen(false)
      setShowSelected(failedIds.length > 0)
      if (showSelected || failedIds.length) resetResultScroll()
    } finally {
      setAdding(false)
    }
  }

  const editStep = (key: number, patch: Partial<DraftStep>) => {
    setSteps((items) => items.map((item) => item.key === key ? { ...item, ...patch } : item))
  }
  const move = (index: number, direction: number) => {
    setSteps((items) => {
      const next = [...items]
      const target = index + direction
      if (target < 0 || target >= next.length) return items
      const moved = next[index]
      next[index] = next[target]
      next[target] = moved
      return next
    })
  }
  const reorderStep = (fromIndex: number, toIndex: number) => {
    if (fromIndex === toIndex || fromIndex < 0 || toIndex < 0) return
    setSteps((items) => {
      const next = [...items]
      const [moved] = next.splice(fromIndex, 1)
      next.splice(toIndex, 0, moved)
      return next
    })
  }
  const cloneStep = (index: number) => {
    if (steps.length >= MAX_FLOW_STEPS) return
    const source = steps[index]
    const copyKey = nextKey.current++
    const duplicated: DraftStep = {
      ...source,
      key: copyKey,
      name: `${source.name} (副本)`,
      captures: [],
      assertions: (source.assertions || []).map((a) => ({ ...a })),
    }
    setSteps((items) => [...items.slice(0, index + 1), duplicated, ...items.slice(index + 1)])
    setOpenStep(copyKey)
  }
  const autoWire = async () => {
    if (wiring || pickerBusy || steps.length < 2) return
    setWiring(true)
    setError('')
    setWireNotice('')
    try {
      const serialized = steps.map((item, idx) => ({
        endpointId: item.endpointId,
        name: item.name.trim() || item.path,
        description: item.description || '',
        method: item.method,
        path: item.path.trim(),
        expectedStatus: item.expectedStatus,
        authOverride: item.authOverride,
        captures: item.captures || [],
        assertions: item.assertions || [],
        shopAction: item.shopAction,
        expectedBusinessCodes: item.expectedBusinessCodes,
        ...readRequest(item, idx + 1),
      }))
      const res = await api<{ steps: FlowStep[]; wiredCount: number; wires: FlowWireInfo[] }>(
        '/flows/auto-wire',
        jsonBody({ steps: serialized }),
      )
      setSteps((prev) => res.steps.map((st, idx) => draftStep(st, prev[idx]?.endpointId || st.endpointId || '', prev[idx]?.key ?? nextKey.current++)))
      setWireNotice(
        res.wiredCount > 0
          ? `已自动串联 ${res.wiredCount} 处上下游变量：` + res.wires.slice(0, 4).map((w) => `步骤${w.fromStep}→步骤${w.toStep}(${w.variable})`).join('、')
          : '当前步骤均已串联，或上下游暂无可自动匹配的新字段。',
      )
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '自动串联失败')
    } finally {
      setWiring(false)
    }
  }
  const canSave = !pickerBusy && !wiring && !selectedIds.length && !!name.trim() && steps.length >= 2
  const save = async (showCase: boolean) => {
    if (!canSave) return
    setSaving(true)
    setError('')
    try {
      const endpointIds = steps.map((step) => step.endpointId)
      const settings = steps.map((step, index) => {
        try {
          if (!step.name.trim() || !step.path.trim()) throw new Error('请填写第 ' + (index + 1) + ' 步的名称和路径')
          if (!Number.isInteger(step.expectedStatus) || step.expectedStatus < 100 || step.expectedStatus > 599) {
            throw new Error('第 ' + (index + 1) + ' 步的预期状态码应为 100 到 599')
          }
          const validAssertions = (step.assertions || []).filter((a) => {
            if (a.type === 'latency_ms') return a.expected !== '' && a.expected !== null && a.expected !== undefined
            if (a.type === 'schema') return !!a.expected
            return !!String(a.target || '').trim()
          })
          return {
            name: step.name.trim(), description: step.description || '', path: step.path.trim(), method: step.method,
            endpointId: step.endpointId, expectedStatus: step.expectedStatus, authOverride: step.authOverride, captures: step.captures,
            assertions: validAssertions,
            shopAction: step.shopAction, expectedBusinessCodes: step.expectedBusinessCodes,
            ...readRequest(step, index + 1),
          }
        } catch (reason) {
          setOpenStep(step.key)
          throw reason
        }
      })
      const result = await api<SavedFlow>(saved ? '/flows/' + saved.id : '/flows', {
        ...jsonBody({ name, description, environmentId: environmentId || null, priority, enabled, endpointIds, steps: settings }),
        method: saved ? 'PUT' : 'POST',
      })
      setSaved(result)
      setSavedSignature(signature)
      await onSaved(showCase ? '已保存业务流及关联用例' : '业务流编排已保存', result, showCase)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存业务流失败')
    } finally {
      setSaving(false)
    }
  }

  const selectedIndex = steps.findIndex((step) => step.key === openStep)
  const step = steps[selectedIndex]
  const stepEndpoint = step ? endpointById.get(step.endpointId) : undefined
  const captures = step?.captures || []
  const upstreamVariables = useMemo(() => {
    if (selectedIndex <= 0) return []
    const vars: Array<{ stepIndex: number; name: string; pointer: string }> = []
    for (let i = 0; i < selectedIndex; i += 1) {
      for (const cap of steps[i].captures || []) {
        if (cap.name.trim()) vars.push({ stepIndex: i + 1, name: cap.name.trim(), pointer: cap.pointer })
      }
    }
    return vars
  }, [steps, selectedIndex])
  const candidatePointers = useMemo(
    () => extractResponseJsonPointers(stepEndpoint, step ? String(step.expectedStatus) : '200'),
    [stepEndpoint, step?.expectedStatus],
  )
  const [copiedVar, setCopiedVar] = useState('')
  const copyVariableExpr = (varName: string) => {
    const expr = `\${flow.${varName}}`
    if (navigator.clipboard?.writeText) void navigator.clipboard.writeText(expr)
    setCopiedVar(varName)
    window.setTimeout(() => setCopiedVar((cur) => cur === varName ? '' : cur), 1800)
  }
  const addSuggestedCapture = (varName: string, pointer: string) => {
    if (!step) return
    if (captures.some((c) => c.pointer === pointer)) return
    const existingNames = new Set(steps.flatMap((s) => (s.captures || []).map((c) => c.name)))
    let nameCandidate = varName
    let n = 2
    while (existingNames.has(nameCandidate)) { nameCandidate = `${varName}${n++}` }
    const isSecret = /token|secret|password|key/i.test(nameCandidate)
    editStep(step.key, { captures: [...captures, { name: nameCandidate, pointer, secret: isSecret }] })
  }
  const changeCapture = (index: number, patch: Partial<ResponseCapture>) => {
    editStep(step.key, { captures: captures.map((capture, i) => i === index ? { ...capture, ...patch } : capture) })
  }
  const canRun = saved && !dirty && !pickerBusy && !runBusy && enabled && (!environmentId || environmentId === activeEnvironment?.id)

  const endpointPicker = <dialog ref={pickerDialog} id={pickerId} className="modal flow-node-dialog" aria-labelledby={`${pickerId}-title`}
    onCancel={(event) => { event.preventDefault(); closePicker() }}
    onKeyDown={(event) => {
      if (event.key !== 'Escape' || event.nativeEvent.isComposing) return
      event.preventDefault()
      event.stopPropagation()
      closePicker()
    }}>
    {pickerOpen && <>
      <header className="modal-head">
        <h2 id={`${pickerId}-title`}>添加节点</h2>
        <button className="icon-button" type="button" disabled={pickerBusy} aria-label="关闭弹窗" onClick={closePicker}><X size={17} /></button>
      </header>
      <section className="flow-endpoint-picker" aria-label="选择接口" aria-busy={adding}>
        <div className="flow-picker-views" role="group" aria-label="接口列表视图">
          <button type="button" aria-pressed={!showSelected} onClick={() => { setShowSelected(false); resetResultScroll() }}>接口列表</button>
          <button type="button" aria-pressed={showSelected} onClick={() => { setShowSelected(true); resetResultScroll() }}>已选 {selectedIds.length}</button>
        </div>
        {!showSelected && <>
          <div className="collection-picker-toolbar">
            <label className="filter-search">
              <Search size={14} aria-hidden="true" />
              <input ref={pickerSearch} type="search" aria-label="搜索接口" placeholder="搜索名称、路径、请求方法或模块"
                value={endpointSearch} onChange={(event) => {
                  setEndpointSearch(event.target.value)
                  resetResultScroll()
                }} />
            </label>
          </div>
          {modules.length > 0 && <div className="flow-module-filters" role="group" aria-label="按模块筛选">
            {[null, ...modules].map((module) => <button key={module === null ? 'all' : 'module:' + module} type="button" aria-pressed={endpointModule === module}
              onClick={() => { setEndpointModule(module); resetResultScroll() }}>{module === null ? '全部模块' : module || '默认模块'}</button>)}
          </div>}
          <div className="flow-picker-result-bar">
            <label className="checkbox-line">
              <input type="checkbox" checked={allVisibleSelected}
                ref={(input) => { if (input) input.indeterminate = visibleSelectedCount > 0 && !allVisibleSelected }}
                disabled={!matchingEndpoints.length || pickerBusy} onChange={(event) => toggleResults(event.target.checked)} />全选当前结果
            </label>
            <span className="muted flow-endpoint-count" role="status">{matchingEndpoints.length} 个接口</span>
          </div>
        </>}
        {matchingEndpoints.length ? <ul className="flow-endpoint-results" ref={endpointResults}>
          {matchingEndpoints.map((endpoint) => {
            const order = selectedOrder.get(endpoint.id)
            return <li key={endpoint.id}>
              <label className={'flow-endpoint-option' + (order ? ' is-selected' : '')}>
                <input type="checkbox" checked={!!order} disabled={pickerBusy} onChange={(event) => toggleEndpoint(endpoint.id, event.target.checked)} />
                <MethodPill method={endpoint.method} />
                <span className="flow-endpoint-details">
                  {endpoint.summary && endpoint.summary !== endpoint.path && <b>{endpoint.summary}</b>}
                  <code>{endpoint.path}</code>
                </span>
                {order && <span className="flow-pick-order" aria-hidden="true">{order}</span>}
              </label>
            </li>
          })}
        </ul> : <div className="subtle-empty flow-endpoint-empty">{showSelected ? '尚未勾选接口' : endpoints.length ? '没有匹配的接口' : '请先导入接口文档'}</div>}
        {exceedsLimit && <div className="form-error flow-endpoint-error" role="alert">业务流最多 {MAX_FLOW_STEPS} 步，请减少 {steps.length + selectedIds.length - MAX_FLOW_STEPS} 个已选接口或已添加步骤。</div>}
        {addError && <div className="form-error flow-endpoint-error" role="alert">{addError}</div>}
        <div className="flow-picker-actions">
          <span className="muted" role="status">{`已勾选 ${selectedIds.length} 个接口`}</span>
          <div>
            {selectedIds.length > 0 && <button className="button-quiet" type="button" disabled={pickerBusy}
              onClick={() => { setSelectedIds([]); setAddError('') }}>清空已选</button>}
            <button className="button-secondary" type="button" disabled={pickerBusy} onClick={closePicker}>取消</button>
            <button className="button-primary" type="button" disabled={pickerBusy || !selectedIds.length || exceedsLimit}
              onClick={() => void addEndpoints()}>
              {adding ? <LoaderCircle className="spin" size={14} /> : <Plus size={14} />}
              {adding ? '正在添加…' : selectedIds.length ? `添加 ${selectedIds.length} 个接口` : '添加已选接口'}
            </button>
          </div>
        </div>
      </section>
    </>}
  </dialog>

  return <div className="case-workbench">
    <WorkbenchHeader title={name.trim() || '新建业务流'} subtitle="编排业务链路，生成并验证完整流程用例"
      caseId={saved?.caseId} status={saveStatus} backLabel={backLabel} onBack={onClose}>
      <button className="button-quiet" type="button" disabled={!saved || pickerBusy} onClick={() => saved && onOpenCase(saved.caseId)}>关联用例</button>
      <button className="button-quiet" type="button" disabled={!canRun} title={dirty ? '保存编排后即可执行' : undefined} onClick={() => saved && onRun(saved.id)}>执行用例</button>
      <button className="button-quiet" type="button" disabled={!canSave} onClick={() => void save(false)}>保存编排</button>
      <button className="button-primary" type="button" disabled={!canSave} onClick={() => void save(true)}>{saving && <LoaderCircle className="spin" size={14} />}保存并生成用例</button>
    </WorkbenchHeader>
    <div className="workbench-meta">
      <label className="form-field"><span>业务流名称</span><input value={name} onChange={(event) => setName(event.target.value)} placeholder="例如：登录后创建订单" /></label>
      <label className="form-field"><span>业务说明</span><input value={description} onChange={(event) => setDescription(event.target.value)} placeholder="业务链路说明" /></label>
      <EditorEnvironment label="执行环境" value={environmentId} environments={environments} active={activeEnvironment} onChange={setEnvironmentId} />
    </div>
    <div className="workbench-grid">
      <section className="workbench-pane workbench-chain" aria-label="业务链路">
        <header className="workbench-chain-heading">
          <h2>业务链路 <small>{steps.length}</small></h2>
          <div className="workbench-chain-tools">
            <button className="button-quiet" type="button" disabled={pickerBusy || wiring || steps.length < 2} title="自动匹配上下游响应字段并填入提取规则与 ${flow.xxx} 引用" onClick={() => void autoWire()}>
              {wiring ? <LoaderCircle size={14} className="spin" /> : <Link2 size={14} />}自动串联
            </button>
            <button className="button-quiet" type="button" aria-haspopup="dialog" aria-controls={pickerId} disabled={pickerBusy} onClick={() => setPickerOpen(true)}>
              <Plus size={16} />添加节点
            </button>
          </div>
        </header>
        {wireNotice && <div className="flow-wire-banner" role="status">{wireNotice}</div>}
        <div className="workbench-chain-scroll">
          <div className="workbench-timeline">
            <span className="workbench-start">开始</span>
            {steps.map((node, index) => <div
              key={node.key}
              className={'workbench-timeline-item' + (dragIndex === index ? ' is-dragging' : '')}
              draggable={!pickerBusy}
              onDragStart={() => setDragIndex(index)}
              onDragOver={(e) => e.preventDefault()}
              onDrop={() => { if (dragIndex !== null) reorderStep(dragIndex, index); setDragIndex(null) }}
              onDragEnd={() => setDragIndex(null)}
            >
              <WorkbenchNode index={index} title={node.name || node.path} method={node.method} path={node.path}
                fields={requestFieldSummary(node, node.path)} selected={node.key === openStep} onSelect={() => {
                  setOpenStep(node.key)
                  if (matchMedia('(max-width: 670px)').matches) detailAnchor.current?.scrollIntoView({ block: 'start' })
                }} />
              <div className="workbench-node-actions">
                <span className="flow-drag-handle" title="拖拽调整顺序"><GripVertical size={13} /></span>
                <button type="button" aria-label={'上移第 ' + (index + 1) + ' 步'} disabled={index === 0 || pickerBusy} onClick={() => move(index, -1)}>上移</button>
                <button type="button" aria-label={'下移第 ' + (index + 1) + ' 步'} disabled={index === steps.length - 1 || pickerBusy} onClick={() => move(index, 1)}>下移</button>
                <button type="button" aria-label={'复制第 ' + (index + 1) + ' 步'} disabled={pickerBusy || steps.length >= MAX_FLOW_STEPS} onClick={() => cloneStep(index)}><Copy size={12} />复制</button>
                <button type="button" aria-label={'移除第 ' + (index + 1) + ' 步'} disabled={pickerBusy} onClick={() => {
                  if (node.key === openStep) setOpenStep(steps[index + 1]?.key ?? steps[index - 1]?.key ?? null)
                  setSteps((items) => items.filter((item) => item.key !== node.key))
                }}>移除</button>
              </div>
            </div>)}
            {steps.length < 2 && <p className="workbench-timeline-note">请添加至少两个接口步骤（可拖拽调整顺序）</p>}
          </div>
        </div>
      </section>
      <div className="workbench-detail-anchor" ref={detailAnchor}>
      {step ? <DetailEditor key={step.key} title={step.name} method={step.method} path={step.path}
        actions={<label className="checkbox-line"><input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />启用此业务流</label>}
        description={<label className="form-field"><span>步骤说明</span><input value={step.description || ''} onChange={(event) => editStep(step.key, { description: event.target.value })} placeholder="步骤说明" /></label>}
        request={<>
          <label className="form-field"><span>步骤名称</span><input value={step.name} onChange={(event) => editStep(step.key, { name: event.target.value })} /></label>
          <EditorRequestRoute method={step.method} path={step.path} onMethod={(method) => editStep(step.key, { method })} onPath={(path) => editStep(step.key, { path })} />
          <p className="workbench-hint">相对路径使用当前环境的 Base URL；参数支持 <code>{'${变量名}'}</code> 引用</p>
          {upstreamVariables.length > 0 && <div className="flow-upstream-vars">
            <span>上游已提取变量（点击复制）：</span>
            {upstreamVariables.map((v) => <button key={`${v.stepIndex}-${v.name}`} type="button" className="flow-var-chip" title={`来自步骤 ${v.stepIndex} (${v.pointer})`} onClick={() => copyVariableExpr(v.name)}>
              <code>{`\${flow.${v.name}}`}</code>
              {copiedVar === v.name && <em>已复制</em>}
            </button>)}
          </div>}
          <FlowStepParameters draft={step} onChange={(patch) => editStep(step.key, patch)} />
          {step.shopAction && <p className="workbench-hint">
            Agent 动态造数规则：{({ address: '读取当前账号地址', cart: '排除购物车已有商品', catalog: '分页发现商品', select: `筛选第 ${step.shopAction.slot} 个在售 SKU`, add: `加购第 ${step.shopAction.slot} 个 SKU`, create: '仅使用本轮购物车项创建订单', verify: '核验订单明细与待支付状态', cancel: '取消本轮订单' } as Record<string, string>)[step.shopAction.kind] || step.shopAction.kind}；预期业务码 {step.expectedBusinessCodes?.join(' / ') || '未设置'}。此步骤请求字段受造数规则约束，保存时会校验。
          </p>}
          <div className="workbench-settings">
            <label className="form-field"><span>预期状态码</span><input value={step.expectedStatus || ''} type="number" min="100" max="599" onChange={(event) => editStep(step.key, { expectedStatus: Number(event.target.value) })} /></label>
            <label className="form-field"><span>默认认证</span><select value={step.authOverride || ''} onChange={(event) => editStep(step.key, { authOverride: event.target.value || null })}><option value="">自动（流程令牌优先）</option><option value="none">不使用自动认证</option></select></label>
            <EditorPriority value={priority} onChange={setPriority} />
          </div>
          <CaseAssertionsEditor
            assertions={step.assertions || []}
            onChange={(next) => editStep(step.key, { assertions: next })}
            endpoint={stepEndpoint}
            expectedStatus={String(step.expectedStatus || 200)}
            requestBodyText={step.body}
          />
        </>}
        variables={<>
              <VariableReferences names={requestVariables(step, step.path)} />
              <div className="flow-captures">
                <div className="flow-capture-heading">
                  <div><b>响应提取</b><p>从 <code>/data/id</code> 提取为 <code>orderId</code>，后续请求可引用 <code>{'${flow.orderId}'}</code>。</p></div>
                  <button className="button-secondary" type="button" onClick={() => editStep(step.key, { captures: [...captures, { name: '', pointer: '', secret: false }] })}><Plus size={13} />添加提取规则</button>
                </div>
                {candidatePointers.length > 0 && <div className="flow-capture-hints">
                  <span>响应字段快捷提取（点击添加）：</span>
                  <div className="flow-capture-chips">
                    {candidatePointers.slice(0, 14).map((p) => {
                      const added = captures.some((c) => c.pointer === p.pointer)
                      return <button key={p.pointer} type="button" className={'flow-var-chip' + (added ? ' is-added' : '')} disabled={added} onClick={() => addSuggestedCapture(p.varName, p.pointer)}>
                        <code>{p.pointer}</code>
                        <em>{added ? '已添加' : p.varName}</em>
                      </button>
                    })}
                  </div>
                </div>}
                {captures.map((capture, i) => <div className="flow-capture-row" key={i}>
                  <label className="form-field"><span>变量名</span><input value={capture.name} placeholder="例如：orderId" onChange={(event) => changeCapture(i, { name: event.target.value })} /></label>
                  <label className="form-field"><span>响应 JSON 路径</span><input value={capture.pointer} placeholder="例如：/data/id" onChange={(event) => changeCapture(i, { pointer: event.target.value })} /></label>
                  <label className="checkbox-line"><input type="checkbox" checked={capture.secret} onChange={(event) => changeCapture(i, { secret: event.target.checked })} />敏感值</label>
                  <button className="row-open danger-action" type="button" aria-label={'移除提取规则 ' + (i + 1)} onClick={() => editStep(step.key, { captures: captures.filter((_, j) => j !== i) })}><Trash2 size={14} /></button>
                </div>)}
              </div>
        </>}
        definition={<EditorEndpointDefinition endpoint={stepEndpoint} />}
      /> : <section className="workbench-pane workbench-detail-empty"><Workflow size={25} /><h2>暂无流程节点</h2><button className="button-secondary" type="button" aria-haspopup="dialog" aria-controls={pickerId} onClick={() => setPickerOpen(true)}><Plus size={14} />选择接口</button></section>}
      </div>
    </div>
    {endpointPicker}
    <WorkbenchSaveBar label="保存编排" status={saveStatus} error={error} saving={saving} disabled={!canSave} onSave={() => void save(false)} />
  </div>
}
