import { useEffect, useRef, useState } from 'react'
import { Play, Search } from 'lucide-react'
import { ApiError, api, jsonBody } from './lib/api'
import { canRunInEnvironment, readEnvironmentSession } from './lib/environment'
import { formatDate } from './lib/formatDate'
import { runStatusText } from './lib/reports'
import { MethodPill, PreflightIssueList } from './WorkbenchUI'
import type { AgentRunSelection, AgentTurn, PreflightIssue, RunSummary, TestCase, TestEnvironment, TestSuite } from './types'

type RunProps = {
  cases: TestCase[]; suites: TestSuite[]; environments: TestEnvironment[]; running: boolean
  onManageEnvironments: () => void
}
const stageNames: Record<string, string> = {
  selecting: '待选择', draft: '草稿待验证', ready: '待确认', blocked: '预检未通过', stale: '计划已失效',
  approved: '已确认', queued: '排队中', running: '执行中', completed: '已完成', interrupted: '待核对', cancelled: '已取消', error: '执行异常',
}
type Summary = {
  id: string; state: string; version: number; goal: string; updatedAt: string; approvedAt: string | null
  batchId: string | null; runId: string | null; attempt?: number; result?: string
}
type Step = {
  method: string; path: string; name: string; expectedStatus: number; businessCodes: (number | string)[]
  inputs: string[]; outputs: string[]; write: boolean
  recovery?: { policy: string; maxAttempts: number; httpStatuses: number[]; businessCodes: number[]; remediation: string }
}
type Plan = {
  name: string; environmentId: string; environmentName: string; target: string; authType: string
  cases: { id: string; name: string; flow: boolean; steps: Step[] }[]
  excluded: { id: string; name: string; reason: string }[]
  writeCount: number; mayLogin: boolean; tokenRequired: boolean
  automaticRetest?: { enabled: boolean; maxAttemptsPerStep: number; gatewayStatuses: number[]; orderVerificationCodes: number[];
    candidateSelectionCodes: number[]; addItemRejectionCodes: number[]; safeMethods: string[]; writeMethodsRetried: boolean }
}
type Task = Summary & {
  retry?: { parentId: string; parentRunId: string; attempt: number; uncertainCount: number }
  retryScope?: { count: number; uncertainCount: number }
  nextTaskId?: string
  proposal?: AgentTurn['run']; plan?: Plan; run?: RunSummary
  events: { version: number; at: string; message: string }[]
  drafts?: { name: string; status: string }[]
  outcomes?: { name: string; status: string }[]
  recoverySummary?: { total: number; passed: number }
  failure?: { caseName: string; stepIndex?: number; stepName: string; skipped: number; expectedStatus?: number
    actualStatus?: number; actualBusinessCode?: number | string; expectedBusinessCodes?: (number | string)[] }
}
const processing = (task: Task) => ['queued', 'running', 'approved'].includes(task.state)

export function TaskHistory({ onOpen }: { onOpen: (id: string) => void }) {
  const [rows, setRows] = useState<Summary[]>()
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    api<{ items: Summary[] }>('/agent/tasks', { signal: controller.signal }).then(data => setRows(data.items))
      .catch(() => { if (!controller.signal.aborted) setError('无法读取历史，请重新打开。') })
    return () => controller.abort()
  }, [])
  return <section className="task-history" aria-label="任务历史">
    {error || (!rows ? '正在读取任务…' : !rows.length ? '还没有执行或草稿任务。' : rows.map(row =>
      <button type="button" key={row.id} onClick={() => onOpen(row.id)}>
        <span>{row.state === 'completed' && row.result ? runStatusText[row.result] : stageNames[row.state]}</span>
        <strong>{row.attempt && row.attempt > 1 ? '复测 ' + (row.attempt - 1) + ' · ' : ''}{row.goal}</strong><time>{formatDate(row.updatedAt)}</time>
      </button>))}
  </section>
}

