import { useEffect, useRef, useState } from 'react'
import { ArrowRight, ArrowUpRight, FileCode2, Globe2, LoaderCircle, Play, Plus, RefreshCw, Sparkles, Trash2 } from 'lucide-react'
import { Frame, Icon, Pills, Primary, SearchBox, Select, Stamp, Tag } from './reference/Layout'
import {
  DetailEditor,
  EditorEndpointDefinition,
  EditorEnvironment,
  EditorPriority,
  EditorRequestRoute,
  VariableReferences,
  WorkbenchHeader,
  WorkbenchNode,
  WorkbenchSaveBar,
} from './CaseWorkbench'
import { draftRequest, FlowStepParameters, readRequest, requestFieldSummary, requestVariables } from './FlowStepParameters'
import { isCaseLinkedToEndpoint } from './InterfacesPage'
import { MethodPill } from './WorkbenchUI'
import { api } from './lib/api'
import { canRunInEnvironment } from './lib/environment'
import { formatDate } from './lib/formatDate'
import { formatJson } from './lib/schemaForm'
import type { CaseAssertion, CaseAssertionType, CaseDraft, CasePriority, Endpoint, TestCase, TestEnvironment } from './types'

const casePriorityLabels: Record<CasePriority, string> = {
  important: '重要',
  high: '高',
  medium: '中',
  low: '低',
}

function CasePriorityOptions() {
  return Object.entries(casePriorityLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)
}

function categoryClass(category: string) {
  return /权限|认证/.test(category) ? 'purple' : /异常|参数/.test(category) ? 'amber' : /业务/.test(category) ? 'blue' : 'green'
}

function EmptyState({ title, action, onAction }: { title: string; action: string; onAction: () => void }) {
  return <div className="empty-state"><div className="empty-icon"><FileCode2 size={18} /></div><b>{title}</b><button className="text-button" onClick={onAction}>{action}<ArrowRight size={13} /></button></div>
}

