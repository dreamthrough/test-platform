import { AttachmentButtons, AttachmentPreview, useAgentAttachment } from './AgentAttachments'
import { createPortal } from 'react-dom'
import { Frame } from './reference/Layout'
import { AgentDrawer, AgentEntry, AgentWelcome } from './AgentDock'
import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertCircle, ArrowRight, BookmarkPlus, BookMarked, Check, CheckCircle2, Clock3, LoaderCircle, Paperclip, Plug, Sparkles, Trash2, Wrench } from 'lucide-react'
import { clearReceipt, openTaskId, pendingReceipt, rememberTask, startSubmission } from './lib/agentSubmission'
import { api, ApiError, jsonBody } from './lib/api'
import { connectionLabel, readAiConnection } from './lib/ai'
import { TaskPanel, TaskHistory } from './AgentTasks'
import { formatDate } from './lib/formatDate'
import { isRunPending, runStatusText } from './lib/reports'
import { PreflightIssueList } from './WorkbenchUI'
import type { AgentExecution, AgentPendingToolCall, AgentToolTraceItem, AgentTurn, ProjectMemoryItem, RunSummary, TestCase, TestEnvironment, TestSuite } from './types'
import './agent-workbench.css'

const MAX_GOAL = 2000

type Reply = Pick<AgentTurn, 'answer' | 'reportIds' | 'memorySuggestion' | 'toolTrace' | 'pendingToolCalls' | 'taskId' | 'caseCreation'>
type RunProps = {
  cases: TestCase[]; suites: TestSuite[]; environments: TestEnvironment[]; running: boolean
  onManageEnvironments: () => void
}
type Props = RunProps & {
  entry: HTMLDivElement | null
  fullPage: boolean
  location: object
  analyzeReportId?: string | null
  onConsumeAnalyzeReport?: () => void
  runs?: RunSummary[]
  goal: string; onGoal: (value: string) => void; ready: boolean
  turns: AgentTurn[]; onTurn: (turn: AgentTurn) => void; onClear: () => void; onConfigure: () => void
  onRetryStatus: (turnId: string) => void
  onDataChanged: () => Promise<void>
}

