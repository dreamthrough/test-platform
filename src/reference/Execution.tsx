import { useContext, useEffect, useState } from 'react'
import { Platform, Empty, Frame, Icon, Pills, Primary, SearchBox, Stamp, Tag, elapsed, percent } from './Layout'
import { Table } from './Table'
import { api } from '../lib/api'
import { formatDate } from '../lib/formatDate'
import { canRunInEnvironment } from '../lib/environment'
import { isRunPending } from '../lib/reports'
import type { RunRecord, RunSummary, TestEnvironment } from '../types'

const status = (run:RunSummary) => isRunPending(run.status) ? '执行中' : run.status === 'passed' ? '通过' : '失败'
const reportUrl = (id:string) => '#/report-detail/' + id
function download(runs:RunSummary[]) {
  // Only the public totals are exported, never credentials or response bodies.
  const summaries = runs.map(({id,name,environmentName,startedAt,finishedAt,caseTotal,passCount,failCount,skippedCount,status}) =>
    ({id,name,environmentName,startedAt,finishedAt,caseTotal,passCount,failCount,skippedCount,status}))
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([JSON.stringify(summaries,null,2)],{type:'application/json'}))
  link.download = 'reports-' + (runs.length === 1 ? runs[0].id : 'summary') + '.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href),1000)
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
  const [selected,setSelected] = useState('')
  const [page,setPage] = useState(1)
  const matches = runs.filter(r => [r.name,r.id,r.environmentName].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  const rows = matches.filter(r => filter === '全部' || status(r) === filter)
  const pages = Math.max(1,Math.ceil(rows.length / 20))
  const currentPage = Math.min(page,pages)
  const visible = rows.slice((currentPage-1)*20,currentPage*20)
  const current = visible.find(r => r.id === selected) || visible[0]
  const {report,error} = useReport(current?.id)
  const failed = report?.results.filter(r => ['failed','error'].includes(r.outcome))
  return <Frame count={runs.length + ' 份报告 · ' + runs.filter(r => r.failCount).length + ' 份存在失败'} actions={<button className="btn" disabled={!rows.length} onClick={() => download(rows)} title="导出筛选结果摘要 JSON"><Icon name="download"/>导出报告</button>}>
    <div className="split"><div className="stack-4"><div className="card">
      <div className="toolbar"><SearchBox value={query} set={v => {setQuery(v);setPage(1)}} label="搜索报告" placeholder="搜索报告名称或执行编号..."/>
        <Pills labels={['全部','通过','失败',matches.some(r => isRunPending(r.status)) ? '执行中' : '取消']} values={matches.map(status)} value={filter} set={v => {setFilter(v);setPage(1)}}/>
        <span className="grow"/><button className="btn" disabled={!current} onClick={() => download([current])}><Icon name="download" />导出</button>
      </div>
      <Table view="reports" empty={visible.length ? undefined : '暂无匹配的报告'}>{visible.map(r => <tr className="clickable" key={r.id} onClick={() => setSelected(r.id)}>
        <td><button className="strong link-name" title={r.name}>{r.name}</button><span className="sub mono" title={r.environmentName}>{r.id}</span></td>
        <td><span className={'status status--' + (isRunPending(r.status) ? 'run' : r.status === 'passed' ? 'ok' : 'fail')}>{status(r)}</span></td><td className="num">{r.caseTotal}</td><td className="num">{isRunPending(r.status) ? '—' : percent(r.passCount,r.caseTotal)}</td><td>{elapsed(r)}</td><td><Stamp date={r.startedAt}/></td>
        <td className="actions"><a className="btn--link small" href={reportUrl(r.id)}>查看</a></td>
      </tr>)}</Table>
      <div className="row row--between card__body"><span className="small muted">共 {rows.length} 份报告，每页 20 条</span><div className="row"><button className="btn btn--sm" disabled={currentPage===1} onClick={() => setPage(currentPage-1)}>上一页</button><span className="small nums muted">{currentPage} / {pages}</span><button className="btn btn--sm" disabled={currentPage===pages} onClick={() => setPage(currentPage+1)}>下一页</button></div></div>
    </div></div>
    <div className="stack-4">{current ? <><div className="card"><div className="card__head"><div className="card__title">{current.name}</div><Tag value={status(current)}/></div>
      <div className="card__body"><dl className="kv"><dt>报告编号</dt><dd className="mono">{current.id}</dd><dt>执行环境</dt><dd>{current.environmentName}</dd><dt>执行时间</dt><dd>{formatDate(current.startedAt)}</dd><dt>通过 / 失败</dt><dd>{current.passCount} / {current.failCount}</dd><dt>执行耗时</dt><dd>{elapsed(current)}</dd></dl>
      <button className="btn btn--primary" onClick={() => showRun(current.id)}>查看完整报告 / Allure</button></div></div>
      <div className="card"><div className="card__head"><div className="card__title">失败用例</div><span className="topbar__spacer"/><a className="btn--link small" href={reportUrl(current.id)}>全部</a></div>
        {failed?.length ? <ul className="list">{failed.slice(0,8).map((r,i) => <li key={i}><span className="status status--fail"/><span className="t">{r.name}<span>{r.message || r.responseMessage || r.outcome}</span></span></li>)}</ul> : <Empty>{error || (!report ? '正在读取…' : current.failCount ? '暂无失败明细' : '暂无失败用例')}</Empty>}
      </div></> : <div className="card"><Empty>选择报告查看执行结果</Empty></div>}</div>
    </div>
  </Frame>
}