export function CasesPage({ endpoint, cases, drafts, environments, activeEnvironment, highlighted, onToggle, onGenerate, onEdit, onDelete, onRun, onRefresh, onOpenRun, busy }: {
  endpoint: string | null
  cases: TestCase[]
  drafts: CaseDraft[]
  environments: TestEnvironment[]
  activeEnvironment?: TestEnvironment
  highlighted: string | null
  onToggle: (item: TestCase) => void
  onGenerate: () => void
  onEdit: (item: TestCase) => void
  onDelete: (ids: string[]) => Promise<void>
  onRun: (ids?: string[]) => Promise<void>
  onRefresh: () => Promise<void>
  onOpenRun: (id: string) => void
  busy: boolean
}) {
  const [view, setView] = useState<'cases' | 'drafts'>('cases')
  const [category, setCategory] = useState('全部类型')
  const [priorityFilter, setPriorityFilter] = useState('')
  const [checkedIds, setCheckedIds] = useState<string[]>([])
  const highlightedRow = useRef<HTMLTableRowElement>(null)
  const hasHighlightedCase = cases.some((item) => item.id === highlighted)
  useEffect(() => {
    const row = highlightedRow.current
    if (row) { row.focus({ preventScroll: true }); row.scrollIntoView({ block: 'center', inline: 'nearest' }) }
  }, [highlighted, hasHighlightedCase])
  const [query, setQuery] = useState('')
  const [kind, setKind] = useState(highlighted || endpoint ? '全部类型' : '单接口用例')
  const [status, setStatus] = useState('全部')
  const [extra, setExtra] = useState(false)
  const type = (item: TestCase) => item.method === 'FLOW' || item.steps?.length ? '业务流程用例' : '单接口用例'
  const verify = (item: TestCase) => !item.enabled ? '已停用' : item.verified ? '已验证' : '待验证'
  const matches = cases.filter((item) => (!endpoint || isCaseLinkedToEndpoint(item, endpoint)) && (kind === '全部类型' || type(item) === kind) &&
    [item.name, item.category, item.method, item.path].join(' ').toLowerCase().includes(query.trim().toLowerCase()) &&
    (category === '全部类型' || item.category === category) && (!priorityFilter || item.priority === priorityFilter))
  const filtered = matches.filter((item) => status === '全部' || status === verify(item))
  const selectedIds = filtered.filter((item) => checkedIds.includes(item.id)).map((item) => item.id)
  const selectedCases = cases.filter((item) => selectedIds.includes(item.id))
  const selectedRunnable = selectedCases.filter((item) => activeEnvironment ? canRunInEnvironment(item, activeEnvironment.id) : item.enabled)
  const enabledCases = cases.filter((item) => item.enabled)
  const applicableCases = activeEnvironment ? cases.filter((item) => canRunInEnvironment(item, activeEnvironment.id)) : enabledCases
  const allRunCount = applicableCases.length
  const runAll = () => {
    if (!allRunCount) return
    if (!activeEnvironment) { void onRun(enabledCases.map((item) => item.id)); return }
    if (!window.confirm(`确认运行「${activeEnvironment.name}」下全部 ${allRunCount} 条已启用且适用的用例？\n本次将批量执行，而不是只运行当前筛选中的某一条用例。`)) return
    void onRun(applicableCases.map((item) => item.id))
  }
  const environmentNames = new Map(environments.map((env) => [env.id, env.name]))
  const categories = ['全部类型', ...Array.from(new Set(cases.map((item) => item.category)))]
  const toggleSelected = (id: string) => setCheckedIds((current) => current.includes(id) ? current.filter((value) => value !== id) : [...current, id])
  const clearFilters = () => { if (endpoint) location.hash = '/cases'; setQuery(''); setKind('全部类型'); setStatus('全部'); setCategory('全部类型'); setPriorityFilter(''); setCheckedIds([]) }
  const draftCounts = drafts.reduce((counts, draft) => {
    counts[draft.status] = (counts[draft.status] || 0) + 1
    return counts
  }, {} as Record<string, number>)
  const actions = cases.length || drafts.length ? <>
    <button className="btn" onClick={() => setView(view === 'drafts' ? 'cases' : 'drafts')}>{view === 'drafts' ? '用例库 ' + cases.length : '草稿库 ' + drafts.length}</button>
    <Primary onClick={onGenerate} icon="sparkle">生成用例</Primary>
  </> : undefined
  return <Frame count={filtered.length + ' / ' + cases.length + ' 条用例'} actions={actions}>
    {view === 'drafts' ? <section className="panel list-panel"><CaseDraftsView drafts={drafts} draftCounts={draftCounts} onRefresh={onRefresh} onOpenRun={onOpenRun} onGenerate={onGenerate} busy={busy} /></section> :
    <div className="card card--flex">
      <div className="toolbar">
        <SearchBox value={query} set={setQuery} placeholder="搜索用例名称或说明..." label="搜索用例名称或说明" />
        <div className="field"><span className="field__label">用例类型</span><Select label="用例类型" value={kind} set={setKind}><option>单接口用例</option><option>业务流程用例</option><option>全部类型</option></Select></div>
        <Pills value={status} set={setStatus} values={matches.map(verify)} />
        <span className="grow" />
        {cases.length > 0 && <button className="icon-btn" aria-label="更多筛选" aria-expanded={extra} onClick={() => setExtra(!extra)}><Icon name="filter" /></button>}
        <button className="btn btn--ghost" onClick={clearFilters}>清除筛选</button>
      </div>
      {(extra || selectedIds.length > 0 || endpoint) && <div className="case-extra">
        {endpoint && <span className="small muted">仅显示当前接口关联的用例</span>}
        {extra && <><Select label="用例分类" value={category} set={setCategory}>{categories.map((item) => <option key={item}>{item}</option>)}</Select>
        <Select label="按优先级筛选" value={priorityFilter} set={setPriorityFilter}><option value="">全部优先级</option><CasePriorityOptions /></Select></>}
        {selectedIds.length > 0 && <button className="btn btn--danger" disabled={busy} onClick={() => void onDelete(selectedIds)}>删除所选 ({selectedIds.length})</button>}
      </div>}
      <div className="table-wrap"><table className="table">
        <colgroup>{['name', 'type', 'verify', 'enable', 'update', 'op'].map((c) => <col key={c} className={'c-' + c} />)}</colgroup>
        <thead><tr><th>{filtered.length > 0 && <input type="checkbox" aria-label="全选用例" checked={selectedIds.length === filtered.length} onChange={(e) => setCheckedIds(e.target.checked ? filtered.map((item) => item.id) : [])} />}用例名称</th><th>用例类型</th><th>验证状态</th><th>启用状态</th><th>更新时间</th><th style={{ textAlign: 'right' }}>操作</th></tr></thead>
        <tbody>{filtered.map((item) => <tr key={item.id} ref={item.id === highlighted ? highlightedRow : undefined} tabIndex={item.id === highlighted ? -1 : undefined} className={item.id === highlighted ? 'is-selected' : ''}>
          <td><input type="checkbox" checked={selectedIds.includes(item.id)} onChange={() => toggleSelected(item.id)} aria-label={'选择' + item.name} />
            <button className="link-name check-name strong" title={item.name} onClick={() => onEdit(item)}>{item.name}</button>
            <span className="sub">{item.method} {item.path} · {item.expectedStatus} · {item.environmentId ? environmentNames.get(item.environmentId) || '环境不可用' : '不限环境'}</span></td>
          <td>{type(item)}<span className="sub">{casePriorityLabels[item.priority || 'medium']} · {item.category}</span></td>
          <td><Tag value={verify(item)} /></td>
          <td><button className={'toggle-switch ' + (item.enabled ? 'on' : '')} onClick={() => void onToggle(item)} aria-label={item.enabled ? '停用用例' : '启用用例'}><span /></button><span className="toggle-label">{item.enabled ? '已启用' : '已停用'}</span></td>
          <td><Stamp date={item.updatedAt} /></td>
          <td style={{ textAlign: 'right', paddingInline: 5 }}>
            <button className="icon-btn" title="编辑用例" aria-label={'编辑' + item.name} onClick={() => onEdit(item)}><Icon name="edit" /></button>
            <button className="icon-btn" title={item.enabled ? '运行当前用例' : '请先启用该用例'} aria-label={'运行' + item.name} disabled={busy || !item.enabled} onClick={() => void onRun([item.id])}><Icon name="play" /></button>
            <button className="icon-btn" title="删除用例" aria-label={'删除' + item.name} disabled={busy} onClick={() => void onDelete([item.id])}><Icon name="trash" /></button>
          </td>
        </tr>)}</tbody>
      </table></div>
      {!filtered.length && <div className="empty empty--tall">
        <span className="empty__icon"><Icon name="list" /></span>
        <p className="empty__title">{cases.length ? '没有符合筛选条件的用例' : '还没有用例'}</p>
        {!cases.length && <p className="empty__desc">AI 保存用例后，返回这里刷新查看；如果需要确认测试范围，点击生成用例继续</p>}
        <div className="empty__actions">{cases.length ? <button className="btn" onClick={clearFilters}>清除筛选</button> : <><Primary icon="sparkle" onClick={onGenerate}>生成用例</Primary><a className="btn" href="#/interfaces">先去选择接口</a></>}</div>
      </div>}
      {cases.length > 0 && <>
        <div className="panel-foot">
          <span><Globe2 size={14} />{activeEnvironment ? '当前环境 · ' + activeEnvironment.name : '未激活环境'}{selectedIds.length > 0 ? ` · 已选 ${selectedIds.length} 条` : ' · 未选择用例'}</span>
          {selectedIds.length > 0
            ? <button className="button-primary" disabled={busy || selectedRunnable.length === 0} onClick={() => void onRun(selectedRunnable.map((item) => item.id))} title={selectedRunnable.length < selectedIds.length ? '已自动排除停用或不适用于当前环境的用例' : undefined}><Play size={13} fill="currentColor" />{selectedRunnable.length ? `运行所选用例 (${selectedRunnable.length})` : '所选用例均不可运行'}</button>
            : <button className="button-primary" disabled={busy || allRunCount === 0} onClick={runAll} title="运行前会先确认执行范围"><Play size={13} fill="currentColor" />{activeEnvironment ? `运行全部适用用例 (${allRunCount})` : `运行全部已启用用例 (${allRunCount})`}</button>}
        </div>
      </>}
    </div>}
  </Frame>
}

