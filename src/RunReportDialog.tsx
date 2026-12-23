import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, ArrowDownToLine, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, ClipboardList, ExternalLink, LoaderCircle, ShieldCheck, Sparkles, Wrench, X } from 'lucide-react'
import { MethodPill } from './WorkbenchUI'
import { api, ApiError, jsonBody, withProjectQuery } from './lib/api'
import { formatDate } from './lib/formatDate'
import { runStatusText } from './lib/reports'
import type { HealingProposal, RecoveryAttempt, RunRecord, RunResult, RunSummary } from './types'
import './run-report.css'

const PAGE_SIZE = 20
const noResults: RunResult[] = []
type ReportView = 'allure' | 'details'

const hasFailure = (result: RunResult): boolean =>
  result.outcome === 'failed' || result.outcome === 'error' || !!result.steps?.some(hasFailure)

function exportReport(report: RunRecord) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `run-${report.id}.json`
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function reportScope(summary: RunSummary) {
  if (summary.kind === 'flow') return '业务流'
  if (summary.kind === 'suite') return '测试套件'
  return summary.caseTotal === 1 ? '单条用例' : `批量用例 · ${summary.caseTotal} 条`
}

export function RunReportDialog({ run, onClose }: { run: RunSummary | RunRecord | Pick<RunSummary, 'id'>; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const resultsScroll = useRef<HTMLDivElement>(null)
  const [loadedReport, setLoadedReport] = useState<RunRecord>()
  const [loadError, setLoadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [failedOnly, setFailedOnly] = useState(false)
  const [page, setPage] = useState(0)
  const [view, setView] = useState<ReportView>(() => 'status' in run && run.allureUrl ? 'allure' : 'details')
  const [manualView, setManualView] = useState(false)
  const [proposals, setProposals] = useState<HealingProposal[]>([])
  const [diagnosing, setDiagnosing] = useState(false)
  const [healingBusyId, setHealingBusyId] = useState('')
  const [healingMessage, setHealingMessage] = useState('')
  const providedReport = 'results' in run ? run : undefined
  const report = loadedReport ?? providedReport
  const summary = report ?? ('status' in run ? run : undefined)
  const results = report?.results ?? noResults
  const { all, failed } = useMemo(() => {
    const all = results.map((result, index) => ({ result, index }))
    return { all, failed: all.filter(({ result }) => hasFailure(result)) }
  }, [results])
  const visible = failedOnly ? failed : all
  const shownPage = Math.min(page, Math.max(0, Math.ceil(visible.length / PAGE_SIZE) - 1))
  const pending = summary?.status === 'queued' || summary?.status === 'running'
  const allureReady = !!summary?.allureUrl

  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])

  useEffect(() => {
    if (!manualView && summary?.allureUrl) setView('allure')
  }, [manualView, summary?.allureUrl])

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    let timer = 0
    let failures = 0
    const load = async () => {
      try {
        const detail = await api<RunRecord>(`/runs/${run.id}`, { signal: controller.signal })
        if (!active) return
        failures = 0
        setLoadError('')
        setLoadedReport(detail)
        if (detail.status === 'queued' || detail.status === 'running') {
          timer = window.setTimeout(() => void load(), 1200)
        }
      } catch (error) {
        if (!active || controller.signal.aborted) return
        if (++failures < 3) {
          timer = window.setTimeout(() => void load(), 1400)
          return
        }
        setLoadError(error instanceof ApiError ? error.message : '暂时无法读取报告详情。')
      }
    }
    void load()
    return () => { active = false; controller.abort(); window.clearTimeout(timer) }
  }, [run.id, attempt])

  useEffect(() => {
    if (!summary || pending || !summary.failCount) return
    void api<{ items: HealingProposal[] }>(`/healing/proposals?runId=${encodeURIComponent(run.id)}`)
      .then(({ items }) => setProposals(items))
      .catch(() => undefined)
  }, [run.id, pending, summary?.failCount])

  const runDiagnosis = async () => {
    setDiagnosing(true)
    setHealingMessage('')
    try {
      const data = await api<{ items: HealingProposal[] }>(`/runs/${run.id}/diagnose`, jsonBody({}))
      setProposals(data.items)
      setManualView(true)
      setView('details')
      if (!data.items.length) setHealingMessage('未发现可诊断的失败用例')
    } catch (error) {
      setHealingMessage(error instanceof Error ? error.message : '诊断失败')
    } finally {
      setDiagnosing(false)
    }
  }

  const applyHealing = async (proposal: HealingProposal) => {
    setHealingBusyId(proposal.id)
    setHealingMessage('')
    try {
      const res = await api<{ proposal: HealingProposal; verificationRun?: RunRecord | null }>(
        `/healing/proposals/${proposal.id}/apply`,
        jsonBody({ runVerification: true }),
      )
      setProposals((items) => items.map((item) => (item.id === proposal.id ? res.proposal : item)))
      setHealingMessage(
        res.verificationRun
          ? `已应用修复补丁并启动复测（#${res.verificationRun.id}）`
          : '已应用修复补丁到测试用例',
      )
    } catch (error) {
      setHealingMessage(error instanceof Error ? error.message : '应用修复失败')
    } finally {
      setHealingBusyId('')
    }
  }

  const rejectHealing = async (proposal: HealingProposal) => {
    setHealingBusyId(proposal.id)
    try {
      const updated = await api<HealingProposal>(`/healing/proposals/${proposal.id}/reject`, jsonBody({}))
      setProposals((items) => items.map((item) => (item.id === proposal.id ? updated : item)))
    } catch (error) {
      setHealingMessage(error instanceof Error ? error.message : '操作失败')
    } finally {
      setHealingBusyId('')
    }
  }

  const showPage = (next: number) => {
    setPage(next)
    resultsScroll.current?.scrollTo({ top: 0 })
  }
  const closeReport = () => {
    dialog.current?.close()
    onClose()
  }

  return <dialog className="report-dialog" ref={dialog} aria-labelledby="report-dialog-title"
    onCancel={(event) => { event.preventDefault(); closeReport() }}
    onClick={(event) => { if (event.target === event.currentTarget) closeReport() }}>
    <div className="report-shell">
      <header className="report-header">
        <div className="report-header-main">
          <div className="report-kicker"><ClipboardList size={15} aria-hidden="true" />执行报告{summary && <ReportStatus value={summary.status} header />}{summary && <span className="report-scope">{reportScope(summary)}</span>}</div>
          <h2 id="report-dialog-title">{summary?.name ?? '报告详情'}</h2>
          <div className="report-metadata">
            {summary && <><time dateTime={summary.startedAt}>{formatDate(summary.startedAt)}</time><span>{summary.environmentName}</span><span>{summary.passCount} 通过 · {summary.failCount} 失败</span></>}<code aria-label={`报告 ID ${run.id}`}>{run.id}</code>
          </div>
        </div>
        <div className="report-header-actions">
          {summary && !pending && summary.failCount > 0 && (
            <button type="button" className="button-secondary" disabled={diagnosing} onClick={() => void runDiagnosis()}>
              {diagnosing ? <LoaderCircle size={14} className="spin" aria-hidden="true" /> : <Wrench size={14} aria-hidden="true" />}
              {diagnosing ? '正在诊断…' : '失败诊断与自愈'}
            </button>
          )}
          {summary?.allureUrl && <a className="button-secondary report-allure-link" href={withProjectQuery(summary.allureUrl)} target="_blank" rel="noreferrer" aria-label="在新窗口打开 Allure 报告" title="在新窗口打开 Allure 报告">
            <ExternalLink size={15} aria-hidden="true" />打开 Allure
          </a>}
          <button type="button" className="icon-button" aria-label="关闭报告" onClick={closeReport}><X size={18} aria-hidden="true" /></button>
        </div>
      </header>

      {summary && <div className="report-view-bar">
        <div className="report-view-tabs" role="tablist" aria-label="报告视图">
          <button type="button" role="tab" id="report-tab-allure" aria-selected={view === 'allure'} aria-controls="report-panel-allure" className={view === 'allure' ? 'selected' : ''} disabled={!allureReady} onClick={() => { if (!allureReady) return; setManualView(true); setView('allure') }}>
            <Sparkles size={14} aria-hidden="true" />Allure 报告
          </button>
          <button type="button" role="tab" id="report-tab-details" aria-selected={view === 'details'} aria-controls="report-panel-details" className={view === 'details' ? 'selected' : ''} onClick={() => { setManualView(true); setView('details') }}>
            <ClipboardList size={14} aria-hidden="true" />结构化明细
          </button>
        </div>
        <AllureState summary={summary} pending={pending} />
      </div>}

      {view === 'allure' && summary?.allureUrl
        ? <div className="report-allure-stage" id="report-panel-allure" role="tabpanel" aria-labelledby="report-tab-allure">
            <iframe className="report-allure-frame" src={withProjectQuery(summary.allureUrl)} title={`Allure 测试报告：${summary.name}`} />
          </div>
        : <div className="report-details-pane" id="report-panel-details" role="tabpanel" aria-labelledby="report-tab-details">
            {summary && <dl className="report-metrics">
              <div><dt>执行用例</dt><dd>{summary.caseTotal}</dd></div>
              <div><dt>通过</dt><dd className={summary.passCount ? 'report-count-pass' : undefined}>{summary.passCount}</dd></div>
              <div><dt>失败</dt><dd className={summary.failCount ? 'report-count-fail' : undefined}>{summary.failCount}</dd></div>
              <div><dt>跳过</dt><dd>{summary.skippedCount}</dd></div>
            </dl>}
            {summary && !allureReady && <AllureNotice summary={summary} pending={pending} />}
            {(healingMessage || proposals.length > 0) && (
              <section className="healing-panel" aria-label="失败诊断与自愈建议">
                <div className="healing-panel__head">
                  <span className="healing-panel__title"><Wrench size={15} aria-hidden="true" />失败诊断与自愈建议（{proposals.length} 条）</span>
                  {healingMessage && <span className="healing-panel__msg">{healingMessage}</span>}
                </div>
                {proposals.map((item) => {
                  const hasPatch = Object.keys(item.patch || {}).length > 0
                  const classLabel = item.classification === 'stale_case' ? '用例契约过期' : item.classification === 'env_issue' ? '环境/凭据问题' : '疑似服务 Bug'
                  const chipClass = item.classification === 'stale_case' ? 'healing-chip--stale' : item.classification === 'env_issue' ? 'healing-chip--env' : 'healing-chip--bug'
                  const statusLabel = item.status === 'verified' ? '已复测通过' : item.status === 'applied' ? '已应用修复' : item.status === 'rejected' ? '已忽略' : '待处理'
                  return (
                    <article key={item.id} className="healing-card">
                      <div className="healing-card__head">
                        <div className="healing-card__meta">
                          <strong>{item.caseName}</strong>
                          <span className={`healing-chip ${chipClass}`}>{classLabel}</span>
                          <span className="small muted">{statusLabel}</span>
                        </div>
                        <div className="row" style={{ gap: 6 }}>
                          {hasPatch && item.status === 'pending' && (
                            <button
                              type="button"
                              className="button-primary"
                              disabled={healingBusyId === item.id}
                              onClick={() => void applyHealing(item)}
                            >
                              应用修复并复测
                            </button>
                          )}
                          {item.status === 'pending' && (
                            <button
                              type="button"
                              className="button-secondary"
                              disabled={healingBusyId === item.id}
                              onClick={() => void rejectHealing(item)}
                            >
                              忽略
                            </button>
                          )}
                          {item.verificationRunId && (
                            <a className="btn--link small" href={`#/report-detail/${item.verificationRunId}`}>
                              查看复测 #{item.verificationRunId}
                            </a>
                          )}
                        </div>
                      </div>
                      <p className="healing-card__summary">{item.summary}</p>
                      {item.reasoning && <p className="healing-card__reasoning">{item.reasoning}</p>}
                      {hasPatch && (
                        <pre className="code-snippet code-snippet--dark code-snippet--compact">
                          {JSON.stringify(item.patch, null, 2)}
                        </pre>
                      )}
                    </article>
                  )
                })}
              </section>
            )}
            <div className="report-result-bar">
              <h3 id="report-results-title">用例执行结果 {report && <span>{visible.length} 条</span>}</h3>
              <div className="report-filters" role="group" aria-label="结果筛选">
                <button type="button" aria-pressed={!failedOnly} disabled={!report} onClick={() => { setFailedOnly(false); showPage(0) }}>全部结果</button>
                <button type="button" aria-pressed={failedOnly} disabled={!report} onClick={() => { setFailedOnly(true); showPage(0) }}>仅看失败</button>
              </div>
            </div>
            <div className="report-scroll" ref={resultsScroll} role="region" aria-labelledby="report-results-title" tabIndex={0} aria-busy={!report && !loadError}>
              {!report ? loadError ? <div className="report-empty" role="status">
                <span>{loadError}</span><button type="button" className="button-secondary" onClick={() => { setLoadError(''); setAttempt((value) => value + 1) }}>重新加载</button>
              </div> : <div className="report-empty" role="status"><LoaderCircle size={17} className="spin" aria-hidden="true" />正在加载结果</div>
                : visible.length ? <div className="report-results">
                  {visible.slice(shownPage * PAGE_SIZE, (shownPage + 1) * PAGE_SIZE).map(({ result, index }) =>
                    <CaseResult key={index} result={result} initiallyExpanded={visible.length === 1} />)}
                </div> : <div className="report-empty">{pending ? '执行结束后显示逐条结果' : failedOnly ? '没有失败的用例' : '本次执行没有用例结果'}</div>}
            </div>
          </div>}

      {view === 'details' && <footer className="report-footer">
        <span className="report-redaction"><ShieldCheck size={15} aria-hidden="true" />敏感字段已脱敏</span>
        {summary?.allureStatus && summary.allureStatus !== 'ready' && summary.allureError && <span className="report-allure-hint">Allure：{summary.allureError}</span>}
        <ReportPages label="用例分页" count={visible.length} page={shownPage} onPage={showPage} />
        <button type="button" className="button-secondary" disabled={!report} onClick={() => { if (report) exportReport(report) }}><ArrowDownToLine size={15} aria-hidden="true" />导出 JSON</button>
      </footer>}
    </div>
  </dialog>
}

