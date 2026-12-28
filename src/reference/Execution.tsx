import { useContext, useEffect, useMemo, useState } from 'react'
import { Platform, Empty, Frame, Icon, Pills, SearchBox, Select, Stamp, Tag, elapsed, percent } from './Layout'
import { Table } from './Table'
import { ExecutionContextCard, FailureClustersBar, InlineReportCaseCard } from '../ReportEvidence'
import { api, jsonBody } from '../lib/api'
import { formatDate } from '../lib/formatDate'
import { canRunInEnvironment } from '../lib/environment'
import { isRunPending } from '../lib/reports'
import type { RunRecord, RunSummary, TestEnvironment } from '../types'

const status = (run:RunSummary) => isRunPending(run.status) ? '执行中' : run.status === 'passed' ? '通过' : '失败'
const kindLabel = (kind?: string) => (
  kind === 'flow' ? '业务流程' : kind === 'suite' ? '测试套件' : '单接口/用例集'
)
const kindBadgeClass = (kind?: string) => (
  kind === 'flow' ? 'report-kind-badge is-flow' : kind === 'suite' ? 'report-kind-badge is-suite' : 'report-kind-badge is-cases'
)
const reportUrl = (id:string) => '#/report-detail/' + id
function download(runs:RunSummary[]) {
  // Only the public totals are exported from the list view, never raw credentials.
  const summaries = runs.map(({id,name,kind,environmentName,startedAt,finishedAt,caseTotal,passCount,failCount,skippedCount,status}) =>
    ({id,name,kind,environmentName,startedAt,finishedAt,caseTotal,passCount,failCount,skippedCount,status}))
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([JSON.stringify(summaries,null,2)],{type:'application/json'}))
  link.download = 'reports-' + (runs.length === 1 ? runs[0].id : 'summary') + '.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href),1000)
}
function downloadFullReport(report: RunRecord) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }))
  link.download = `report-${report.id}.json`
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}
function useReport(id?:string) {
  const [report,setReport] = useState<RunRecord>()
  const [error,setError] = useState('')
  useEffect(() => {
    setError('')
    if (!id || !/^[a-f0-9]{12}$/i.test(id)) {setError('未找到报告');return}
    let stopped = false
    let timer = 0
    const read = async () => {
      try {
        const data = await api<RunRecord>('/runs/' + id)
        if (stopped) return
        setReport(data)
        if (isRunPending(data.status)) timer = window.setTimeout(read,1500)
      } catch (e) {if (!stopped) setError(e instanceof Error ? e.message : '无法加载报告')}
    }
    void read()
    return () => {stopped = true; clearTimeout(timer)}
  },[id])
  return {report:report?.id === id ? report : undefined,error}
}
export function ReportsPage() {
  const {runs,showRun} = useContext(Platform)
  const [query,setQuery] = useState('')
  const [filter,setFilter] = useState('全部')
  const [kindFilter,setKindFilter] = useState('')
  const [envFilter,setEnvFilter] = useState('')
  const [selected,setSelected] = useState('')
  const [page,setPage] = useState(1)
  const [defects, setDefects] = useState<{
    id: string; title: string; severity: string; status: string; runId?: string | null; endpointPath?: string
  }[]>([])
  const loadDefects = () => {
    void api<{ items: typeof defects }>('/defects').then((d) => setDefects(d.items || [])).catch(() => undefined)
  }
  useEffect(() => { loadDefects() }, [runs.length])
  const updateDefectStatus = async (id: string, nextStatus: string) => {
    try {
      await api(`/defects/${id}`, { ...jsonBody({ status: nextStatus }), method: 'PATCH' })
      loadDefects()
    } catch {
      // ignore transient error
    }
  }
  const envNames = useMemo(() => Array.from(new Set(runs.map((r) => r.environmentName).filter(Boolean))), [runs])
  const matches = runs.filter(r => {
    if (kindFilter && r.kind !== kindFilter) return false
    if (envFilter && r.environmentName !== envFilter) return false
    const q = query.trim().toLowerCase()
    if (!q) return true
    return [r.name, r.id, r.environmentName, kindLabel(r.kind)].join(' ').toLowerCase().includes(q)
  })
  const rows = matches.filter(r => filter === '全部' || status(r) === filter)
  const pages = Math.max(1,Math.ceil(rows.length / 20))
  const currentPage = Math.min(page,pages)
  const visible = rows.slice((currentPage-1)*20,currentPage*20)
  const current = visible.find(r => r.id === selected) || visible[0]
  const {report,error} = useReport(current?.id)
  const failed = report?.results.filter(r => ['failed','error'].includes(r.outcome))
  const hasFilters = !!(query.trim() || filter !== '全部' || kindFilter || envFilter)
  return <Frame count={runs.length + ' 份报告 · ' + runs.filter(r => r.failCount).length + ' 份存在失败'} actions={<button className="btn" disabled={!rows.length} onClick={() => download(rows)} title="导出筛选结果摘要 JSON"><Icon name="download"/>导出报告</button>}>
    <div className="split"><div className="stack-4"><div className="card">
      <div className="toolbar" style={{flexWrap:'wrap', gap:8}}>
        <SearchBox value={query} set={v => {setQuery(v);setPage(1)}} label="搜索报告" placeholder="搜索名称、编号或类型..."/>
        <Select label="执行类型" value={kindFilter} set={v => {setKindFilter(v);setPage(1)}}>
          <option value="">全部类型</option>
          <option value="flow">业务流程</option>
          <option value="cases">单接口/用例集</option>
          <option value="suite">测试套件</option>
        </Select>
        {envNames.length > 0 && <Select label="执行环境" value={envFilter} set={v => {setEnvFilter(v);setPage(1)}}>
          <option value="">全部环境</option>
          {envNames.map(name => <option key={name} value={name}>{name}</option>)}
        </Select>}
        <Pills labels={['全部','通过','失败',matches.some(r => isRunPending(r.status)) ? '执行中' : '取消']} values={matches.map(status)} value={filter} set={v => {setFilter(v);setPage(1)}}/>
        {hasFilters && <button type="button" className="btn--link small" onClick={() => { setQuery(''); setFilter('全部'); setKindFilter(''); setEnvFilter(''); setPage(1) }}>重置筛选</button>}
        <span className="grow"/><button className="btn" disabled={!current} onClick={() => download([current])}><Icon name="download" />导出</button>
      </div>
      <Table view="reports" empty={visible.length ? undefined : '暂无匹配的报告'}>{visible.map(r => <tr className="clickable" key={r.id} onClick={() => setSelected(r.id)}>
        <td>
          <div className="report-name-line">
            <span className={kindBadgeClass(r.kind)}>{kindLabel(r.kind)}</span>
            <a className="strong link-name" href={reportUrl(r.id)} title={r.name} onClick={(e) => e.stopPropagation()}>{r.name}</a>
          </div>
          <span className="sub mono" title={r.environmentName}>{r.id} · {r.environmentName}</span>
        </td>
        <td><span className={'status status--' + (isRunPending(r.status) ? 'run' : r.status === 'passed' ? 'ok' : 'fail')}>{status(r)}</span></td><td className="num">{r.caseTotal}</td><td className="num">{isRunPending(r.status) ? '—' : percent(r.passCount,r.caseTotal)}</td><td>{elapsed(r)}</td><td><Stamp date={r.startedAt}/></td>
        <td className="actions"><a className="btn--link small" href={reportUrl(r.id)}>查看</a></td>
      </tr>)}</Table>
      <div className="row row--between card__body"><span className="small muted">共 {rows.length} 份报告，每页 20 条</span><div className="row"><button className="btn btn--sm" disabled={currentPage===1} onClick={() => setPage(currentPage-1)}>上一页</button><span className="small nums muted">{currentPage} / {pages}</span><button className="btn btn--sm" disabled={currentPage===pages} onClick={() => setPage(currentPage+1)}>下一页</button></div></div>
    </div></div>
    <div className="stack-4">{current ? <><div className="card"><div className="card__head"><div className="card__title">{current.name}</div><span className={kindBadgeClass(current.kind)}>{kindLabel(current.kind)}</span><Tag value={status(current)}/></div>
      <div className="card__body"><dl className="kv"><dt>报告编号</dt><dd className="mono">{current.id}</dd><dt>测试类型</dt><dd>{kindLabel(current.kind)}</dd><dt>执行环境</dt><dd>{current.environmentName}</dd><dt>执行时间</dt><dd>{formatDate(current.startedAt)}</dd><dt>通过 / 失败</dt><dd>{current.passCount} / {current.failCount}</dd><dt>执行耗时</dt><dd>{elapsed(current)}</dd></dl>
      <button className="btn btn--primary" onClick={() => showRun(current.id)}>查看完整报告 / Allure</button></div></div>
      <div className="card"><div className="card__head"><div className="card__title">失败用例</div><span className="topbar__spacer"/><a className="btn--link small" href={reportUrl(current.id)}>全部</a></div>
        {failed?.length ? <ul className="list">{failed.slice(0,8).map((r,i) => <li key={i}><span className="status status--fail"/><span className="t">{r.name}<span>{r.message || r.responseMessage || r.outcome}</span></span></li>)}</ul> : <Empty>{error || (!report ? '正在读取…' : current.failCount ? '暂无失败明细' : '暂无失败用例')}</Empty>}
      </div>
      <div className="card">
        <div className="card__head">
          <div className="card__title">缺陷跟踪（{defects.filter((d) => d.status !== 'closed').length} 未关闭）</div>
          <span className="topbar__spacer"/>
          <button type="button" className="btn--link small" onClick={loadDefects}>刷新</button>
        </div>
        {defects.length ? (
          <ul className="list">
            {defects.slice(0, 6).map((d) => (
              <li key={d.id} style={{alignItems:'center'}}>
                <span className={'status ' + (d.status === 'closed' || d.status === 'resolved' ? 'status--ok' : 'status--fail')} />
                <span className="t">
                  {d.title}
                  <span>#{d.id} · {d.severity}{d.runId ? ` · 报告 ${d.runId}` : ''}</span>
                </span>
                <select
                  aria-label={`更新缺陷 ${d.id} 状态`}
                  value={d.status}
                  onChange={(e) => void updateDefectStatus(d.id, e.target.value)}
                  style={{fontSize:12, padding:'2px 6px', borderRadius:4, border:'1px solid var(--line-dark)'}}
                >
                  <option value="open">待处理</option>
                  <option value="confirmed">已确认</option>
                  <option value="in_progress">修复中</option>
                  <option value="resolved">已解决</option>
                  <option value="closed">已关闭</option>
                  <option value="wontfix">不修复</option>
                </select>
              </li>
            ))}
          </ul>
        ) : <Empty>暂无缺陷记录（可在报告自愈卡片中点击“转缺陷”）</Empty>}
      </div></> : <div className="card"><Empty>选择报告查看执行结果</Empty></div>}</div>
    </div>
  </Frame>
}