export function AgentWorkbench({ entry, fullPage, location, analyzeReportId, onConsumeAnalyzeReport, runs = [], goal, onGoal, turns, onTurn, onClear, ready, onConfigure, onRetryStatus, onDataChanged, ...runProps }: Props) {
  const [taskId, setTaskId] = useState(() => openTaskId() ?? turns[turns.length - 1]?.taskId)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [memoryOpen, setMemoryOpen] = useState(false)
  const [memories, setMemories] = useState<ProjectMemoryItem[]>([])
  const [memoryBusy, setMemoryBusy] = useState(false)
  const [memoryError, setMemoryError] = useState('')
  const [memoryDraft, setMemoryDraft] = useState('')
  const [savedSuggestions, setSavedSuggestions] = useState<Record<string, boolean>>({})
  const [toolCallStates, setToolCallStates] = useState<Record<string, 'applied' | 'skipped' | 'applying' | string>>({})
  const [taskRuns, setTaskRuns] = useState<Record<string, string>>({})
  const submission = useRef(pendingReceipt())
  const [recovering, setRecovering] = useState(!!submission.current)
  const [lookup, setLookup] = useState(0)
  const [receiptMessage, setReceiptMessage] = useState('')
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [visited, setVisited] = useState(fullPage)
  const visible = fullPage || drawerOpen
  const open = () => { setVisited(true); setDrawerOpen(true) }
  useEffect(() => { setDrawerOpen(false) }, [location])
  const connection = visible ? readAiConnection() : null

  const refreshMemories = useCallback(async () => {
    try {
      const res = await api<{ items: ProjectMemoryItem[] }>('/ai/memories')
      setMemories(res.items || [])
    } catch {
      // Keep existing memory state if fetch fails transiently.
    }
  }, [])

  useEffect(() => {
    if (visible && ready) void refreshMemories()
  }, [visible, ready, refreshMemories])

  const saveMemoryNote = async (content: string, turnId?: string) => {
    const trimmed = content.trim()
    if (!trimmed || memoryBusy) return
    setMemoryBusy(true)
    setMemoryError('')
    try {
      await api<{ item: ProjectMemoryItem | null; message: string }>('/ai/memories', jsonBody({ content: trimmed }))
      if (turnId) {
        setSavedSuggestions((prev) => ({ ...prev, [turnId]: true }))
      } else {
        setMemoryDraft('')
      }
      await refreshMemories()
    } catch (reason) {
      setMemoryError(reason instanceof Error ? reason.message : '保存记忆失败')
    } finally {
      setMemoryBusy(false)
    }
  }

  const removeMemory = async (id: string) => {
    if (memoryBusy) return
    setMemoryBusy(true)
    setMemoryError('')
    try {
      await api(`/ai/memories/${encodeURIComponent(id)}`, { method: 'DELETE' })
      await refreshMemories()
    } catch (reason) {
      setMemoryError(reason instanceof Error ? reason.message : '删除记忆失败')
    } finally {
      setMemoryBusy(false)
    }
  }
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const [pendingPrompt, setPendingPrompt] = useState('')
  const [supervisorMode, setSupervisorMode] = useState<boolean>(() => {
    try {
      const saved = localStorage.getItem('api-test-agent:supervisor-mode')
      return saved === null ? true : saved !== '0'
    } catch {
      return true
    }
  })
  const toggleSupervisorMode = () => {
    setSupervisorMode((prev) => {
      const next = !prev
      try { localStorage.setItem('api-test-agent:supervisor-mode', next ? '1' : '0') } catch {}
      return next
    })
  }
  const upload = useAgentAttachment(pending, () => setError(''))
  const {payload:attachment, locked} = upload
  const submittedInput = useRef<{ prompt: string; file: typeof upload.item } | null>(null)
  const composerInput = useRef({ goal, upload })
  composerInput.current = { goal, upload }
  const composer = useRef<HTMLTextAreaElement>(null)
  const threadEnd = useRef<HTMLDivElement>(null)
  const request = useRef<AbortController | null>(null)
  const lastAutoAnalyzedRef = useRef<string | null>(null)
  const hasActiveTask = turns.some(({ execution }) => execution?.state === 'starting' ||
    execution?.state === 'submitted' && !execution.loadFailed && isRunPending(execution.summary.status))
  const canSend = ready && !locked && !upload.invalid && (!!goal.trim() || !!attachment) && goal.length <= MAX_GOAL

  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => { rememberTask(taskId) }, [taskId])
  useEffect(() => {
    const receipt = submission.current
    if (!receipt || !recovering || pending || !visible) return
    const controller = new AbortController()
    let timer: number | undefined
    let tries = 0
    const active = () => !controller.signal.aborted && submission.current === receipt && !request.current
    async function findTask() {
      if (!receipt || !active()) return
      try {
        const result = await api<{ taskId: string | null }>('/agent/tasks/by-request/' + receipt.requestId, {
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]), cache: 'no-store',
        })
        if (!active()) return
        if (result.taskId) {
          const original = submittedInput.current
          const current = composerInput.current
          if (original && current.goal.trim() === original.prompt && original.file === current.upload.item && !current.upload.reading) {
            onGoal('')
            current.upload.clear()
          }
          submittedInput.current = null
          rememberTask(result.taskId)
          setTaskId(result.taskId)
          setHistoryOpen(false)
          submission.current = undefined
          clearReceipt()
          setRecovering(false)
          setReceiptMessage('已找回上次提交的任务，无需重新发送。')
          setError('')
          void onDataChanged()
          return
        }
        setReceiptMessage('尚未查到任务。可再次查询，或用相同内容和附件重试。')
      } catch {
        if (!active()) return
        setReceiptMessage('暂时无法查询上次提交，请在联网后再次查询。')
      }
      if (tries < 4) timer = window.setTimeout(findTask, 1000 * 2 ** tries++)
    }
    const online = () => setLookup(n => n + 1)
    window.addEventListener('online', online)
    void findTask()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      window.removeEventListener('online', online)
    }
  }, [recovering, pending, ready, visible, lookup, onDataChanged, onGoal])

  useEffect(() => {
    if (visible && (pending || turns.length)) threadEnd.current?.scrollIntoView({ block: 'nearest' })
  }, [visible, pending, turns.length])

  useEffect(() => {
    if (!analyzeReportId) {
      lastAutoAnalyzedRef.current = null
      return
    }
    if (!fullPage || !ready || request.current || lastAutoAnalyzedRef.current === analyzeReportId) return
    lastAutoAnalyzedRef.current = analyzeReportId
    const targetRun = runs.find((item) => item.id === analyzeReportId)
    const prompt = targetRun && targetRun.status === 'passed' && !targetRun.failCount
      ? `分析报告 ${analyzeReportId} 的执行结果与优化建议`
      : `分析报告 ${analyzeReportId} 的失败原因并给出修复建议`
    onConsumeAnalyzeReport?.()
    void send(prompt)
  }, [analyzeReportId, fullPage, ready, runs, onConsumeAnalyzeReport])

  async function sendSupervisor(overridePrompt?: string, confirmOverride = false) {
    const isAuto = typeof overridePrompt === 'string'
    const prompt = (isAuto ? overridePrompt : goal).trim()
    if (!prompt || !ready || request.current) return
    const controller = new AbortController()
    request.current = controller
    setError('')
    setPendingPrompt(prompt)
    setPending(true)
    try {
      const activeEnvironment = runProps.environments.find(({ isActive }) => isActive)
      const res = await api<{
        status?: string
        reply: string
        reportIds?: string[]
        pendingToolCalls?: AgentPendingToolCall[]
        graphTrace?: { node: string; status: string; durationMs: number; summary: string }[]
      }>('/agent/supervisor', {
        ...jsonBody({ goal: prompt, confirm: confirmOverride, environmentId: activeEnvironment?.id }),
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(180000)]),
      })
      if (controller.signal.aborted) return
      const trace: AgentToolTraceItem[] = (res.graphTrace || []).map((t) => ({
        tool: t.node,
        ok: t.status !== 'error' && t.status !== 'blocked' && t.status !== 'fail',
        summary: `${t.summary} (${t.durationMs}ms)`,
      }))
      const normalizedCalls = (res.pendingToolCalls || []).map((c, idx) => ({
        ...c,
        id: c.id || `sup-${Date.now()}-${idx}`,
      }))
      onTurn({
        id: crypto.randomUUID(),
        prompt: confirmOverride ? `确认执行：${prompt}` : prompt,
        answer: res.reply,
        reportIds: res.reportIds,
        toolTrace: trace,
        pendingToolCalls: normalizedCalls.length ? normalizedCalls : undefined,
        confirmPrompt: res.status === 'confirmation_required' ? prompt : undefined,
      })
      if (!isAuto) updateGoal('')
      setHistoryOpen(false)
      if (res.reportIds?.length) void onDataChanged()
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : 'Supervisor 路由执行失败')
    } finally {
      if (request.current === controller) request.current = null
      setPending(false)
      setPendingPrompt('')
    }
  }

  async function dispatchMessage(overridePrompt?: string) {
    const isAuto = typeof overridePrompt === 'string'
    const hasAttachment = !isAuto && !!attachment
    if (supervisorMode && !hasAttachment) {
      await sendSupervisor(overridePrompt)
      return
    }
    await send(overridePrompt)
  }

  async function send(overridePrompt?: string) {
    const isAuto = typeof overridePrompt === 'string'
    const prompt = (isAuto ? overridePrompt : goal).trim()
    if ((!isAuto && !canSend) || (isAuto && (!ready || !prompt)) || request.current) return
    const controller = new AbortController()
    request.current = controller
    const usedAttachment = isAuto ? undefined : attachment
    const displayedPrompt = prompt || '查看附件'
    const history = turns.slice(-5).flatMap((turn) => {
      const run = turn.execution?.state === 'submitted' ? turn.execution.summary : undefined
      const taskRun = turn.taskId && taskRuns[turn.taskId]
      const runContext = taskRun ? '（关联报告 ID ' + taskRun + '）' : run ? `\n（本轮发起的测试：报告 ID ${run.id}，${runStatusText[run.status]}。）` : ''
      return [
        { role: 'user', text: turn.attachment ? `${turn.prompt}（附件：${turn.attachment}）` : turn.prompt },
        { role: 'assistant', text: turn.answer.slice(0, 4000 - runContext.length) + runContext },
      ]
    })
    setError('')
    setPendingPrompt(displayedPrompt)
    setPending(true)
    try {
      const activeEnvironment = runProps.environments.find(({ isActive }) => isActive)
      setReceiptMessage('')
      const input = { goal: prompt, history, attachment: usedAttachment, environmentId: activeEnvironment?.id }
      submittedInput.current = isAuto ? null : { prompt, file: upload.item }
      submission.current = await startSubmission([prompt, usedAttachment, input.environmentId], submission.current)
      if (controller.signal.aborted) return
      const { answer, reportIds, memorySuggestion, toolTrace, pendingToolCalls, taskId: nextId, caseCreation } = await api<Reply>('/ai/chat', {
        ...jsonBody({ ...input, llm: readAiConnection(), requestId: submission.current.requestId }),
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(180000)]),
      })
      if (controller.signal.aborted) return
      if (typeof answer !== 'string') throw new Error('提交响应不完整')
      submittedInput.current = null
      rememberTask(nextId)
      submission.current = undefined
      clearReceipt()
      setRecovering(false)
      onTurn({ id: crypto.randomUUID(), prompt: displayedPrompt, attachment: usedAttachment?.name, answer, reportIds,
        memorySuggestion, toolTrace, pendingToolCalls, taskId: nextId, caseCreation })
      setTaskId(nextId)
      setHistoryOpen(false)
      if (caseCreation) void onDataChanged()
      if (answer.startsWith('已记住：') || answer.startsWith('已删除')) void refreshMemories()
      if (!isAuto) {
        onGoal('')
        upload.clear()
      }
      requestAnimationFrame(() => {
        if (composer.current?.getClientRects().length) composer.current.focus({ preventScroll: true })
      })
    } catch (reason) {
      if (controller.signal.aborted) return
      if (reason instanceof ApiError && reason.status && reason.status < 500) {
        submittedInput.current = null
        submission.current = undefined
        clearReceipt()
        setRecovering(false)
        setError(reason.message)
      } else if (submission.current) {
        setRecovering(true)
        setReceiptMessage('未能确认提交结果，正在查询原任务…')
        if (reason instanceof ApiError) setError(reason.message)
      } else setError('暂时无法提交，请重试。')
    } finally {
      request.current = null
      if (!controller.signal.aborted) {
        setPending(false)
        setPendingPrompt('')
      }
    }
  }

  const updateGoal = (value: string) => { onGoal(value); setError('') }
  const conversation = <section className="agent-workbench" aria-label="项目对话">
    <div className="agent-conversation-head">
      {fullPage && <h2><Sparkles size={17} aria-hidden="true" />项目对话</h2>}
      <div className="agent-conversation-actions">
        <button type="button" className="button-quiet" aria-expanded={memoryOpen} onClick={() => { const next = !memoryOpen; setMemoryOpen(next); if (next) void refreshMemories() }}>
          <BookMarked size={14} aria-hidden="true" />项目记忆{memories.length > 0 ? ` (${memories.length})` : ''}
        </button>
        <button type="button" className="button-quiet" aria-expanded={historyOpen} onClick={() => setHistoryOpen(!historyOpen)}>任务历史</button>
        {turns.length > 0 && <button type="button" className="button-quiet" disabled={locked || hasActiveTask} onClick={() => { onClear(); setTaskId(undefined); setTaskRuns({}); setReceiptMessage(''); setRecovering(false); clearReceipt(); submission.current = undefined }}>清空对话</button>}
        <button type="button" className={`agent-connection${connection ? ' connected' : ''}`} onClick={onConfigure} disabled={locked}>
          <Plug size={15} aria-hidden="true" /><span>{connection ? connectionLabel(connection) : '接入 AI'}</span><ArrowRight size={13} aria-hidden="true" />
        </button>
      </div>
    </div>

    {memoryOpen && <section className="agent-memory-panel" aria-label="项目记忆管理">
      <div className="agent-memory-head">
        <div>
          <strong>项目记忆（{memories.length}）</strong>
          <small>这里记录的接口约定与排错经验会自动注入「生成测试用例」与「测试 Agent 分析」。</small>
        </div>
      </div>
      <div className="agent-memory-add">
        <input
          type="text"
          value={memoryDraft}
          onChange={(e) => { setMemoryDraft(e.target.value); setMemoryError('') }}
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); void saveMemoryNote(memoryDraft) } }}
          placeholder="记录一条测试规范或排错经验（不含真实密钥），例如：响应业务字段位于 $.data.* 下…"
          maxLength={500}
          disabled={memoryBusy}
        />
        <button type="button" className="button-secondary" disabled={memoryBusy || !memoryDraft.trim()} onClick={() => void saveMemoryNote(memoryDraft)}>
          <BookmarkPlus size={14} aria-hidden="true" />存入记忆
        </button>
      </div>
      {memoryError && <p className="agent-notice form-error" role="alert">{memoryError}</p>}
      {memories.length > 0 ? <ul className="agent-memory-list">
        {memories.map((item) => <li key={item.id} className="agent-memory-item">
          <div className="agent-memory-text">
            <span>{item.text}</span>
            {item.updatedAt && <small>{formatDate(item.updatedAt)}</small>}
          </div>
          <button type="button" className="icon-button small danger-icon" aria-label="删除记忆" title="删除记忆" disabled={memoryBusy} onClick={() => void removeMemory(item.id)}>
            <Trash2 size={13} aria-hidden="true" />
          </button>
        </li>)}
      </ul> : <p className="agent-memory-empty">当前项目还没有沉淀记忆，可在上方添加，或在报错分析结果下方点击「一键存入记忆」。</p>}
    </section>}
    {historyOpen && <TaskHistory onOpen={id => { setTaskId(id); setHistoryOpen(false) }} />}
    {(turns.length > 0 || pending) && <div className="agent-thread" role="log" aria-label="对话消息" aria-relevant="additions text">
      {turns.map((turn) => <div className="agent-turn" key={turn.id}>
        <UserMessage text={turn.prompt} attachment={turn.attachment} />
        <div className="agent-assistant">
          <span className="agent-assistant-mark" aria-label="Agent"><Sparkles size={16} aria-hidden="true" /></span>
          <div className="agent-reply">
            {turn.toolTrace && turn.toolTrace.length > 0 && <ToolTraceBar items={turn.toolTrace} />}
            <AgentAnswer answer={turn.answer} reportIds={turn.reportIds} />
            {turn.confirmPrompt && (
              <div style={{ marginTop: 8, display: 'flex', gap: 8, alignItems: 'center' }}>
                <button
                  type="button"
                  className="button-primary"
                  disabled={pending}
                  onClick={() => void sendSupervisor(turn.confirmPrompt, true)}
                >
                  确认执行（正式环境当天记住选择）
                </button>
              </div>
            )}
            {turn.pendingToolCalls && turn.pendingToolCalls.length > 0 && (
              <div className="agent-pending-tools">
                {turn.pendingToolCalls.map((call) => {
                  const key = `${turn.id}:${call.id}`
                  const st = toolCallStates[key]
                  const applyTool = async () => {
                    setToolCallStates((prev) => ({ ...prev, [key]: 'applying' }))
                    try {
                      await api(`/agent/tools/${encodeURIComponent(call.tool)}/invoke`, jsonBody({
                        arguments: call.arguments,
                        confirm: true,
                      }))
                      setToolCallStates((prev) => ({ ...prev, [key]: 'applied' }))
                      await onDataChanged()
                    } catch (reason) {
                      const msg = reason instanceof Error ? reason.message : '应用修改失败'
                      setToolCallStates((prev) => ({ ...prev, [key]: msg }))
                    }
                  }
                  return (
                    <PendingToolCallCard
                      key={call.id}
                      call={call}
                      state={st}
                      onApply={() => void applyTool()}
                      onSkip={() => setToolCallStates((prev) => ({ ...prev, [key]: 'skipped' }))}
                    />
                  )
                })}
              </div>
            )}
            {turn.memorySuggestion && <div className="agent-memory-suggest">
              <div className="agent-memory-suggest-body">
                <small>可沉淀为项目记忆：</small>
                <span>{turn.memorySuggestion}</span>
              </div>
              <button
                type="button"
                className={savedSuggestions[turn.id] ? 'button-quiet saved' : 'button-secondary'}
                disabled={memoryBusy || !!savedSuggestions[turn.id]}
                onClick={() => void saveMemoryNote(turn.memorySuggestion!, turn.id)}
              >
                {savedSuggestions[turn.id] ? <><Check size={13} aria-hidden="true" />已存入记忆</> : <><BookmarkPlus size={13} aria-hidden="true" />一键存入记忆</>}
              </button>
            </div>}
            {!turn.taskId && turn.caseCreation && <CaseCreationResult creation={turn.caseCreation} />}
            {turn.execution && <ExecutionResult execution={turn.execution} onRetry={() => onRetryStatus(turn.id)} onManageEnvironments={runProps.onManageEnvironments} />}
            {turn.taskId && turn.taskId !== taskId && <button type="button" className="button-quiet" onClick={() => setTaskId(turn.taskId)}>查看任务</button>}
          </div>
        </div>
      </div>)}
      {pending && <div className="agent-turn">
        <UserMessage text={pendingPrompt || goal.trim() || '查看附件'} attachment={pendingPrompt && pendingPrompt !== goal.trim() ? undefined : attachment?.name} />
        <p className="agent-pending"><LoaderCircle size={16} className="spin" aria-hidden="true" />Agent 正在分析处理…</p>
      </div>}
      <div ref={threadEnd} />
    </div>}

    {receiptMessage && <div className="agent-run-heading" role="status"><span>{receiptMessage}</span>
      {recovering && <button type="button" className="button-secondary" onClick={() => setLookup(n => n + 1)}>查询原任务</button>}
    </div>}
    {(visited || visible) && taskId && <TaskPanel onOpen={setTaskId} key={taskId} taskId={taskId} {...runProps} onDataChanged={onDataChanged}
      onReport={id => setTaskRuns(current => current[taskId] === id ? current : { ...current, [taskId]: id })} />}
    {!fullPage && !turns.length && !pending && !historyOpen && !taskId && <AgentWelcome onChoose={text => {
      updateGoal(text)
      composer.current?.focus()
    }} hasDraft={!!goal.trim() || !!attachment} />}
    <form className="agent-composer" {...upload.handlers} onSubmit={event => {event.preventDefault(); void dispatchMessage()}}>
      {!ready && <p className="agent-notice" role="status">等待连接测试引擎，连接后即可发送。</p>}
      <div className="agent-editor">
        <textarea ref={composer} aria-label="发给 Agent 的消息" className="agent-goal" value={goal} readOnly={locked}
          aria-invalid={goal.length > MAX_GOAL || undefined} placeholder={supervisorMode
            ? '默认走 Supervisor 路由：描述明确测试目标，不明确或危险指令会先向您确认'
            : '问问这个项目，例如：最近一次测试为什么失败？或：帮我创建一个订单查询用例'}
          onKeyDown={event => {
            if (!fullPage && event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
              event.preventDefault()
              if (!event.repeat) void dispatchMessage()
            }
          }}
          onChange={event => updateGoal(event.target.value)} />
        <AttachmentPreview upload={upload}/>
        <div className="agent-compose-actions">
          <AttachmentButtons upload={upload}/>
          <button
            type="button"
            className="button-secondary"
            aria-pressed={supervisorMode}
            title="开启后默认由 LangGraph Supervisor 拆解任务给子 Agent；不明确反问、危险操作拦截、防死循环"
            onClick={toggleSupervisorMode}
            style={supervisorMode ? { borderColor: 'var(--primary)', background: 'var(--primary-weak)', color: 'var(--primary)' } : undefined}
          >
            Supervisor 路由：{supervisorMode ? '已开启' : '已关闭'}
          </button>
          <button type="submit" className="button-primary" disabled={!canSend}>
            {pending ? <LoaderCircle size={15} className="spin" aria-hidden="true" /> : <ArrowRight size={15} aria-hidden="true" />}
            {pending ? '处理中' : '发送'}
          </button>
        </div>
      </div>
      {goal.length > MAX_GOAL && <p className="agent-notice form-error" role="alert">最多 {MAX_GOAL} 字</p>}
      {error && <p className="agent-notice form-error" role="alert">{error}</p>}
    </form>
  </section>

  if (fullPage) return <Frame>{conversation}</Frame>
  return <>
    {entry && createPortal(<AgentEntry goal={goal} onGoal={updateGoal} locked={locked}
      maxLength={MAX_GOAL} upload={upload} supervisorMode={supervisorMode} onToggleSupervisor={toggleSupervisorMode}
      onSubmit={() => {
        open()
        if (canSend) void dispatchMessage()
      }} />, entry)}
    <AgentDrawer open={drawerOpen} onOpen={open} onClose={() => setDrawerOpen(false)} pending={pending}>
      {conversation}
    </AgentDrawer>
  </>
}