function AllureState({ summary, pending }: { summary: RunSummary; pending: boolean }) {
  if (summary.allureUrl || summary.allureStatus === 'ready') {
    return <span className="report-allure-chip ready"><CheckCircle2 size={14} aria-hidden="true" />Allure 已生成</span>
  }
  if (pending || summary.allureStatus === 'pending' || summary.allureStatus === 'running') {
    return <span className="report-allure-chip running"><LoaderCircle size={14} className="spin" aria-hidden="true" />Allure 生成中</span>
  }
  if (summary.allureStatus === 'error') {
    return <span className="report-allure-chip error"><AlertTriangle size={14} aria-hidden="true" />Allure 生成失败</span>
  }
  return <span className="report-allure-chip muted"><AlertTriangle size={14} aria-hidden="true" />无 Allure 产物</span>
}

function AllureNotice({ summary, pending }: { summary: RunSummary; pending: boolean }) {
  let title = '暂无 Allure 报告'
  let body = summary.allureError || '该执行记录没有可展示的 Allure 产物。重新执行该用例后可生成 Allure 报告，结构化明细仍可正常查看。'
  const spinning = pending || summary.allureStatus === 'pending' || summary.allureStatus === 'running'
  if (spinning) {
    title = 'Allure 报告生成中'
    body = '执行结束后会自动生成并切换到 Allure 报告；当前可以先查看结构化明细。'
  } else if (summary.allureStatus === 'error') {
    title = 'Allure 报告生成失败'
    body = summary.allureError || 'Allure 命令行执行失败，不影响结构化执行结果。'
  } else if (summary.allureError) {
    title = 'Allure 报告不可用'
  }
  const Icon = spinning ? LoaderCircle : AlertTriangle
  return <div className={`report-allure-notice${summary.allureStatus === 'error' ? ' error' : ''}`} role="status">
    <Icon size={16} className={spinning ? 'spin' : undefined} aria-hidden="true" />
    <div><b>{title}</b><span>{body}</span></div>
  </div>
}