function PlanDetails({ plan }: { plan: Plan }) {
  return <div className="task-scope">
    <strong>{plan.name}</strong>
    <div className="agent-execution-meta"><b>{plan.environmentName}</b><code>{plan.target}</code><span>认证 {plan.authType === 'none' ? '无' : plan.authType}</span></div>
    <p>纳入 {plan.cases.length} 条 · 排除 {plan.excluded.length} 条{plan.cases.length > 1 && ' · 用例之间独立执行'}</p>
    {plan.writeCount > 0 && <p className="task-warning">有 {plan.writeCount} 个步骤可能写入数据，请核对请求和目标环境。</p>}
    {plan.automaticRetest?.enabled && <p>读取请求遇到连接异常、超时或非预期 HTTP {plan.automaticRetest.gatewayStatuses.join(' / ')} 时最多复测 {plan.automaticRetest.maxAttemptsPerStep - 1} 次，仍按原断言判断。写请求遇到网络异常不会自动重发。</p>}
    {plan.mayLogin && <p>需要 Bearer 认证，缺少令牌时会先尝试登录。</p>}
    {plan.tokenRequired && <p>没有唯一的登录接口，请配置环境令牌。</p>}
    <div className="task-cases">
      {plan.cases.map(item => <div key={item.id}>
        <div><b>{item.name}</b> <small>{item.flow ? '串联流程 · 前置失败后跳过后续步骤' : '独立用例'}</small></div>
        {item.steps.map((step, index) => <div className="task-step" key={index}>
          <span>{index + 1}</span><MethodPill method={step.method} />
          <div>{item.flow && <b>{step.name} </b>}<code>{step.path}</code>
            {!!step.inputs.length && <small>读取 {step.inputs.join('、')}</small>}
            {!!step.outputs.length && <small>提取 {step.outputs.join('、')}</small>}
            {step.recovery && <small>失败处理 · {step.recovery.remediation}</small>}
          </div>
          <span>HTTP {step.expectedStatus}{!!step.businessCodes.length && ' · 业务码 ' + step.businessCodes.join(' / ')}</span>
        </div>)}
      </div>)}
      {plan.excluded.map(item => <div key={item.id}>排除 {item.name} · {item.reason}</div>)}
    </div>
  </div>
}

function TaskResult({ task }: { task: Task }) {
  const { run, failure, recoverySummary } = task
  if (!run) return null
  return <section className="agent-execution" data-status={run.status}>
    <div className="agent-run-heading"><strong>{runStatusText[run.status]} · {run.caseTotal} 条用例</strong>
      <a className="agent-report-link" href={'#/agent?report=' + run.id}>查看报告 {run.id}</a></div>
    {processing(task) && <p role="status">已记录 {task.outcomes?.length || 0} / {run.caseTotal} 条用例结果</p>}
    {task.state === 'interrupted' && <p className="task-warning">{task.events.at(-1)?.message}</p>}
    {!processing(task) && task.state !== 'interrupted' && <p>通过 {run.passCount} · 失败 {run.failCount} · 排除 {run.skippedCount}
      {task.drafts && ' · 已入库 ' + task.drafts.filter(item => item.status === 'promoted').length}</p>}
    {recoverySummary && <p>自动恢复 {recoverySummary.total} 个步骤 · 恢复后通过 {recoverySummary.passed} · 仍失败 {recoverySummary.total - recoverySummary.passed}</p>}
    {!!task.outcomes?.length && <details><summary>实际执行明细 · {task.outcomes.length} 条</summary>
      {task.outcomes.map((item, index) => <div className="agent-run-heading" key={index}>
        <span>{index + 1}. {item.name}</span><b>{runStatusText[item.status] || '结果未知'}</b>
      </div>)}
    </details>}
    {failure && <div className="agent-execution-failure"><b>首个失败 · {failure.caseName}</b>
      {failure.stepIndex && <div>步骤 {failure.stepIndex} · {failure.stepName}</div>}
      {failure.actualStatus != null ? <div>实际 HTTP {failure.actualStatus}，预期 {failure.expectedStatus}
        {failure.actualBusinessCode != null && ' · 实际业务码 ' + failure.actualBusinessCode}
        {!!failure.expectedBusinessCodes?.length && '，预期 ' + failure.expectedBusinessCodes.join(' / ')}</div> : <div>没有可核对的 HTTP 状态，请查看原报告。</div>}
      {failure.skipped > 0 && <div>该流程有 {failure.skipped} 个步骤跳过。</div>}
    </div>}
  </section>
}