function CaseDraftsView({ drafts, draftCounts, onRefresh, onOpenRun, onGenerate, busy }: {
  drafts: CaseDraft[]
  draftCounts: Record<string, number>
  onRefresh: () => Promise<void>
  onOpenRun: (id: string) => void
  onGenerate: () => void
  busy: boolean
}) {
  const statusLabels: Record<string, string> = {
    draft: '待执行', running: '执行中', interrupted: '待核对', failed: '未通过', promoted: '已加入用例库',
  }
  return <>
    <div className="case-draft-summary">
      <div><b>Agent 草稿库</b><span>草稿先进入这里验证，只有执行通过的用例才会自动进入正式用例库。</span></div>
      <div className="case-draft-counts">
        {Object.entries(draftCounts).map(([status, count]) => <span key={status} className={`draft-status ${status}`}>{statusLabels[status] || status} {count}</span>)}
        {!drafts.length && <span className="muted">暂无草稿</span>}
      </div>
      <button className="button-secondary" type="button" disabled={busy} onClick={() => void onRefresh()}><RefreshCw size={14} />刷新状态</button>
    </div>
    <div className="table-wrap"><table className="data-table cases-table">
      <thead><tr><th>用例名称</th><th>状态</th><th>接口</th><th>类型</th><th>预期状态</th><th>执行批次</th><th>最近更新</th><th></th></tr></thead>
      <tbody>{drafts.map((draft) => <tr key={draft.id}>
        <td><b>{draft.name}</b>{draft.method === 'FLOW' && <small className="block-sub">业务流 · {draft.steps?.length || 0} 步</small>}{draft.failureReason && <small className="block-sub">{draft.failureReason}</small>}</td>
        <td><span className={`draft-status ${draft.status}`}>{statusLabels[draft.status] || draft.status}</span></td>
        <td><div className="endpoint-route compact"><MethodPill method={draft.method} /><code>{draft.path}</code></div></td>
        <td><span className={`category-pill ${categoryClass(draft.category)}`}>{draft.method === 'FLOW' ? '业务流' : draft.category}</span></td>
        <td><span className="status-code">{draft.expectedStatus}</span></td>
        <td><code>{draft.runId || draft.batchId}</code></td>
        <td className="muted">{formatDate(draft.updatedAt)}</td>
        <td>{draft.runId && <button className="row-open" type="button" aria-label={`查看${draft.name}执行报告`} onClick={() => onOpenRun(draft.runId!)}><ArrowUpRight size={14} /></button>}</td>
      </tr>)}</tbody>
    </table></div>
    {!drafts.length && <EmptyState title="还没有 Agent 用例草稿" action="生成测试用例" onAction={onGenerate} />}
    <div className="panel-foot"><span><Sparkles size={14} />在 Agent 工作台确认验证计划后执行，通过项自动加入正式库</span></div>
  </>
}

