import { useContext } from 'react'
import { Frame, Platform, Stamp, Empty, Primary, SearchBox, Pills, Tag, Method, Icon, percent } from './reference/Layout'
import { Table } from './reference/Table'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { LoaderCircle, Plus, Search, Trash2, Workflow, X } from 'lucide-react'
import { api, jsonBody } from './lib/api'
import { draftRequest, FlowStepParameters, readRequest, requestFieldSummary, requestVariables, type RequestDraft } from './FlowStepParameters'
import { DetailEditor, EditorEndpointDefinition, EditorEnvironment, EditorPriority, EditorRequestRoute, VariableReferences, WorkbenchHeader, WorkbenchNode, WorkbenchSaveBar } from './CaseWorkbench'
import type { CasePriority, Endpoint, FlowStep, ResponseCapture, TestEnvironment, TestFlow } from './types'
import { MethodPill } from './WorkbenchUI'

export function FlowsPage({ flows, environments, environment, busy, onCreate, onEdit, onRun }: {
  flows: TestFlow[]; environments: TestEnvironment[]; environment?: TestEnvironment; busy: boolean
  onCreate: () => void; onEdit: (flow: TestFlow) => void; onRun: (flow: TestFlow) => void
}) {
  const {cases, runs} = useContext(Platform)
  const [query,setQuery] = useState('')
  const [state,setState] = useState('全部')
  const [id,setId] = useState('')
  const verify = (f:TestFlow) => !f.enabled ? '已停用' : cases.find(c => c.id === f.caseId)?.verified ? '已验证' : '待验证'
  const matches = flows.filter(f => f.name.toLowerCase().includes(query.trim().toLowerCase()))
  const rows = matches.filter(f => state === '全部' || state === verify(f))
  const current = rows.find(f => f.id === id) ?? rows[0]
  return <Frame count={flows.length + ' 个流程'} actions={<Primary onClick={onCreate}>新建流程</Primary>}>
    <div className="split split--wide"><div className="stack-4"><div className="card">
      <div className="toolbar"><SearchBox value={query} set={setQuery} label="搜索流程" placeholder="搜索流程名称..." /><Pills values={matches.map(verify)} value={state} set={setState} /><span className="grow" /><a className="btn" href="#/dependencies"><Icon name="sparkle" />从图谱生成</a></div>
      <Table view="flows" empty={!rows.length ? '暂无匹配的业务流程' : undefined}>{rows.map(flow => {
        const compatible = !flow.environmentId || flow.environmentId === environment?.id
        const history = runs.filter(r => r.kind === 'flow' && r.name === flow.name && !!r.finishedAt)
        return <tr key={flow.id} className="clickable" onClick={() => setId(flow.id)}>
          <td><button className="link-name strong" title={flow.name}>{flow.name}</button><span className="sub">{flow.description || flow.endpointNames.join(' → ')}</span></td>
          <td className="num">{flow.stepCount}</td><td><Tag value={verify(flow)} /></td><td className="num">{percent(history.filter(r => r.status === 'passed').length,history.length)}</td><td><Stamp date={flow.updatedAt} /></td>
          <td className="actions"><button className="btn--link small" disabled={busy || !flow.enabled || !compatible} title={!compatible ? '与当前环境不匹配' : '运行业务流'} onClick={() => onRun(flow)}>执行</button><button className="btn--link small" onClick={() => onEdit(flow)}>编辑</button></td>
        </tr>
      })}</Table></div></div>
      <div className="card">{current ? <><div className="card__head"><div><div className="card__title">{current.name}</div><div className="card__sub" style={{marginTop:2}}>{current.stepCount} 个步骤 · {current.steps.flatMap(s => s.captures || []).length} 个数据传递</div></div><span className="topbar__spacer"/><Tag value={verify(current)} /></div>
        {current.steps.map((step,i) => <div key={i} className="step"><span className="step__no">{i+1}</span><div className="step__body"><div className="step__name">{step.name}</div>
          <div className="step__meta"><Method method={step.method}/><span className="mono">{step.path}</span></div>
          <div className="step__meta">{step.captures?.map(c => <span key={c.name}>提取 {c.name} → 变量</span>)}<span>断言 HTTP {step.expectedStatus}</span></div>
        </div><div className="step__side"><button className="icon-btn" aria-label="编辑流程" onClick={() => onEdit(current)}><Icon name="more" /></button></div></div>)}
        <div className="card__body small muted">用例环境 · {environments.find(e => e.id === current.environmentId)?.name || '不限'}</div></> : <Empty>选择流程查看步骤</Empty>}</div>
    </div>
  </Frame>
}