function CaseCreationResult({ creation }: { creation: NonNullable<AgentTurn['caseCreation']> }) {
  const pending = creation.run && isRunPending(creation.run.status)
  const passed = creation.run?.status === 'passed'
  const failed = creation.run && !pending && !passed
  return <section className="agent-case-creation" data-status={creation.run ? creation.run.status : creation.status} aria-label="用例草稿">
    <div className="agent-case-creation-head"><Sparkles size={15} aria-hidden="true" /><strong>用例草稿库</strong><span>{creation.draftCount} 条</span></div>
    <p>{pending
      ? `已写入草稿库，正在${creation.environmentName ? `「${creation.environmentName}」` : ''}自动验证。通过项会自动加入正式用例库，未通过项保留在草稿库。`
      : creation.run
        ? passed
          ? '自动验证完成：执行通过的草稿已加入正式用例库，未通过项仍保留在草稿库。'
          : failed
            ? '自动验证结束：未通过的草稿仍保留在草稿库，可查看执行报告定位原因。'
            : '自动验证状态已更新，请查看执行结果。'
      : '此历史批次尚未执行。请在草稿库核对状态。'}</p>
    <div className="agent-execution-meta"><span>批次 {creation.batchId}</span>{creation.truncated && <span>仅验证前 20 条</span>}</div>
    {creation.flow && <p><b>业务流：</b>{creation.flow.steps} 步。{creation.flow.description}</p>}
  </section>
}