function ReportPages({ label, count, page, onPage }: { label: string; count: number; page: number; onPage: (page: number) => void }) {
  if (count <= PAGE_SIZE) return null
  return <div className="report-pages" role="group" aria-label={label}>
    <button type="button" className="icon-button small" aria-label={`${label}：上一页`} disabled={page === 0} onClick={() => onPage(page - 1)}><ChevronLeft size={15} aria-hidden="true" /></button>
    <span aria-live="polite">{page * PAGE_SIZE + 1}–{Math.min((page + 1) * PAGE_SIZE, count)} / {count}</span>
    <button type="button" className="icon-button small" aria-label={`${label}：下一页`} disabled={(page + 1) * PAGE_SIZE >= count} onClick={() => onPage(page + 1)}><ChevronRight size={15} aria-hidden="true" /></button>
  </div>
}

function ReportStatus({ value, header = false }: { value: string; header?: boolean }) {
  return <span className={`run-status ${value}`}><i className="status-dot" />{value === 'failed' && !header ? '失败' : runStatusText[value] || value}</span>
}

function CaseResult({ result, initiallyExpanded }: { result: RunResult; initiallyExpanded: boolean }) {
  const [expandedOverride, setExpanded] = useState<boolean>()
  const expanded = expandedOverride ?? initiallyExpanded
  const [stepPage, setStepPage] = useState(0)
  const stepSection = useRef<HTMLDivElement>(null)
  const steps = result.steps ?? noResults
  const shownPage = Math.min(stepPage, Math.max(0, Math.ceil(steps.length / PAGE_SIZE) - 1))
  const hasErrors = hasFailure(result)
  return <article className="report-case" data-failure={hasErrors || undefined}>
    <ResultHeading result={result} />
    <ResultDetails result={result} />
    {steps.length > 0 && <>
      <button type="button" className="report-disclosure report-step-toggle" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        <ChevronRight size={15} aria-hidden="true" />业务步骤 <span>{steps.length} 步</span>
      </button>
      {expanded && <div className="report-steps" ref={stepSection}>
        <ol start={shownPage * PAGE_SIZE + 1}>
          {steps.slice(shownPage * PAGE_SIZE, (shownPage + 1) * PAGE_SIZE).map((step, index) => <li key={shownPage * PAGE_SIZE + index}>
            <span className="report-step-index" aria-hidden="true">{String(shownPage * PAGE_SIZE + index + 1).padStart(2, '0')}</span>
            <div className="report-step-detail"><ResultHeading result={step} step /><ResultDetails result={step} /></div>
          </li>)}
        </ol>
        <ReportPages label="业务步骤分页" count={steps.length} page={shownPage} onPage={(next) => {
          setStepPage(next)
          stepSection.current?.scrollIntoView({ block: 'start' })
        }} />
      </div>}
    </>}
  </article>
}

