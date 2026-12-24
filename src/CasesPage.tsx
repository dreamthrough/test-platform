import { useEffect, useMemo, useRef, useState } from 'react'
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
import { formatJson, schemaExample } from './lib/schemaForm'
import type { CaseAssertion, CaseAssertionType, CaseDraft, CasePriority, Endpoint, Schema, TestCase, TestEnvironment } from './types'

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
  const [copiedId, setCopiedId] = useState('')
  const copyCaseId = async (id: string) => {
    try {
      await navigator.clipboard.writeText(id)
      setCopiedId(id)
      window.setTimeout(() => setCopiedId((cur) => (cur === id ? '' : cur)), 1500)
    } catch { /* ignore clipboard errors */ }
  }
  const type = (item: TestCase) => item.method === 'FLOW' || item.steps?.length ? '业务流程用例' : '单接口用例'
  const verify = (item: TestCase) => !item.enabled ? '已停用' : item.verified ? '已验证' : '待验证'
  const matches = cases.filter((item) => (!endpoint || isCaseLinkedToEndpoint(item, endpoint)) && (kind === '全部类型' || type(item) === kind) &&
    [item.id, item.name, item.category, item.method, item.path].join(' ').toLowerCase().includes(query.trim().toLowerCase()) &&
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
        <SearchBox value={query} set={setQuery} placeholder="搜索用例名称、ID 或路径..." label="搜索用例名称、ID 或路径" />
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
            <span className="sub">
              <button
                type="button"
                className="case-id-chip"
                title={`点击复制用例 ID：${item.id}`}
                onClick={(e) => { e.stopPropagation(); void copyCaseId(item.id) }}
              >
                {copiedId === item.id ? '已复制' : `ID ${item.id}`}
              </button>
              {' · '}{item.method} {item.path} · {item.expectedStatus} · {item.environmentId ? environmentNames.get(item.environmentId) || '环境不可用' : '不限环境'}
            </span></td>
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
      const normalizedAssertions = method === 'FLOW' ? [] : assertions.map((rule, idx) => {
        const label = `第 ${idx + 1} 条自定义断言`
        const target = (rule.target || '').trim()
        if (rule.type === 'jsonpath') {
          if (!target) throw new Error(`${label}请填写响应路径，例如 $.data.city`)
          return { ...rule, target }
        }
        if (rule.type === 'header') {
          if (!target) throw new Error(`${label}请填写响应头名称，例如 Content-Type`)
          return { ...rule, target }
        }
        if (rule.type === 'latency_ms') {
          const ms = Number(rule.expected)
          if (!Number.isFinite(ms) || ms <= 0) throw new Error(`${label}请填写大于 0 的响应耗时阈值（毫秒）`)
          return { ...rule, target: 'durationMs', expected: ms }
        }
        if (rule.type === 'schema') {
          let schemaObj = rule.expected
          if (typeof schemaObj === 'string') {
            if (!schemaObj.trim()) throw new Error(`${label}请填写 JSON Schema 对象`)
            try { schemaObj = JSON.parse(schemaObj) } catch { throw new Error(`${label}的 JSON Schema 格式无效`) }
          }
          if (!schemaObj || typeof schemaObj !== 'object' || Array.isArray(schemaObj)) {
            throw new Error(`${label}的 JSON Schema 必须为 JSON 对象`)
          }
          return { ...rule, target: target || '$', expected: schemaObj }
        }
        return rule
      })
      const body: Record<string, unknown> = {
        name: name.trim(), category: category.trim(), priority, environmentId: environmentId || null, method: method.trim().toUpperCase(), path: path.trim(),
        expectedStatus: status, ...readRequest(request), authOverride: authOverride || null, enabled,
        steps: null,
        assertions: normalizedAssertions,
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
    <WorkbenchHeader title={name.trim() || '编辑测试用例'} subtitle="测试用例 · 请求与校验" caseId={item.id} status={saveStatus} backLabel="返回测试用例列表" onBack={onClose}>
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
          {method !== 'FLOW' && (
            <CaseSpecComplianceBar
              name={name}
              category={category}
              expectedStatus={expectedStatus}
              assertions={assertions}
              endpoint={endpoint}
              onFixName={setName}
              onFixAssertions={setAssertions}
            />
          )}
          {method !== 'FLOW' && (
            <CaseAssertionsEditor
              assertions={assertions}
              onChange={setAssertions}
              endpoint={endpoint}
              expectedStatus={expectedStatus}
              requestBodyText={request.body}
            />
          )}
        </>}
        variables={<VariableReferences names={variables} />} definition={<EditorEndpointDefinition endpoint={endpoint} />} />
    </div>
    <WorkbenchSaveBar label="保存修改" status={saveStatus} error={error} saving={busy} onSave={() => void submit()} />
  </div>
}