type PanelProps = RunProps & { taskId: string; onOpen: (id: string) => void; onDataChanged: () => Promise<void>; onReport: (id: string) => void }
export function TaskPanel({ taskId, onOpen, onDataChanged, onReport, ...props }: PanelProps) {
  const path = '/agent/tasks/' + taskId
  const [task, setTask] = useState<Task>()
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState(false)
  const [error, setError] = useState('')
  const [issues, setIssues] = useState<PreflightIssue[]>([])
  const [refresh, setRefresh] = useState(0)
  const [reviewedVersion, setReviewedVersion] = useState<number>()
  const [offline, setOffline] = useState(false)
  const root = useRef<HTMLElement>(null)
  const active = props.environments.find(item => item.isActive)
  const report = useRef(onReport)
  report.current = onReport
  useEffect(() => {
    root.current?.scrollIntoView({ block: 'nearest' })
  }, [task?.version])
  useEffect(() => {
    const controller = new AbortController()
    let timer: number | undefined
    let failures = 0
    async function poll() {
      try {
        const value = await api<Task>(path, {
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]), cache: 'no-store',
        })
        if (value.id !== taskId) throw new Error('任务响应不完整')
        failures = 0
        if (controller.signal.aborted) return
        setTask(value)
        setOffline(false)
        if (value.runId) report.current(value.runId)
        if (processing(value)) timer = window.setTimeout(poll, 1300)
        else if (value.runId) void onDataChanged()
      } catch {
        if (controller.signal.aborted) return
        setOffline(true)
        if (failures < 5) timer = window.setTimeout(poll, 1000 * 2 ** failures++)
      }
    }
    if (!busy) void poll()
    const reconnect = () => setRefresh(value => value + 1)
    window.addEventListener('online', reconnect)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      window.removeEventListener('online', reconnect)
    }
  }, [path, taskId, busy, refresh, onDataChanged])

  async function submit(action: 'plan' | 'approve' | 'cancel' | 'retry', selection?: AgentRunSelection, autoApproveIfReady = false) {
    if (busy || !task) return
    setBusy(true)
    setIssues([])
    setError('')
    try {
      const environmentId = selection?.environmentId || (action === 'plan' ? active?.id : task.plan?.environmentId)
      const runtime = environmentId && readEnvironmentSession(environmentId)
      const body: Record<string, unknown> = { version: task.version }
      if (action !== 'cancel' && runtime) body.sessionRevision = runtime.revision || ''
      if (action === 'plan') {
        body.environmentId = environmentId
        if (selection?.suiteId) body.suiteId = selection.suiteId
        else if (selection) body.caseId = selection.caseIds[0]
      } else if (action === 'approve' && runtime) {
        const secrets = { ...runtime.secretVariables }
        if (runtime.tokenBaseUrl && runtime.tokenBaseUrl !== active?.baseUrl) delete secrets.access_token
        Object.assign(body, { auth: runtime.auth, secretVariables: secrets, settings: { timeoutSec: runtime.timeoutSec } })
      }
      if (action === 'approve' && reviewedVersion === task.version) body.reviewedRetry = true
      let result = await api<Task>(path + '/' + action, { ...jsonBody(body), signal: AbortSignal.timeout(20000) })
      if (!result.id) throw new Error('任务响应不完整')
      if (action === 'retry') {
        onOpen(result.id)
        if (result.batchId) void onDataChanged()
        return
      }
      if (action === 'plan' && autoApproveIfReady && result.state === 'ready' && !result.retry) {
        const approveBody: Record<string, unknown> = { version: result.version }
        if (runtime) {
          approveBody.sessionRevision = runtime.revision || ''
          const secrets = { ...runtime.secretVariables }
          if (runtime.tokenBaseUrl && runtime.tokenBaseUrl !== active?.baseUrl) delete secrets.access_token
          Object.assign(approveBody, { auth: runtime.auth, secretVariables: secrets, settings: { timeoutSec: runtime.timeoutSec } })
        }
        result = await api<Task>(path + '/approve', { ...jsonBody(approveBody), signal: AbortSignal.timeout(20000) })
      }
      setTask(result)
      setEditing(false)
      if (result.runId) {
        report.current(result.runId)
        void onDataChanged()
      }
    } catch (reason) {
      if (reason instanceof ApiError) {
        setError(reason.message)
        const detail = reason.detail as { issues?: PreflightIssue[] } | null
        if (detail?.issues) setIssues(detail.issues)
        void onDataChanged()
      } else {
        setOffline(true)
      }
    } finally { setBusy(false) }
  }

  const locked = busy || props.running || offline
  const selecting = task && !task.runId && task.state !== 'cancelled' && (!task.plan || task.state === 'stale' || editing)
  const canApprove = task && !selecting && ['ready', 'blocked'].includes(task.state)
  const reviewRequired = !!(task?.retry && (task.retry.uncertainCount || task.plan?.writeCount))
  return <section className="task-panel" aria-label="任务详情" ref={root}>
    {offline && <div className="agent-run-heading" role="alert">暂时无法确认任务状态。请先查询原任务。
      <button className="button-secondary" onClick={() => setRefresh(value => value + 1)}>刷新任务</button></div>}
    {!task && !offline && <span>正在获取任务…</span>}
    {task && <>
      <header className="agent-run-heading"><strong>{task.batchId ? '草稿验证' : '已有测试'}{task.runId ? '' : ' · 确认是否执行'}</strong>
        <b aria-live="polite">{stageNames[task.state]}</b></header>
      <div className="agent-execution-meta"><span>{task.goal}</span><code>{task.id}</code></div>
      {task.retry && <div className="task-retry">
        <div className="agent-run-heading">
          <strong>第 {task.retry.attempt - 1} 次复测</strong>
          <button className="button-quiet" disabled={busy} onClick={() => onOpen(task.retry!.parentId)}>上次任务</button>
          <a className="agent-report-link" href={'#/agent?report=' + task.retry.parentRunId}>原报告 {task.retry.parentRunId}</a>
        </div>
        {canApprove && <p>已排除上次通过项。串联用例会从第一步开始执行。</p>}
        {!!task.retry.uncertainCount && <p className="task-warning">上次有 {task.retry.uncertainCount} 条结果未确认，请先核对业务数据。</p>}
      </div>}
      {task.retry && (selecting || task.state === 'cancelled') && <button className="button-secondary" disabled={locked}
        onClick={() => void submit('plan')}>重新生成复测计划</button>}
      {task.state === 'stale' && <p className="task-warning">原计划已失效，请重新选择并生成计划。</p>}
      {selecting && task.proposal && <RunSuggestion {...props} running={locked} proposal={task.proposal} onRun={item => submit('plan', item, true)} />}
      {selecting && !task.retry && task.drafts && <>
        <p>草稿批次 {task.batchId} · 共 {task.drafts.length} 条</p>
        <ul>{task.drafts.map((draft, index) => <li key={index}>{draft.name}</li>)}</ul>
        {active?.baseUrl ? <div className="agent-run-heading"><span>当前环境 · {active.name}</span>
          <button className="button-primary" disabled={locked} onClick={() => void submit('plan')}>生成验证计划</button></div>
          : <button className="button-secondary" onClick={props.onManageEnvironments}>配置运行环境</button>}
      </>}
      {task.plan && (canApprove ? <PlanDetails plan={task.plan} /> : <details><summary>查看计划 v{task.version} · {task.plan.environmentName}</summary><PlanDetails plan={task.plan} /></details>)}
      {error && <p className="agent-notice form-error" role="alert">{error}</p>}
      {!!issues.length && <PreflightIssueList issues={issues} />}
      {task.state === 'blocked' && <button className="button-secondary" onClick={props.onManageEnvironments}>检查环境配置</button>}
      {canApprove && task.batchId && <p>确认后将执行本批草稿，通过项自动加入正式用例库，失败项保留在草稿库。</p>}
      {canApprove && reviewRequired && <label className="task-warning task-review">
        <input type="checkbox" checked={reviewedVersion === task.version} disabled={locked}
          onChange={e => setReviewedVersion(e.target.checked ? task.version : undefined)} />
        <span>我已核对上次报告及业务数据，确认可以从头复测，已考虑重复写入风险。</span>
      </label>}
      {!task.runId && task.state !== 'cancelled' && <div className="task-buttons">
        <button className="button-quiet" disabled={locked} onClick={() => void submit('cancel')}>取消</button>
        {canApprove && !task.retry && <button className="button-secondary" disabled={locked} onClick={() => setEditing(true)}>调整范围</button>}
        {canApprove && <button className="button-primary" disabled={locked || (reviewRequired && reviewedVersion !== task.version)}
          onClick={() => void submit('approve')}>{busy ? '执行中' : task.retry ? '确认复测' : task.batchId ? '确认验证并入库通过项' : '确认执行'}</button>}
      </div>}
      <TaskResult task={task} />
      {task.nextTaskId && <button className="button-secondary" disabled={busy} onClick={() => onOpen(task.nextTaskId!)}>查看复测任务</button>}
      {task.retryScope && <div className="task-retry">
        <div className="agent-run-heading"><strong>可复测 {task.retryScope.count} 条</strong>
          <button className="button-secondary" disabled={locked} onClick={() => void submit('retry')}>
            {task.retryScope.uncertainCount ? '生成核对与复测计划' : '仅复测失败项'}
          </button>
        </div>
        <p>{task.retryScope.uncertainCount > 0 && '含 ' + task.retryScope.uncertainCount + ' 条结果待核对。'}先生成计划，确认后才会执行。原报告保留。</p>
      </div>}
      <details className="task-events"><summary>任务记录 · {task.events.length} 条</summary>
        {task.events.map((item, i) => <div key={i}><time>{formatDate(item.at)}</time><b>v{item.version}</b><span>{item.message}</span></div>)}
      </details>
    </>}
  </section>
}