function ResultHeading({ result, step = false }: { result: RunResult; step?: boolean }) {
  const Heading = step ? 'h5' : 'h4'
  return <>
    <div className="report-result-heading"><Heading>{result.name}</Heading><ReportStatus value={result.outcome} /></div>
    {(result.method || result.path || result.actualStatus != null || result.durationMs != null) && <div className="report-route">
      {result.method && <MethodPill method={result.method} />}
      {result.path && <code>{result.path}</code>}
      <div className="report-request-measures">
        {result.actualStatus != null && <span>HTTP {result.actualStatus}</span>}
        {result.actualBusinessCode != null && <span>业务码 {String(result.actualBusinessCode)}{result.expectedBusinessCodes?.length ? ` · 预期 ${result.expectedBusinessCodes.join(' / ')}` : ''}</span>}
        {result.durationMs != null && <span>{result.durationMs} ms</span>}
      </div>
    </div>}
  </>
}

function AttemptList({ attempts }: { attempts: RecoveryAttempt[] }) {
  return <ul>{attempts.map((attempt) => <li key={attempt.attempt}>
    第 {attempt.attempt} 次
    {attempt.skuId != null && ' · SKU ' + attempt.skuId}
    {attempt.status != null && ' · HTTP ' + attempt.status}
    {attempt.businessCode != null && ' · 业务码 ' + attempt.businessCode}
    {attempt.error && ' · ' + attempt.error}
  </li>)}</ul>
}