function AgentAnswer({ answer, reportIds }: Reply) {
  if (!reportIds?.length) return <p>{answer}</p>
  const knownIds = new Set(reportIds)
  return <p>{answer.split(/(`\b[0-9a-f]{12}\b`|\b[0-9a-f]{12}\b)/gi).map((part, index) => {
    const label = part.replace(/^`|`$/g, '')
    const id = label.toLowerCase()
    return index % 2 && knownIds.has(id)
      ? <ReportLink key={index} id={id} label={label} inline />
      : part
  })}</p>
}

function ReportLink({ id, label, inline }: { id: string; label: string; inline?: boolean }) {
  return <a className="agent-report-link" href={`#/agent?report=${id}`} aria-haspopup="dialog" aria-label={`查看报告 ${id}`}>
    {label}{!inline && <ArrowRight size={14} aria-hidden="true" />}
  </a>
}

function ExecutionResult({ execution, onRetry, onManageEnvironments }: {
  execution: AgentExecution; onRetry: () => void; onManageEnvironments: () => void
}) {
  if (execution.state === 'starting') return <div className="agent-execution" role="status">
    <div className="agent-execution-status"><LoaderCircle size={16} className="spin" aria-hidden="true" /><strong>正在提交测试</strong></div>
  </div>
  if (execution.state === 'interrupted') return <div className="agent-execution" data-status="error" role="status">
    <div className="agent-execution-status"><AlertCircle size={16} aria-hidden="true" /><strong>未能确认提交结果</strong></div>
    <p>刷新前未收到报告 ID。请先到测试报告确认是否已提交，再决定是否重新运行。</p>
  </div>
  if (execution.state === 'blocked') return <div className="agent-execution" data-status="error" role="status">
    <div className="agent-execution-status"><AlertCircle size={16} aria-hidden="true" /><strong>未能启动测试</strong></div>
    <p>{execution.message}</p>
    {!!execution.issues?.length && <PreflightIssueList issues={execution.issues} />}
    {execution.issues?.some((issue) => !!issue.missingVariables?.length) &&
      <button type="button" className="button-secondary" onClick={onManageEnvironments}>去环境管理</button>}
  </div>

  const { summary, failure, loadFailed } = execution
  const pending = isRunPending(summary.status)
  const Icon = loadFailed ? AlertCircle : summary.status === 'queued' ? Clock3 : pending ? LoaderCircle : summary.status === 'passed' ? CheckCircle2 : AlertCircle
  return <section className="agent-execution" data-status={loadFailed ? 'error' : summary.status} aria-label="测试执行结果">
    <div className="agent-execution-top">
      <div className="agent-execution-status" role="status">
        <Icon size={16} className={summary.status === 'running' && !loadFailed ? 'spin' : undefined} aria-hidden="true" />
        <strong>{loadFailed ? '暂时无法更新状态' : runStatusText[summary.status]}</strong>
      </div>
      {(!pending || loadFailed) && <ReportLink id={summary.id} label="查看报告" />}
    </div>
    <strong className="agent-execution-name">{summary.name}</strong>
    <div className="agent-execution-meta"><span>{summary.environmentName}</span><time dateTime={summary.startedAt}>{formatDate(summary.startedAt)}</time><code>{summary.id}</code></div>
    {pending ? <p>执行范围：{summary.caseTotal} 条用例{summary.skippedCount > 0 && ` · 已跳过 ${summary.skippedCount} 条`}</p>
      : <dl className="agent-execution-counts">
        <div><dt>执行</dt><dd>{summary.caseTotal}</dd></div>
        <div><dt>通过</dt><dd>{summary.passCount}</dd></div>
        <div><dt>失败</dt><dd>{summary.failCount}</dd></div>
        <div><dt>跳过</dt><dd>{summary.skippedCount}</dd></div>
      </dl>}
    {failure && <p className="agent-execution-failure"><b>首个失败：</b>{failure.name}{failure.detail && <span>{failure.detail}</span>}</p>}
    {loadFailed && <button className="button-secondary" type="button" onClick={onRetry}>刷新状态</button>}
  </section>
}