function RunSuggestion({ proposal, cases, suites, environments, running, onManageEnvironments, onRun }: RunProps & { proposal: NonNullable<AgentTurn['run']>; onRun: (selection: AgentRunSelection) => Promise<void> }) {
  const assets = [
    ...suites.map(({ id, name, caseIds }) => ({ ref: `suite:${id}`, name, caseIds, suiteId: id })),
    ...cases.filter(({ enabled }) => enabled).map(({ id, name }) => ({ ref: `case:${id}`, name, caseIds: [id], suiteId: undefined })),
  ]
  const candidates = assets.filter(({ ref }) => proposal.candidateKeys.includes(ref))
  const envCandidates = environments.filter(({ id }) => proposal.environmentIds.includes(id))
  const [manual, setManual] = useState(candidates.length === 0)
  const [scope, setScope] = useState(candidates.length === 1 ? candidates[0].ref : '')
  const [environmentId, setEnvironmentId] = useState(envCandidates.length === 1 ? envCandidates[0].id : envCandidates.length ? '' : environments.find(item => item.isActive)?.id || '')
  const [search, setSearch] = useState('')
  const [limit, setLimit] = useState(12)
  const environment = environments.find(({ id }) => id === environmentId)
  const selected = assets.find(({ ref }) => ref === scope)
  const byCase = new Map(cases.map((item) => [item.id, item]))
  const runnable = selected && environment ? selected.caseIds.filter((id) => {
    const item = byCase.get(id)
    return item != null && canRunInEnvironment(item, environment.id)
  }) : []
  const options = manual ? assets.filter((item) => item.name.toLowerCase().includes(search.trim().toLowerCase())) : candidates
  const canRun = !!environment?.baseUrl && runnable.length > 0 && !running

  return <div className="agent-run-suggestion">
    <div className="agent-run-heading">
      <strong>{manual ? '选择已有套件或用例' : '可选执行项'}</strong>
      {candidates.length > 0 && <button type="button" className="button-quiet" disabled={running} onClick={() => {
        setManual(!manual); setScope(''); setSearch(''); setLimit(12)
      }}>{manual ? '查看候选' : '手动选择'}</button>}
    </div>
    {manual && <label className="agent-search"><Search size={15} aria-hidden="true" /><input aria-label="搜索套件或用例" value={search}
      placeholder="搜索套件或用例" onChange={(event) => { setSearch(event.target.value); setLimit(12) }} /></label>}
    {options.length ? <div className="agent-options" role="group" aria-label="测试范围">
      {options.slice(0, limit).map((item) => <label className="agent-option" key={item.ref}>
        <input type="radio" name="agent-run-scope" checked={scope === item.ref} disabled={running || !item.caseIds.length}
          onChange={() => setScope(item.ref)} />
        <span>{item.name}</span><small>{item.suiteId ? `套件 · ${item.caseIds.length} 条` : '用例'}</small>
      </label>)}
    </div> : <p className="agent-notice">没有可选的套件或用例。</p>}
    {options.length > limit && <button type="button" className="button-quiet" onClick={() => setLimit(limit + 12)}>显示更多</button>}
    <div className="agent-run-actions">
      <label><span>运行环境</span><select value={environmentId} disabled={running} onChange={(event) => setEnvironmentId(event.target.value)}>
        <option value="">选择运行环境</option>
        {environments.map(({ id, name, isActive }) => <option key={id} value={id}>{name}{isActive ? '（已激活）' : ''}</option>)}
      </select></label>
      {selected && environment && <small>{runnable.length ? `${runnable.length} 条用例将执行` : '该环境下没有可执行用例'}</small>}
      {environment && !environment.baseUrl ?
        <button type="button" className="button-secondary" onClick={onManageEnvironments}>去配置环境</button> :
        <button type="button" className="button-primary" disabled={!canRun} onClick={() => {
          if (canRun && environment && selected) void onRun({ environmentId: environment.id, caseIds: runnable, suiteId: selected.suiteId })
        }}><Play size={14} aria-hidden="true" />{running ? '执行中' : '确认执行'}</button>}
    </div>
  </div>
}