type Run = (ids?:string[]) => Promise<void>
export function ReportDetail({id,onRun,busy,environment}: {id:string;onRun:Run;busy:boolean;environment?:TestEnvironment}) {
  const {notify,showRun,cases} = useContext(Platform)
  const {report:r,error} = useReport(id)
  const copy = async () => {
    try { await navigator.clipboard.writeText(location.href); notify('链接已复制') } catch {notify('请从地址栏复制报告链接')}
  }
  const back = <a className="btn" href="#/reports"><Icon name="arrow-left"/>返回列表</a>
  if (!r) return <Frame onRefresh={copy} actions={back}><Empty>{error || '正在读取执行报告…'}</Empty></Frame>
  const ids = r.results.flatMap(item => item.id && cases.some(c => c.id === item.id && canRunInEnvironment(c,environment?.id)) ? [item.id] : [])
  const retry = (small=false) => <button className={'btn btn--primary' + (small ? ' btn--sm' : '')} disabled={busy || isRunPending(r.status) || !ids.length || ids.length !== r.caseTotal} title="原用例必须都在库中且适用于当前环境" onClick={() => {if (window.confirm('确认使用当前版本在「' + (environment?.name || '未激活环境') + '」重新执行 ' + ids.length + ' 条用例？')) void onRun(ids)}}><Icon name="play" />重新执行</button>
  const times = r.results.flatMap(item => item.durationMs == null ? [] : [item.durationMs])
  const steps = r.results.length===1 ? r.results[0].steps : undefined
  const metrics = {'总用例':r.caseTotal,'通过':r.passCount,'失败':r.failCount,'通过率':percent(r.passCount,r.caseTotal),'平均响应':times.length ? Math.round(times.reduce((a,b)=>a+b,0)/times.length)+' ms' : '—','总耗时':elapsed(r)}
  return <Frame onRefresh={copy} count={r.caseTotal+' 条用例 · '+r.failCount+' 条失败'} desc={[r.name,r.id,r.environmentName,formatDate(r.startedAt)+' 执行'].join(' · ')} actions={<>{back}{retry()}</>}>
    <div className="card"><div className="toolbar"><div className="crumbs small"><a className="muted" href="#/reports">测试报告</a><span className="crumbs__sep">/</span><strong>{id}</strong></div><span className="grow"/><Tag value={status(r)} /><button className="btn btn--sm" onClick={() => download([r])}><Icon name="download"/>导出</button>{retry(true)}</div>
      <div className="case-grid">{Object.entries(metrics).map(([key,value]) => <div key={key}><div className="label">{key}</div><div className="value">{value}</div></div>)}</div>
      {!!steps?.length && <div className="steps-line">{steps.map((step,i) => <span key={i} className={'chip ' + (step.outcome==='passed' ? 'is-done' : step.outcome==='failed' ? 'is-fail' : 'is-idle')}>{step.name} {step.outcome==='passed' ? '✓' : step.outcome==='failed' ? '✗' : '跳过'}</span>)}</div>}
      <Table view="report-detail" empty={!r.results.length ? '暂无用例明细' : undefined}>{r.results.map((item,i) => <tr key={i}>
        <td className="num muted">{String(i+1).padStart(2,'0')}</td><td title={item.name}><span className="strong">{item.name}</span><span className="sub">{item.message}</span></td><td>{r.kind==='suite' ? r.name : '—'}</td>
        <td><Tag value={item.outcome === 'passed' ? '通过' : item.outcome === 'skipped' ? '跳过' : '失败'}/></td><td>{item.durationMs == null ? '—' : item.durationMs+'ms'}</td><td>{item.steps?.length ? item.steps.filter(s => s.outcome === 'passed').length+' / '+item.steps.length : item.expectedStatus ? 'HTTP '+item.expectedStatus : '—'}</td>
        <td className="actions"><button className="btn--link small" onClick={() => showRun(id)}>日志</button></td>
      </tr>)}</Table>
      <div className="toolbar"><button className="btn" onClick={() => showRun(id)}>查看完整报告 / Allure</button><a className="btn" href={'#/agent?report='+id}>在测试 Agent 中查看</a></div>
    </div>
  </Frame>
}