type Run = (ids?:string[]) => Promise<void>
export function ReportDetail({id,onRun,busy,environment}: {id:string;onRun:Run;busy:boolean;environment?:TestEnvironment}) {
  const {notify,showRun,cases} = useContext(Platform)
  const {report:r,error} = useReport(id)
  const [outcomeFilter, setOutcomeFilter] = useState('全部')
  const [query, setQuery] = useState('')
  const [expandedMap, setExpandedMap] = useState<Record<number, boolean>>({})

  useEffect(() => {
    setExpandedMap({})
    setOutcomeFilter('全部')
    setQuery('')
  }, [id])

  const copy = async () => {
    try { await navigator.clipboard.writeText(location.href); notify('链接已复制') } catch {notify('请从地址栏复制报告链接')}
  }
  const back = <a className="btn" href="#/reports"><Icon name="arrow-left"/>返回列表</a>

  const indexedResults = useMemo(() => (r?.results || []).map((item, idx) => ({ item, idx })), [r?.results])
  const filteredResults = useMemo(() => {
    const q = query.trim().toLowerCase()
    return indexedResults.filter(({ item }) => {
      const label = item.outcome === 'passed' ? '通过' : item.outcome === 'skipped' ? '跳过' : '失败'
      if (outcomeFilter !== '全部' && label !== outcomeFilter) return false
      if (!q) return true
      return [item.name, item.method, item.path, item.message || '', item.requestDetails?.url || ''].join(' ').toLowerCase().includes(q)
    })
  }, [indexedResults, outcomeFilter, query])

  if (!r) return <Frame onRefresh={copy} actions={back}><Empty>{error || '正在读取执行报告…'}</Empty></Frame>
  const ids = r.results.flatMap(item => item.id && cases.some(c => c.id === item.id && canRunInEnvironment(c,environment?.id)) ? [item.id] : [])
  const retry = (small=false) => <button className={'btn btn--primary' + (small ? ' btn--sm' : '')} disabled={busy || isRunPending(r.status) || !ids.length || ids.length !== r.caseTotal} title="原用例必须都在库中且适用于当前环境" onClick={() => {if (window.confirm('确认使用当前版本在「' + (environment?.name || '未激活环境') + '」重新执行 ' + ids.length + ' 条用例？')) void onRun(ids)}}><Icon name="play" />重新执行</button>
  const times = r.results.flatMap(item => item.durationMs == null ? [] : [item.durationMs])
  const steps = r.results.length===1 ? r.results[0].steps : undefined
  const isFlowReport = r.kind === 'flow' || !!steps?.length
  const effectiveKind = isFlowReport ? 'flow' : r.kind
  const metrics = isFlowReport
    ? {'测试类型':'业务流程','流程步骤':(steps?.length || 0)+' 步','通过':r.passCount,'失败':r.failCount,'通过率':percent(r.passCount,r.caseTotal),'总耗时':elapsed(r)}
    : {'测试类型':kindLabel(effectiveKind),'总用例':r.caseTotal,'通过':r.passCount,'失败':r.failCount,'通过率':percent(r.passCount,r.caseTotal),'平均响应':times.length ? Math.round(times.reduce((a,b)=>a+b,0)/times.length)+' ms' : '—','总耗时':elapsed(r)}

  const isExpanded = (idx: number, outcome: string) => {
    if (Object.hasOwn(expandedMap, idx)) return expandedMap[idx]
    // Auto-expand single-case reports and failed cases so data is immediately visible without extra clicks.
    return r.results.length <= 2 || outcome === 'failed' || outcome === 'error'
  }
  const allOpen = filteredResults.length > 0 && filteredResults.every(({ idx, item }) => isExpanded(idx, item.outcome))
  const toggleAll = () => {
    const next: Record<number, boolean> = {}
    for (const { idx } of filteredResults) next[idx] = !allOpen
    setExpandedMap((prev) => ({ ...prev, ...next }))
  }

  return <Frame onRefresh={copy} count={`${kindLabel(effectiveKind)} · ${isFlowReport ? `${steps?.length || 0} 个步骤` : `${r.caseTotal} 条用例`} · ${r.failCount} 条失败`} desc={[kindLabel(effectiveKind), r.name, `报告ID ${r.id}`, r.environmentName, formatDate(r.startedAt)+' 执行'].join(' · ')} actions={<>{back}{retry()}</>}>
    <div className="stack-4">
      <div className="card">
        <div className="toolbar">
          <div className="crumbs small">
            <a className="muted" href="#/reports">测试报告</a>
            <span className="crumbs__sep">/</span>
            <span className={kindBadgeClass(effectiveKind)}>{kindLabel(effectiveKind)}</span>
            <strong>{id}</strong>
            <span className="muted">· {r.name}</span>
          </div>
          <span className="grow"/>
          <Tag value={status(r)} />
          <button className="btn btn--sm" onClick={() => downloadFullReport(r)}><Icon name="download"/>导出完整 JSON</button>
          <button className="btn btn--sm" onClick={() => showRun(id)}>Allure 报告</button>
          <a className="btn btn--sm" href={'#/agent?analyze='+id}>Agent 分析</a>
          {retry(true)}
        </div>
        <div className="case-grid rd-metrics-6">{Object.entries(metrics).map(([key,value]) => <div key={key}><div className="label">{key}</div><div className="value">{value}</div></div>)}</div>
        {!!steps?.length && <div className="steps-line">{steps.map((step,i) => <span key={i} className={'chip ' + (step.outcome==='passed' ? 'is-done' : step.outcome==='failed' ? 'is-fail' : 'is-idle')}>{i+1}. {step.name} {step.outcome==='passed' ? '✓' : step.outcome==='failed' ? '✗' : '跳过'}</span>)}</div>}
      </div>

      <ExecutionContextCard context={r.executionContext} />
      {r.results.length > 0 && <FailureClustersBar results={r.results} />}

      <div className="card">
        <div className="toolbar">
          <strong className="rd-section-title">{isFlowReport ? '业务流程执行明细' : '用例执行明细'}</strong>
          <span className="small muted">共 {filteredResults.length} / {r.results.length} 条</span>
          {r.results.length > 1 && (
            <>
              <SearchBox value={query} set={setQuery} label="搜索用例明细" placeholder="搜索用例名称、路径或错误信息..." />
              <Pills
                labels={['全部', '通过', '失败', '跳过']}
                values={r.results.map((item) => item.outcome === 'passed' ? '通过' : item.outcome === 'skipped' ? '跳过' : '失败')}
                value={outcomeFilter}
                set={setOutcomeFilter}
              />
            </>
          )}
          <span className="grow" />
          {filteredResults.length > 0 && (
            <button type="button" className="btn btn--sm" onClick={toggleAll}>
              {allOpen ? '全部收起' : '全部展开'}
            </button>
          )}
        </div>

        <div className="rd-cases-list">
          {filteredResults.length ? filteredResults.map(({ item, idx }) => (
            <InlineReportCaseCard
              key={idx}
              index={idx}
              result={item}
              suiteName={r.kind === 'suite' ? r.name : undefined}
              baseUrl={r.executionContext?.baseUrl}
              expanded={isExpanded(idx, item.outcome)}
              onToggle={() => setExpandedMap((prev) => ({ ...prev, [idx]: !isExpanded(idx, item.outcome) }))}
            />
          )) : <Empty>{r.results.length ? '没有符合筛选条件的用例' : '暂无用例明细'}</Empty>}
        </div>
      </div>
    </div>
  </Frame>
}