type DraftStep = Omit<FlowStep, keyof RequestDraft> & RequestDraft & { key: number; endpointId: string }
type SavedFlow = { id: string; caseId: string }
const MAX_FLOW_STEPS = 100
const TEMPLATE_CONCURRENCY = 6

function draftStep(step: FlowStep, endpointId: string, key: number): DraftStep {
  return { ...step, endpointId, key, ...draftRequest(step) }
}

export function FlowEditor({ flow, endpoints, environments, activeEnvironment, runBusy, backLabel, onClose, onSaved, onOpenCase, onRun }: {
  flow?: TestFlow; endpoints: Endpoint[]; environments: TestEnvironment[]; activeEnvironment?: TestEnvironment; runBusy: boolean
  backLabel: string; onClose: () => void; onSaved: (message: string, result: SavedFlow, showCase: boolean) => Promise<void>; onOpenCase: (caseId: string) => void; onRun: (id: string) => void
}) {
  const [name, setName] = useState(flow?.name || '')
  const [description, setDescription] = useState(flow?.description || '')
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
  const [steps, setSteps] = useState(() => flow?.steps.map((step, index) => draftStep(step, flow.endpointIds[index], index)) || [])
  const nextKey = useRef(steps.length)
  const [openStep, setOpenStep] = useState<number | null>(steps[0]?.key ?? null)
  const [adding, setAdding] = useState(false)
  const [saving, setSaving] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [saved, setSaved] = useState<SavedFlow | undefined>(flow)
  const [error, setError] = useState('')
  const [addError, setAddError] = useState('')
  const signature = JSON.stringify([name, description, environmentId, priority, enabled, steps])
  const [savedSignature, setSavedSignature] = useState(signature)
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
      const moved = next[index]
      next[index] = next[target]
      next[target] = moved
      return next
    })
  }
  const canSave = !pickerBusy && !selectedIds.length && !!name.trim() && steps.length >= 2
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
          return {
            name: step.name.trim(), description: step.description || '', path: step.path.trim(), method: step.method,
            endpointId: step.endpointId, expectedStatus: step.expectedStatus, authOverride: step.authOverride, captures: step.captures,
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
  const captures = step?.captures || []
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
      status={saveStatus} backLabel={backLabel} onBack={onClose}>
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
          <button className="button-quiet" type="button" aria-haspopup="dialog" aria-controls={pickerId} disabled={pickerBusy} onClick={() => setPickerOpen(true)}>
            <Plus size={16} />添加节点
          </button>
        </header>
        <div className="workbench-chain-scroll">
          <div className="workbench-timeline">
            <span className="workbench-start">开始</span>
            {steps.map((node, index) => <div key={node.key} className="workbench-timeline-item">
              <WorkbenchNode index={index} title={node.name || node.path} method={node.method} path={node.path}
                fields={requestFieldSummary(node, node.path)} selected={node.key === openStep} onSelect={() => {
                  setOpenStep(node.key)
                  if (matchMedia('(max-width: 670px)').matches) detailAnchor.current?.scrollIntoView({ block: 'start' })
                }} />
              <div className="workbench-node-actions">
                <button type="button" aria-label={'上移第 ' + (index + 1) + ' 步'} disabled={index === 0 || pickerBusy} onClick={() => move(index, -1)}>上移</button>
                <button type="button" aria-label={'下移第 ' + (index + 1) + ' 步'} disabled={index === steps.length - 1 || pickerBusy} onClick={() => move(index, 1)}>下移</button>
                <button type="button" aria-label={'移除第 ' + (index + 1) + ' 步'} disabled={pickerBusy} onClick={() => {
                  if (node.key === openStep) setOpenStep(steps[index + 1]?.key ?? steps[index - 1]?.key ?? null)
                  setSteps((items) => items.filter((item) => item.key !== node.key))
                }}>移除步骤</button>
              </div>
            </div>)}
            {steps.length < 2 && <p className="workbench-timeline-note">请添加至少两个接口步骤</p>}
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
          <FlowStepParameters draft={step} onChange={(patch) => editStep(step.key, patch)} />
          {step.shopAction && <p className="workbench-hint">
            Agent 动态造数规则：{({ address: '读取当前账号地址', cart: '排除购物车已有商品', catalog: '分页发现商品', select: `筛选第 ${step.shopAction.slot} 个在售 SKU`, add: `加购第 ${step.shopAction.slot} 个 SKU`, create: '仅使用本轮购物车项创建订单', verify: '核验订单明细与待支付状态', cancel: '取消本轮订单' } as Record<string, string>)[step.shopAction.kind] || step.shopAction.kind}；预期业务码 {step.expectedBusinessCodes?.join(' / ') || '未设置'}。此步骤请求字段受造数规则约束，保存时会校验。
          </p>}
          <div className="workbench-settings">
            <label className="form-field"><span>预期状态码</span><input value={step.expectedStatus || ''} type="number" min="100" max="599" onChange={(event) => editStep(step.key, { expectedStatus: Number(event.target.value) })} /></label>
            <label className="form-field"><span>默认认证</span><select value={step.authOverride || ''} onChange={(event) => editStep(step.key, { authOverride: event.target.value || null })}><option value="">自动（流程令牌优先）</option><option value="none">不使用自动认证</option></select></label>
            <EditorPriority value={priority} onChange={setPriority} />
          </div>
        </>}
        variables={<>
              <VariableReferences names={requestVariables(step, step.path)} />
              <div className="flow-captures">
                <div className="flow-capture-heading">
                  <div><b>响应提取</b><p>从 <code>/data/id</code> 提取为 <code>orderId</code>，后续请求可引用 <code>{'${flow.orderId}'}</code>。</p></div>
                  <button className="button-secondary" type="button" onClick={() => editStep(step.key, { captures: [...captures, { name: '', pointer: '', secret: true }] })}><Plus size={13} />添加提取规则</button>
                </div>
                {captures.map((capture, i) => <div className="flow-capture-row" key={i}>
                  <label className="form-field"><span>变量名</span><input value={capture.name} placeholder="orderId" onChange={(event) => changeCapture(i, { name: event.target.value })} /></label>
                  <label className="form-field"><span>响应 JSON 路径</span><input value={capture.pointer} placeholder="/data/id" onChange={(event) => changeCapture(i, { pointer: event.target.value })} /></label>
                  <label className="checkbox-line"><input type="checkbox" checked={capture.secret} onChange={(event) => changeCapture(i, { secret: event.target.checked })} />敏感值</label>
                  <button className="row-open danger-action" type="button" aria-label={'移除提取规则 ' + (i + 1)} onClick={() => editStep(step.key, { captures: captures.filter((_, j) => j !== i) })}><Trash2 size={14} /></button>
                </div>)}
              </div>
        </>}
        definition={<EditorEndpointDefinition endpoint={endpointById.get(step.endpointId)} />}
      /> : <section className="workbench-pane workbench-detail-empty"><Workflow size={25} /><h2>暂无流程节点</h2><button className="button-secondary" type="button" aria-haspopup="dialog" aria-controls={pickerId} onClick={() => setPickerOpen(true)}><Plus size={14} />选择接口</button></section>}
      </div>
    </div>
    {endpointPicker}
    <WorkbenchSaveBar label="保存编排" status={saveStatus} error={error} saving={saving} disabled={!canSave} onSave={() => void save(false)} />
  </div>
}