export function DatasetsPage({datasets,onImport}: {datasets:{id:string;name:string;source:string;rowCount:number;updatedAt:string}[];onImport:()=>void}) {
  const [type,setType] = useState('全部')
  const [id,setId] = useState('')
  const rows = type === '前置数据' || type === '全部' ? datasets : []
  const current = rows.find(d => d.id===id) || rows[0]
  return <Frame count={datasets.length+' 个夹具'} actions={<Primary onClick={onImport}>新建夹具</Primary>}>
    <div className="split split--wide"><div className="card"><div className="toolbar"><Pills labels={['全部','前置数据','清理钩子','变量集']} values={datasets.map(() => '前置数据')} value={type} set={setType}/><span className="grow"/><button className="btn" onClick={onImport}><Icon name="plus"/>新建夹具</button></div>
      <Table view="fixtures" empty={!rows.length ? type === '变量集' ? '变量集在测试环境中管理' : type === '清理钩子' ? '当前引擎尚未接入清理钩子' : '导入数据集，准备测试数据' : undefined}>{rows.map(d => <tr key={d.id} className="clickable" onClick={() => setId(d.id)}><td><span className="strong">{d.name}</span><span className="sub">{d.rowCount} 条数据</span></td><td><Tag value="前置数据"/></td><td>生成用例</td><td>—</td><td><Stamp date={d.updatedAt}/></td><td className="actions"><button className="btn--link small">详情</button></td></tr>)}</Table>
      <div className="card__body small muted">共 {rows.length} 个夹具</div>
    </div><div className="stack-4"><div className="card">{current ? <><div className="card__head"><div className="card__title">{current.name}</div><Tag value="前置数据"/></div><div className="card__body"><dl className="kv"><dt>数据来源</dt><dd>{current.source}</dd><dt>数据行数</dt><dd>{current.rowCount}</dd><dt>更新时间</dt><dd>{formatDate(current.updatedAt)}</dd></dl></div></> : <Empty>选择夹具查看详情</Empty>}</div>
      <div className="card"><div className="card__head"><div className="card__title">并行与隔离</div></div><ul className="list"><li><span className="t">前置数据<span>生成用例时可选择导入的数据集。</span></span></li><li><a className="btn--link small" href="#/environment">维护环境变量集</a></li></ul></div>
    </div></div>
  </Frame>
}