function ToolTraceBar({ items }: { items: AgentToolTraceItem[] }) {
  return (
    <details className="agent-tool-trace">
      <summary>
        <Wrench size={12} aria-hidden="true" />
        <span>已调用 {items.length} 个工具（{Array.from(new Set(items.map((i) => i.tool))).join('、')}）</span>
      </summary>
      <ul>
        {items.map((item, idx) => (
          <li key={`${item.tool}-${idx}`} className={item.ok ? 'is-ok' : 'is-err'}>
            <code className="mono">{item.tool}</code>
            <span>{item.summary}</span>
          </li>
        ))}
      </ul>
    </details>
  )
}

function PendingToolCallCard({ call, state, onApply, onSkip }: {
  call: AgentPendingToolCall
  state?: string
  onApply: () => void
  onSkip: () => void
}) {
  const isApplied = state === 'applied'
  const isSkipped = state === 'skipped'
  const isApplying = state === 'applying'
  const errorMsg = state && !isApplied && !isSkipped && !isApplying ? state : ''
  return (
    <div className={`agent-tool-proposal${isApplied ? ' is-applied' : isSkipped ? ' is-skipped' : ''}`}>
      <div className="agent-tool-proposal-head">
        <span className="agent-tool-proposal-title">
          <Wrench size={13} aria-hidden="true" />
          <strong>待确认工具操作 · <code className="mono">{call.tool}</code></strong>
        </span>
        {call.changedFields && call.changedFields.length > 0 && (
          <small>变更字段：{call.changedFields.join('、')}</small>
        )}
      </div>
      <p className="agent-tool-proposal-reason">{call.reason}</p>
      <details className="agent-tool-proposal-args">
        <summary>查看参数 JSON</summary>
        <pre className="mono">{JSON.stringify(call.arguments, null, 2)}</pre>
      </details>
      {errorMsg && <p className="agent-notice form-error" role="alert">{errorMsg}</p>}
      <div className="agent-tool-proposal-actions">
        {isApplied ? (
          <span className="agent-tool-proposal-done"><CheckCircle2 size={13} aria-hidden="true" />已应用修改并刷新用例库</span>
        ) : isSkipped ? (
          <span className="xs muted">已跳过</span>
        ) : (
          <>
            <button type="button" className="button-quiet" disabled={isApplying} onClick={onSkip}>跳过</button>
            <button type="button" className="button-primary" disabled={isApplying} onClick={onApply}>
              {isApplying ? '正在应用…' : '确认应用'}
            </button>
          </>
        )}
      </div>
    </div>
  )
}

function UserMessage({ text, attachment }: { text: string; attachment?: string }) {
  return <div className="agent-user-message" aria-label="你的消息">
    <p>{text}</p>
    {attachment && <small><Paperclip size={13} aria-hidden="true" />{attachment}</small>}
  </div>
}