export function CaseEditor({ item, endpoint, environments, activeEnvironment, runBusy, onClose, onRun, onDone }: {
  item: TestCase
  endpoint?: Endpoint
  environments: TestEnvironment[]
  activeEnvironment?: TestEnvironment
  runBusy: boolean
  onClose: () => void
  onRun: () => void
  onDone: (message: string) => Promise<void>
}) {
  const [name, setName] = useState(item.name)
  const [category, setCategory] = useState(item.category)
  const [priority, setPriority] = useState<CasePriority>(item.priority ?? 'medium')
  const [environmentId, setEnvironmentId] = useState(item.environmentId || '')
  const [method, setMethod] = useState(item.method)
  const [path, setPath] = useState(item.path)
  const [expectedStatus, setExpectedStatus] = useState(String(item.expectedStatus))
  const [request, setRequest] = useState(() => draftRequest(item))
  const [authOverride, setAuthOverride] = useState(item.authOverride || '')
  const [steps, setSteps] = useState(() => formatJson(item.steps || []))
  const [assertions, setAssertions] = useState<CaseAssertion[]>(() => item.assertions || [])
  const [enabled, setEnabled] = useState(item.enabled)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const signature = JSON.stringify([name, category, priority, environmentId, method, path, expectedStatus, request, authOverride, steps, assertions, enabled])
  const [savedSignature, setSavedSignature] = useState(signature)
  const dirty = signature !== savedSignature
  const saveStatus = dirty ? '有未保存的修改' : '已保存版本'
  const variables = requestVariables(request, path)
  const needsLogin = authOverride !== 'none' && ![401, 403].includes(Number(expectedStatus)) && endpoint?.method === method
    && endpoint.path === path && endpoint.security.some((scheme) => /bearer/i.test(scheme))
  const submit = async () => {
    setBusy(true); setError('')
    try {
      const status = Number(expectedStatus)
      if (!name.trim() || !category.trim() || !method.trim() || !path.trim()) throw new Error('名称、用例类型、请求方法和路径不能为空')
      if (!Number.isInteger(status) || status < 100 || status > 599) throw new Error('预期状态码必须是 100 到 599 的整数')
      const body: Record<string, unknown> = {
        name: name.trim(), category: category.trim(), priority, environmentId: environmentId || null, method: method.trim().toUpperCase(), path: path.trim(),
        expectedStatus: status, ...readRequest(request), authOverride: authOverride || null, enabled,
        steps: null,
        assertions,
      }
      if (method === 'FLOW') {
        let parsedSteps: unknown
        try { parsedSteps = JSON.parse(steps) } catch { throw new Error('业务流程步骤必须是有效 JSON') }
        if (!Array.isArray(parsedSteps) || parsedSteps.length === 0 || parsedSteps.some((step) => !step || typeof step !== 'object' || Array.isArray(step))) throw new Error('业务流程步骤必须是非空对象数组')
        body.steps = parsedSteps
      }
      await api<TestCase>(`/cases/${item.id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      setSavedSignature(signature)
      await onDone(`已保存用例「${name.trim()}」`)
    } catch (reason) { setError(reason instanceof Error ? reason.message : '保存用例失败') }
    finally { setBusy(false) }
  }

  return <div className="case-workbench">
    <WorkbenchHeader title={name.trim() || '编辑测试用例'} subtitle="测试用例 · 请求与校验" status={saveStatus} backLabel="返回测试用例列表" onBack={onClose}>
      <button className="button-quiet" type="button" disabled={dirty || busy || runBusy || !enabled || !!(environmentId && environmentId !== activeEnvironment?.id)}
        title={dirty ? '保存修改后即可执行' : undefined} onClick={onRun}>执行用例</button>
      <button className="button-primary" type="button" disabled={busy} onClick={() => void submit()}>{busy && <LoaderCircle size={14} className="spin" />}保存修改</button>
    </WorkbenchHeader>
    <div className="workbench-meta">
      <label className="form-field"><span>用例名称</span><input value={name} onChange={(event) => setName(event.target.value)} /></label>
      <label className="form-field"><span>用例类型</span><input value={category} onChange={(event) => setCategory(event.target.value)} /></label>
      <EditorEnvironment label="用例环境" value={environmentId} environments={environments} active={activeEnvironment} onChange={setEnvironmentId} />
    </div>
    <div className="workbench-grid">
      <section className="workbench-pane workbench-chain" aria-label="用例请求">
        <header className="workbench-chain-heading"><h2>用例请求 <small>1</small></h2></header>
        <div className="workbench-timeline"><span className="workbench-start">开始</span>
          <div className="workbench-timeline-item"><WorkbenchNode index={0} title={name} method={method} path={path} fields={requestFieldSummary(request, path)} selected /></div>
        </div>
      </section>
      <DetailEditor title={name} method={method} path={path}
        actions={<label className="checkbox-line"><input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />启用此用例</label>}
        request={<>
          {method === 'FLOW' ? <label className="form-field case-json-label"><span>业务流程步骤 JSON</span><textarea className="case-json-editor" value={steps} onChange={(event) => setSteps(event.target.value)} spellCheck={false} /></label> : <>
            <EditorRequestRoute method={method} path={path} onMethod={setMethod} onPath={setPath} />
            <p className="workbench-hint">相对路径使用当前环境的 Base URL；参数支持 <code>{'${变量名}'}</code> 引用</p>
            <FlowStepParameters draft={request} onChange={(patch) => setRequest((current) => ({ ...current, ...patch }))} />
          </>}
          <div className="workbench-settings">
            <label className="form-field"><span>预期状态码</span><input type="number" min="100" max="599" value={expectedStatus} onChange={(event) => setExpectedStatus(event.target.value)} /></label>
            {method !== 'FLOW' && <label className="form-field"><span>认证覆盖</span><select value={authOverride} onChange={(event) => setAuthOverride(event.target.value)}><option value="">跟随当前环境</option><option value="none">不发送认证信息</option></select></label>}
            <EditorPriority value={priority} onChange={setPriority} />
          </div>
          {needsLogin && <p className="workbench-hint"><b>前置条件：已登录。</b> 执行时使用当前环境的令牌，缺少令牌时自动登录。</p>}
          {method !== 'FLOW' && <CaseAssertionsEditor assertions={assertions} onChange={setAssertions} />}
        </>}
        variables={<VariableReferences names={variables} />} definition={<EditorEndpointDefinition endpoint={endpoint} />} />
    </div>
    <WorkbenchSaveBar label="保存修改" status={saveStatus} error={error} saving={busy} onSave={() => void submit()} />
  </div>
}

const ASSERTION_OPERATORS: Record<CaseAssertionType, Array<[string, string]>> = {
  jsonpath: [
    ['eq', '等于 (eq)'],
    ['neq', '不等于 (neq)'],
    ['contains', '包含 (contains)'],
    ['exists', '存在 (exists)'],
    ['not_exists', '不存在 (not_exists)'],
    ['gt', '大于 (gt)'],
    ['gte', '大于等于 (gte)'],
    ['lt', '小于 (lt)'],
    ['lte', '小于等于 (lte)'],
    ['regex', '正则匹配 (regex)'],
    ['type', '类型等于 (type)'],
    ['len_gte', '长度 ≥ (len_gte)'],
  ],
  header: [
    ['eq', '等于 (eq)'],
    ['contains', '包含 (contains)'],
    ['exists', '存在 (exists)'],
    ['regex', '正则匹配 (regex)'],
  ],
  latency_ms: [
    ['lte', '≤ 毫秒'],
    ['lt', '< 毫秒'],
  ],
  schema: [['matches', '匹配 JSON Schema']],
}

function parseAssertionExpected(type: CaseAssertionType, raw: string): unknown {
  if (type === 'latency_ms') return Number(raw) || 0
  if (type === 'schema') {
    try { return JSON.parse(raw) } catch { return raw }
  }
  const trimmed = raw.trim()
  if (trimmed === 'true') return true
  if (trimmed === 'false') return false
  if (trimmed === 'null') return null
  if (trimmed !== '' && !Number.isNaN(Number(trimmed)) && /^-?\d+(\.\d+)?$/.test(trimmed)) return Number(trimmed)
  return raw
}

function CaseAssertionsEditor({ assertions, onChange }: { assertions: CaseAssertion[]; onChange: (next: CaseAssertion[]) => void }) {
  const addAssertion = () => {
    onChange([...assertions, { type: 'jsonpath', target: '$.code', operator: 'eq', expected: 0, description: '' }])
  }
  const updateAt = (index: number, patch: Partial<CaseAssertion>) => {
    onChange(assertions.map((item, i) => (i === index ? { ...item, ...patch } : item)))
  }
  const switchType = (index: number, nextType: CaseAssertionType) => {
    if (nextType === 'latency_ms') {
      updateAt(index, { type: nextType, target: 'durationMs', operator: 'lte', expected: 1500 })
    } else if (nextType === 'header') {
      updateAt(index, { type: nextType, target: 'Content-Type', operator: 'contains', expected: 'application/json' })
    } else if (nextType === 'schema') {
      updateAt(index, { type: nextType, target: '$', operator: 'matches', expected: { type: 'object', required: [] } })
    } else {
      updateAt(index, { type: nextType, target: '$.data', operator: 'exists', expected: '' })
    }
  }
  return (
    <div className="form-field" style={{ marginTop: 12 }}>
      <div className="row row--between" style={{ marginBottom: 6 }}>
        <span><strong>自定义断言规则</strong>（JSONPath / 响应头 / 延迟 / JSON Schema · {assertions.length} 条）</span>
        <button type="button" className="btn btn--sm" onClick={addAssertion}><Plus size={13} />添加断言</button>
      </div>
      {assertions.length ? (
        <div className="stack-2">
          {assertions.map((rule, index) => {
            const ops = ASSERTION_OPERATORS[rule.type] || ASSERTION_OPERATORS.jsonpath
            const needsExpected = !['exists', 'not_exists'].includes(rule.operator)
            const expectedText = typeof rule.expected === 'object' && rule.expected !== null
              ? JSON.stringify(rule.expected)
              : rule.expected == null ? '' : String(rule.expected)
            return (
              <div key={index} className="row" style={{ gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                <select
                  aria-label="断言类型"
                  value={rule.type}
                  onChange={(e) => switchType(index, e.target.value as CaseAssertionType)}
                  style={{ width: 120 }}
                >
                  <option value="jsonpath">JSONPath</option>
                  <option value="header">响应头</option>
                  <option value="latency_ms">响应耗时</option>
                  <option value="schema">JSON Schema</option>
                </select>
                {rule.type !== 'latency_ms' && (
                  <input
                    aria-label="断言目标"
                    className="mono"
                    style={{ flex: 1, minWidth: 130 }}
                    value={rule.target}
                    placeholder={rule.type === 'header' ? 'Content-Type' : '$.data.id'}
                    onChange={(e) => updateAt(index, { target: e.target.value })}
                  />
                )}
                <select
                  aria-label="断言运算符"
                  value={rule.operator}
                  onChange={(e) => updateAt(index, { operator: e.target.value })}
                  style={{ width: 130 }}
                >
                  {ops.map(([val, label]) => <option key={val} value={val}>{label}</option>)}
                </select>
                {needsExpected && (
                  <input
                    aria-label="预期值"
                    className="mono"
                    style={{ flex: 1, minWidth: 130 }}
                    value={expectedText}
                    placeholder={rule.type === 'latency_ms' ? '1500' : rule.type === 'schema' ? '{"type":"object","required":["id"]}' : '预期值'}
                    onChange={(e) => updateAt(index, { expected: parseAssertionExpected(rule.type, e.target.value) })}
                  />
                )}
                <button
                  type="button"
                  className="icon-button small danger-icon"
                  aria-label="删除断言"
                  onClick={() => onChange(assertions.filter((_, i) => i !== index))}
                >
                  <Trash2 size={14} />
                </button>
              </div>
            )
          })}
        </div>
      ) : (
        <span className="small muted">默认校验 HTTP 状态码与接口文档声明的业务码；可按需添加字段、响应头、耗时或 Schema 断言。</span>
      )}
    </div>
  )
}