function ResultDetails({ result }: { result: RunResult }) {
  const { message, responseMessage, missingFields, fieldErrors, responsePreview } = result
  return <>
    {result.recovery && <div className="report-diagnostics" data-recovery={result.recovery.outcome}>
      <b>{result.recovery.outcome === 'passed' ? '恢复后通过' : '自动恢复未成功'} · {result.recovery.strategy || '安全复测'}</b>
      <AttemptList attempts={result.recovery.attempts} />
      {result.recovery.selectionAttempts && <><b>重新筛选商品时的查询</b><AttemptList attempts={result.recovery.selectionAttempts} /></>}
    </div>}
    {(message || responseMessage || !!missingFields?.length || !!fieldErrors?.length) && <div className="report-diagnostics">
      {message && <p>{message}</p>}
      {responseMessage && <p><b>接口返回：</b>{responseMessage}</p>}
      {!!missingFields?.length && <p className="result-field-details"><b>缺少或为空的必填项：</b>{missingFields.map((field) => <code key={field}>{field}</code>)}</p>}
      {!!fieldErrors?.length && <ul className="result-field-errors" aria-label="接口字段校验">
        {fieldErrors.map(({ field, message: fieldMessage }, index) => <li key={index}><code>{field}</code>：{fieldMessage}</li>)}
      </ul>}
    </div>}
    {!!result.assertionResults?.length && (
      <div className="assertion-results-box">
        <div className="assertion-results-box__head">
          自定义断言结果（{result.assertionResults.filter((a) => a.passed).length}/{result.assertionResults.length} 通过）
        </div>
        <ul className="assertion-results-list">
          {result.assertionResults.map((a, idx) => (
            <li key={idx} className={`assertion-result ${a.passed ? 'assertion-result--pass' : 'assertion-result--fail'}`}>
              {a.passed ? <CheckCircle2 size={14} aria-hidden="true" /> : <AlertTriangle size={14} aria-hidden="true" />}
              <span>
                <strong>[{a.type}]</strong> <code>{a.target}</code> {a.operator} — {a.message}
              </span>
            </li>
          ))}
        </ul>
      </div>
    )}
    {!!result.evidence?.length && <div className="report-diagnostics report-evidence"><b>造数与筛选依据</b><ul>{result.evidence.map((item, index) => <li key={index}>{item}</li>)}</ul></div>}
    {responsePreview !== undefined && <ResponsePreview value={responsePreview} />}
  </>
}

function ResponsePreview({ value }: { value: unknown }) {
  const [open, setOpen] = useState(false)
  const formatted = useMemo(() => open ? JSON.stringify(value, null, 2) : undefined, [open, value])
  return <div className="report-preview">
    <button type="button" className="report-disclosure" aria-expanded={open} onClick={() => setOpen((current) => !current)}>
      <ChevronDown size={14} aria-hidden="true" />响应预览
    </button>
    {open && <pre>{formatted}</pre>}
  </div>
}