type ProjectSpecRulesData = {
  rules: Array<[string, string, string]>
  sections: Array<{ title: string; fields: Array<[string, string]> }>
}

function CaseSpecComplianceBar({
  name,
  category,
  expectedStatus,
  assertions,
  endpoint,
  onFixName,
  onFixAssertions,
}: {
  name: string
  category: string
  expectedStatus: string
  assertions: CaseAssertion[]
  endpoint?: Endpoint
  onFixName: (nextName: string) => void
  onFixAssertions: (next: CaseAssertion[]) => void
}) {
  const [spec, setSpec] = useState<ProjectSpecRulesData | null>(null)
  useEffect(() => {
    let active = true
    void api<ProjectSpecRulesData>('/spec-rules')
      .then((data) => { if (active && Array.isArray(data.rules)) setSpec(data) })
      .catch(() => undefined)
    return () => { active = false }
  }, [])

  const responsePaths = useMemo(
    () => extractResponseJsonPointers(endpoint, expectedStatus).map((p) => '$' + p.pointer.replace(/\/(\d+)(?=\/|$)/g, '[$1]').replace(/\//g, '.')),
    [endpoint, expectedStatus],
  )
  const responsePathSet = useMemo(() => new Set(responsePaths), [responsePaths])

  if (!spec) return null

  const requiredRules = spec.rules.filter((r) => r[2] === '必选')
  const requiredText = requiredRules.map((r) => `${r[0]} ${r[1]}`).join('\n')
  const namingFormat = spec.sections
    .flatMap((s) => s.fields || [])
    .find(([label]) => label.includes('命名格式'))?.[1] || ''
  const latencyRuleText = spec.rules.find((r) => r[0].includes('响应时间') || r[1].includes('ms'))?.[1] || ''
  const latencyMatch = latencyRuleText.match(/(\d+)\s*ms/i)
  const latencyLimit = latencyMatch ? Number(latencyMatch[1]) : 800

  type Issue = { level: 'error' | 'warn'; text: string; actionLabel?: string; onFix?: () => void }
  const issues: Issue[] = []

  // 1. Check root path $.field vs $.data.field
  if ((requiredText.includes('$.data.') || requiredText.includes('响应包裹')) && responsePathSet.size > 0) {
    const wrongTargets = assertions
      .map((a, idx) => ({ a, idx }))
      .filter(({ a }) => {
        if (a.type !== 'jsonpath') return false
        const t = (a.target || '').trim()
        return t.startsWith('$.') && !t.startsWith('$.data.') && !responsePathSet.has(t) && responsePathSet.has('$.data.' + t.slice(2))
      })
    if (wrongTargets.length > 0) {
      issues.push({
        level: 'error',
        text: `检测到 ${wrongTargets.length} 条断言误写为根路径（${wrongTargets.map((x) => x.a.target).join('、')}），接口响应字段位于 $.data.* 下`,
        actionLabel: '一键改为 $.data.*',
        onFix: () => {
          onFixAssertions(assertions.map((a) => {
            if (a.type !== 'jsonpath') return a
            const t = (a.target || '').trim()
            if (t.startsWith('$.') && !t.startsWith('$.data.') && !responsePathSet.has(t) && responsePathSet.has('$.data.' + t.slice(2))) {
              return { ...a, target: '$.data.' + t.slice(2) }
            }
            return a
          }))
        },
      })
    }
  }

  // 2. Check $.code assertion when required by spec rules
  const hasCodeAssertion = assertions.some((a) => a.type === 'jsonpath' && ['$.code', '$.errCode', '$.errorCode'].includes((a.target || '').trim()))
  const statusNum = Number(expectedStatus)
  const shouldSuggestCode = (requiredText.includes('业务码') || requiredText.includes('$.code')) && !hasCodeAssertion && (responsePathSet.has('$.code') || !endpoint)
  if (shouldSuggestCode) {
    const inferredCode = category === '正向场景' || (statusNum >= 200 && statusNum < 300) ? 0 : statusNum === 401 ? 20003 : statusNum === 400 ? 10001 : null
    issues.push({
      level: 'warn',
      text: inferredCode !== null
        ? `测试规范要求必选「业务码断言」，建议补充 $.code == ${inferredCode}`
        : '测试规范要求必选「业务码断言」，请按接口文档错误码补充 $.code 断言',
      actionLabel: inferredCode !== null ? `一键添加 $.code == ${inferredCode}` : '添加 $.code 断言',
      onFix: () => {
        onFixAssertions([
          { type: 'jsonpath', target: '$.code', operator: 'eq', expected: inferredCode ?? '' },
          ...assertions,
        ])
      },
    })
  }

  // 3. Check naming format ([模块] ...)
  if (namingFormat.trim().startsWith('[') && name.trim() && !/^\[.+?\]/.test(name.trim())) {
    const tag = endpoint?.tags?.[0] || '接口'
    issues.push({
      level: 'warn',
      text: `命名未按规范带服务/模块前缀（规范：${namingFormat}）`,
      actionLabel: `补齐 [${tag}] 前缀`,
      onFix: () => onFixName(`[${tag}] ${name.trim()}`),
    })
  }

  // 4. Optional latency suggestion
  const hasLatency = assertions.some((a) => a.type === 'latency_ms')

  return (
    <div className={'spec-compliance-box' + (issues.some((i) => i.level === 'error') ? ' has-error' : issues.length ? ' has-warn' : ' is-ok')}>
      <div className="spec-compliance-head">
        <strong>
          {issues.length === 0
            ? `✓ 符合当前项目测试规范（已联动 ${requiredRules.length} 条必选规则）`
            : `测试规范实时校验（发现 ${issues.length} 项待规范）`}
        </strong>
        <div className="spec-compliance-tools">
          {!hasLatency && latencyRuleText && (
            <button
              type="button"
              className="button-quiet"
              onClick={() => onFixAssertions([...assertions, { type: 'latency_ms', target: 'durationMs', operator: 'lte', expected: latencyLimit }])}
            >
              + 耗时 ≤ {latencyLimit}ms
            </button>
          )}
          <a className="btn--link small" href="#/spec">查看规范</a>
        </div>
      </div>
      {issues.length > 0 && (
        <ul className="spec-compliance-list">
          {issues.map((issue, idx) => (
            <li key={idx} className={'is-' + issue.level}>
              <span>{issue.text}</span>
              {issue.actionLabel && issue.onFix && (
                <button type="button" className="flow-var-chip" onClick={issue.onFix}>{issue.actionLabel}</button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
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
  if (type === 'latency_ms') {
    if (!raw.trim()) return ''
    const num = Number(raw)
    return Number.isNaN(num) ? raw : num
  }
  if (type === 'schema') {
    if (!raw.trim()) return ''
    try { return JSON.parse(raw) } catch { return raw }
  }
  const trimmed = raw.trim()
  if (trimmed === 'true') return true
  if (trimmed === 'false') return false
  if (trimmed === 'null') return null
  if (trimmed !== '' && !Number.isNaN(Number(trimmed)) && /^-?\d+(\.\d+)?$/.test(trimmed)) return Number(trimmed)
  return raw
}

function resolveResponseJsonContent(endpoint?: Endpoint, expectedStatus?: string) {
  if (!endpoint?.responses) return undefined
  const response =
    (expectedStatus && endpoint.responses[expectedStatus]) ||
    endpoint.responses['200'] ||
    endpoint.responses['201'] ||
    Object.entries(endpoint.responses).find(([code]) => /^2\d\d$/.test(code))?.[1]
  const content = response?.content
  return content?.['application/json'] || (content ? Object.values(content)[0] : undefined)
}

function extractResponseExample(endpoint?: Endpoint, expectedStatus?: string): string | null {
  const jsonContent = resolveResponseJsonContent(endpoint, expectedStatus)
  if (!jsonContent) return null
  if (jsonContent.example !== undefined) return formatJson(jsonContent.example)
  if (jsonContent.examples) {
    const first = Object.values(jsonContent.examples).find((item) => item?.value !== undefined)
    if (first?.value !== undefined) return formatJson(first.value)
  }
  if (jsonContent.schema) {
    const sample = schemaExample(jsonContent.schema)
    if (sample !== undefined) return formatJson(sample)
  }
  return null
}

function extractResponseJsonPaths(endpoint?: Endpoint, expectedStatus?: string): Array<{ path: string; description?: string; type?: string }> {
  const jsonContent = resolveResponseJsonContent(endpoint, expectedStatus)
  const rootSchema = jsonContent?.schema
  if (!rootSchema) return []

  const results: Array<{ path: string; description?: string; type?: string }> = []
  const seen = new Set<string>()
  const visit = (schema: Schema | undefined, prefix: string, depth: number) => {
    if (!schema || depth > 4 || results.length >= 24) return
    const branches = [...(schema.allOf || []), ...(schema.anyOf || []), ...(schema.oneOf || [])]
    for (const branch of branches) {
      if (branch && branch.type !== 'null') visit(branch, prefix, depth)
    }
    if (schema.properties) {
      for (const [key, prop] of Object.entries(schema.properties)) {
        if (!prop || results.length >= 24) continue
        const path = `${prefix}.${key}`
        const hasNested = !!(
          prop.properties ||
          prop.items?.properties ||
          prop.anyOf?.some((b) => b?.properties || b?.items?.properties) ||
          prop.oneOf?.some((b) => b?.properties || b?.items?.properties) ||
          prop.allOf?.some((b) => b?.properties || b?.items?.properties)
        )
        if (hasNested) {
          visit(prop, path, depth + 1)
        } else if (!seen.has(path)) {
          seen.add(path)
          results.push({ path, description: prop.description || prop.title, type: prop.type })
        }
      }
    } else if (schema.items && prefix !== '$') {
      visit(schema.items, `${prefix}[0]`, depth + 1)
    }
  }
  visit(rootSchema, '$', 0)
  return results
}

export function extractResponseJsonPointers(endpoint?: Endpoint, expectedStatus?: string): Array<{ varName: string; pointer: string; field: string }> {
  const jsonContent = resolveResponseJsonContent(endpoint, expectedStatus)
  const paths: Array<{ varName: string; pointer: string; field: string }> = []
  const seen = new Set<string>()
  const push = (tokens: string[], field: string) => {
    const pointer = '/' + tokens.map((t) => t.replace(/~/g, '~0').replace(/\//g, '~1')).join('/')
    if (seen.has(pointer) || paths.length >= 24) return
    seen.add(pointer)
    const cleanVar = field.replace(/[^A-Za-z0-9_]/g, '') || 'value'
    paths.push({ varName: cleanVar, pointer, field })
  }
  const walkSchema = (schema: Schema | undefined, tokens: string[], depth: number) => {
    if (!schema || depth > 4 || paths.length >= 24) return
    const variant = (schema.anyOf || schema.oneOf)?.find((item) => item && item.type !== 'null')
    const cur = variant ? { ...schema, ...variant } : schema
    if (cur.properties) {
      for (const [key, prop] of Object.entries(cur.properties)) {
        const nextTokens = [...tokens, key]
        const propVar = (prop?.anyOf || prop?.oneOf)?.find((item) => item && item.type !== 'null')
        const resolved = propVar ? { ...prop, ...propVar } : prop
        if (resolved?.properties) {
          walkSchema(resolved, nextTokens, depth + 1)
        } else if (resolved?.type === 'array' && resolved.items) {
          walkSchema(resolved.items, [...nextTokens, '0'], depth + 1)
        } else {
          push(nextTokens, key)
        }
      }
    } else if (cur.type === 'array' && cur.items) {
      walkSchema(cur.items, [...tokens, '0'], depth + 1)
    }
  }
  if (jsonContent?.schema) walkSchema(jsonContent.schema, [], 0)
  return paths
}

export function CaseAssertionsEditor({
  assertions,
  onChange,
  endpoint,
  expectedStatus,
  requestBodyText,
}: {
  assertions: CaseAssertion[]
  onChange: (next: CaseAssertion[]) => void
  endpoint?: Endpoint
  expectedStatus?: string
  requestBodyText?: string
}) {
  const listRef = useRef<HTMLDivElement>(null)
  const [showResponseSample, setShowResponseSample] = useState(false)
  const responsePaths = extractResponseJsonPaths(endpoint, expectedStatus)
  const responseSample = extractResponseExample(endpoint, expectedStatus)
  const responsePathSet = new Set(responsePaths.map((p) => p.path))
  const sampleJsonPath = responsePaths.find((p) => p.path.startsWith('$.data.'))?.path || responsePaths[0]?.path || '$.data.id'
  let parsedBody: Record<string, unknown> | null = null
  if (requestBodyText?.trim()) {
    try {
      const candidate = JSON.parse(requestBodyText)
      if (candidate && typeof candidate === 'object' && !Array.isArray(candidate)) {
        parsedBody = candidate as Record<string, unknown>
      }
    } catch {
      parsedBody = null
    }
  }

  const addAssertion = (preset?: Partial<CaseAssertion>) => {
    const emptyIdx = preset
      ? assertions.findIndex((item) => item.type === (preset.type || 'jsonpath') && !String(item.target || '').trim())
      : -1
    if (preset && emptyIdx >= 0) {
      onChange(assertions.map((item, i) => (i === emptyIdx ? { ...item, ...preset } : item)))
      return
    }
    onChange([...assertions, { type: 'jsonpath', target: '', operator: 'eq', expected: '', description: '', ...preset }])
    window.requestAnimationFrame(() => {
      const lastRow = listRef.current?.lastElementChild as HTMLElement | null
      lastRow?.scrollIntoView({ behavior: 'smooth', block: 'center' })
      lastRow?.querySelector<HTMLInputElement>('input')?.focus({ preventScroll: true })
    })
  }
  const updateAt = (index: number, patch: Partial<CaseAssertion>) => {
    onChange(assertions.map((item, i) => (i === index ? { ...item, ...patch } : item)))
  }
  const switchType = (index: number, nextType: CaseAssertionType) => {
    if (nextType === 'latency_ms') {
      updateAt(index, { type: nextType, target: 'durationMs', operator: 'lte', expected: '' })
    } else if (nextType === 'header') {
      updateAt(index, { type: nextType, target: '', operator: 'contains', expected: '' })
    } else if (nextType === 'schema') {
      updateAt(index, { type: nextType, target: '', operator: 'matches', expected: '' })
    } else {
      updateAt(index, { type: nextType, target: '', operator: 'eq', expected: '' })
    }
  }
  return (
    <div className="assertion-editor">
      <div className="assertion-editor__head">
        <span className="assertion-editor__title">自定义断言规则（{assertions.length} 条 · 针对接口响应体）</span>
        <div className="row" style={{ gap: 6 }}>
          {responseSample && (
            <button
              type="button"
              className="btn btn--sm"
              aria-expanded={showResponseSample}
              onClick={() => setShowResponseSample((v) => !v)}
            >
              {showResponseSample ? '收起响应结构' : '查看响应结构'}
            </button>
          )}
          <button type="button" className="btn btn--sm" onClick={() => addAssertion()}><Plus size={13} />添加断言</button>
        </div>
      </div>
      {showResponseSample && responseSample && (
        <div className="assertion-response-sample">
          <div className="assertion-response-sample__label">接口预期响应结构参考（JSONPath 需按此层级编写，而非上方请求体 Body）：</div>
          <pre>{responseSample}</pre>
        </div>
      )}
      {responsePaths.length > 0 && (
        <div className="assertion-path-chips" aria-label="可断言的响应字段路径">
          <span className="assertion-path-chips__label">响应路径参考（点击填入断言）：</span>
          {responsePaths.map(({ path, description }) => {
            const leaf = path.split('.').pop() || ''
            const bodyVal = parsedBody && Object.hasOwn(parsedBody, leaf) ? parsedBody[leaf] : undefined
            return (
              <button
                key={path}
                type="button"
                className="assertion-path-chip"
                title={description ? `${path} · ${description}` : path}
                onClick={() => addAssertion({
                  type: 'jsonpath',
                  target: path,
                  operator: bodyVal !== undefined ? 'eq' : 'exists',
                  expected: bodyVal !== undefined ? bodyVal : '',
                })}
              >
                <code>{path}</code>
              </button>
            )
          })}
        </div>
      )}
      {assertions.length ? (
        <div className="assertion-list" ref={listRef}>
          {assertions.map((rule, index) => {
            const ops = ASSERTION_OPERATORS[rule.type] || ASSERTION_OPERATORS.jsonpath
            const needsExpected = !['exists', 'not_exists'].includes(rule.operator)
            const expectedText = typeof rule.expected === 'object' && rule.expected !== null
              ? JSON.stringify(rule.expected)
              : rule.expected == null ? '' : String(rule.expected)
            const target = (rule.target || '').trim()
            const targetPlaceholder =
              rule.type === 'header' ? '例如：Content-Type'
              : rule.type === 'schema' ? '例如：$ 或 $.data（留空默认 $）'
              : `例如：${sampleJsonPath}`
            const expectedPlaceholder =
              rule.type === 'latency_ms' ? '例如：1500（毫秒）'
              : rule.type === 'header' ? '例如：application/json'
              : rule.type === 'schema' ? '例如：{"type":"object","required":["id"]}'
              : '例如：预期值'
            const suggestedPath =
              rule.type === 'jsonpath' &&
              responsePaths.length > 0 &&
              target.startsWith('$.') &&
              !target.includes('.', 2) &&
              !responsePathSet.has(target) &&
              responsePathSet.has(`$.data.${target.slice(2)}`)
                ? `$.data.${target.slice(2)}`
                : null
            const leafKey = rule.type === 'jsonpath' && target.startsWith('$.') ? target.split('.').pop() || '' : ''
            const bodyMismatch =
              rule.type === 'jsonpath' &&
              rule.operator === 'eq' &&
              expectedText !== '' &&
              parsedBody &&
              leafKey &&
              Object.hasOwn(parsedBody, leafKey) &&
              parsedBody[leafKey] !== null &&
              typeof parsedBody[leafKey] !== 'object' &&
              String(parsedBody[leafKey]) !== String(rule.expected ?? '')
                ? { key: leafKey, value: parsedBody[leafKey] }
                : null
            return (
              <div key={index} className="assertion-row-wrap">
                <div className="assertion-row">
                  <select
                    aria-label="断言类型"
                    className="assertion-row__type"
                    value={rule.type}
                    onChange={(e) => switchType(index, e.target.value as CaseAssertionType)}
                  >
                    <option value="jsonpath">JSONPath</option>
                    <option value="header">响应头</option>
                    <option value="latency_ms">响应耗时</option>
                    <option value="schema">JSON Schema</option>
                  </select>
                  {rule.type !== 'latency_ms' && (
                    <input
                      aria-label="断言目标"
                      className="assertion-row__target"
                      value={rule.target}
                      placeholder={targetPlaceholder}
                      onChange={(e) => updateAt(index, { target: e.target.value })}
                    />
                  )}
                  <select
                    aria-label="断言运算符"
                    className="assertion-row__op"
                    value={rule.operator}
                    onChange={(e) => updateAt(index, { operator: e.target.value })}
                  >
                    {ops.map(([val, label]) => <option key={val} value={val}>{label}</option>)}
                  </select>
                  {needsExpected && (
                    <input
                      aria-label="预期值"
                      className="assertion-row__expected"
                      value={expectedText}
                      placeholder={expectedPlaceholder}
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
                {suggestedPath && (
                  <div className="assertion-row-hint is-warn">
                    <span>接口响应中不存在 <code>{target}</code>，对应字段路径为 <code>{suggestedPath}</code></span>
                    <button type="button" className="btn--link small" onClick={() => updateAt(index, { target: suggestedPath })}>
                      一键改为 {suggestedPath}
                    </button>
                  </div>
                )}
                {bodyMismatch && (
                  <div className="assertion-row-hint">
                    <span>提示：当前请求体 Body 中 <code>{bodyMismatch.key}</code> 为 <code>{String(bodyMismatch.value)}</code>，与断言预期值 <code>{expectedText}</code> 不一致</span>
                    <button type="button" className="btn--link small" onClick={() => updateAt(index, { expected: bodyMismatch.value })}>
                      同步为 {String(bodyMismatch.value)}
                    </button>
                  </div>
                )}
              </div>
            )
          })}
        </div>
      ) : (
        <p className="assertion-editor__hint">默认校验 HTTP 状态码与接口文档声明的业务码；自定义断言针对接口响应内容（通常字段在 <code>$.data.*</code> 下），可直接点击上方响应路径添加。</p>
      )}
    </div>
  )
}
