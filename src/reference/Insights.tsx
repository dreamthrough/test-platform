import { useContext, useEffect, useState } from 'react'
import { Empty, Frame, Icon, Method, Platform, Primary, RunDonut, Select, Tag, percent } from './Layout'
import { Bar, Stat, Table } from './Table'
import { Modal } from '../WorkbenchUI'
import { api, jsonBody } from '../lib/api'
import type { AnalyticsTrends, DependencyGraphData, Endpoint, FlowDraftSeed, RunSummary, TestEnvironment, TestFlow } from '../types'

const day = (ms:number) => new Date(ms + 8*3600000).toISOString().slice(0,10)
function average(rows:RunSummary[]) {
  const finished = rows.filter(r=>r.finishedAt)
  const total = finished.reduce((sum,r)=>sum+r.caseTotal,0)
  return total ? (finished.reduce((sum,r)=>sum + Date.parse(r.finishedAt!) - Date.parse(r.startedAt),0)/total/1000).toFixed(2) + ' 秒' : '—'
}
export function OverviewPage({overview,environments,onImport,onGenerate}: {overview:{endpointCount:number;runCount:number};environments:TestEnvironment[];onImport:()=>void;onGenerate:()=>void}) {
  const {cases,runs} = useContext(Platform)
  const [open,setOpen] = useState(true)
  const [range,setRange] = useState(7)
  const [env,setEnv] = useState('')
  const [trends,setTrends] = useState<AnalyticsTrends | null>(null)
  const [qualitySnap, setQualitySnap] = useState<{
    defects: { total: number; open: number; byStatus: Record<string, number> }
    knowledge: { docCount: number; chunkCount: number }
    llmUsage: { totalCalls: number; successRate: number; estTotalTokens: number; avgLatencyMs: number }
    jobs: { queued: number; running: number; failed: number; done: number }
  } | null>(null)
  const [queueSnap, setQueueSnap] = useState<{
    workerMode: string
    maxConcurrentRuns: number
    maxConcurrentRunsPerEnv: number
    queuedCount: number
    runningCount: number
    items: {
      id: string; environmentId: string; runId: string; status: string; workerId?: string | null;
      createdAt: string; startedAt?: string | null; finishedAt?: string | null
    }[]
  } | null>(null)
  const [queueMsg, setQueueMsg] = useState('')
  const loadQueue = () => {
    void api<NonNullable<typeof queueSnap>>('/runs/queue').then(setQueueSnap).catch(() => setQueueSnap(null))
  }
  useEffect(() => {
    const q = new URLSearchParams({ days: String(range) })
    if (env) q.set('environmentName', env)
    void api<AnalyticsTrends>('/analytics/trends?' + q.toString()).then(setTrends).catch(() => setTrends(null))
  }, [range, env, runs.length])
  useEffect(() => {
    void api<typeof qualitySnap>('/analytics/overview').then(setQualitySnap).catch(() => setQualitySnap(null))
    loadQueue()
  }, [runs.length])
  const recoverStuck = async () => {
    try {
      const res = await api<{ recovered: number }>('/runs/queue/recover', jsonBody({}))
      setQueueMsg(res.recovered > 0 ? `已回收 ${res.recovered} 个租约超时任务` : '暂无租约超时卡死任务')
      loadQueue()
    } catch (e) {
      setQueueMsg(e instanceof Error ? e.message : '回收失败')
    }
  }
  const cancelQueued = async (runId: string) => {
    try {
      await api(`/runs/${runId}/cancel`, jsonBody({}))
      setQueueMsg(`已取消排队任务 ${runId}`)
      loadQueue()
    } catch (e) {
      setQueueMsg(e instanceof Error ? e.message : '取消失败')
    }
  }
  const dates = Array.from({length:range},(_,i)=>day(Date.now() - (range-1-i)*86400000))
  const rows = runs.filter(r=>(!env || env===r.environmentName) && dates.includes(day(Date.parse(r.startedAt))))
  const multi = cases.filter(c=>c.method==='FLOW' || c.steps?.length).length
  const total = rows.reduce((n,r)=>n+r.caseTotal,0)
  const pass = rows.reduce((n,r)=>n+r.passCount,0)
  const fail = rows.reduce((n,r)=>n+r.failCount,0)
  const series = dates.map(date=>rows.filter(r=>day(Date.parse(r.startedAt))===date).reduce((n,r)=>n+r.caseTotal,0))
  const high = Math.max(...series)
  const top = Math.max(3,Math.ceil(high/3)*3)
  const points = series.map((n,i)=>[60+i*468/(range-1),168-152*n/top])
  return <Frame>
<section aria-labelledby="flow-title" className="card">
<div className="flow">
<div className="flow__head">
<div>
<h2 id="flow-title" className="flow__title">使用流程</h2>
<p className="flow__desc">首次使用，从导入接口文档开始。</p>
</div>
<button aria-controls="flow-grid" aria-expanded={open} onClick={() => setOpen(!open)} className="flow__toggle">
              {open ? '收起' : '展开'}<Icon name={open ? 'chevron-up' : 'chevron-down'} />
</button>
</div>
<div className="flow__grid" id="flow-grid" style={{display:open ? undefined : 'none'}}>
<div className="flow__step">
<span className="flow__idx">1</span>
<div className="flow__body">
<div className="flow__name">导入接口文档</div>
<p className="flow__meta">上传文件或粘贴在线文档地址。</p>
<div className="flow__acts">
<button className="btn btn--solid" onClick={onImport}>导入文档</button>
</div>
</div>
<span></span>
</div>
<div className="flow__step">
<span className="flow__idx">2</span>
<div className="flow__body">
<div className="flow__name">分析接口依赖</div>
<p className="flow__meta">查看接口间的参数依赖。</p>
<div className="flow__acts">
<a className="flow__link" href="#/dependencies">解析依赖图谱</a>
</div>
</div>
<span></span>
</div>
<div className="flow__step">
<span className="flow__idx">3</span>
<div className="flow__body">
<div className="flow__name">生成测试用例</div>
<p className="flow__meta">选择单个接口或跨接口流程。</p>
<div className="flow__acts">
<a className="flow__link" href="#/cases" onClick={e => { e.preventDefault(); onGenerate() }}>生成单接口用例</a>
<a className="flow__link" href="#/flows">盘点业务流</a>
</div>
</div>
<span></span>
</div>
<div className="flow__step">
<span className="flow__idx">4</span>
<div className="flow__body">
<div className="flow__name">执行与结果</div>
<p className="flow__meta">选择环境运行，逐步核对结果。</p>
<div className="flow__acts">
<a className="flow__link" href="#/plans">运行用例</a>
<a className="flow__link" href="#/reports">查看测试报告</a>
</div>
</div>
<span></span>
</div>
</div>
<a className="flow__foot" href="#/environment">
<Icon name="db" />配置测试环境
          </a>
</div>
</section>    <div className="range" style={{marginTop:'var(--sp-5)'}}><div><div className="range__label">{dates[0]} — {dates[range-1]}</div><div className="range__note">按用例执行开始时间 · 北京时间{overview.runCount>runs.length && ' · 最近 '+runs.length+' 份报告'}</div></div>
      <div className="range__right"><div className="segbar" role="group" aria-label="时间范围">{[7,14,30].map(n=><button key={n} className={'seg'+(n===range?' is-active':'')} aria-pressed={n===range} onClick={()=>setRange(n)}>近 {n} 天</button>)}</div>
        <Select label="测试环境" value={env} set={setEnv}><option value="">全部测试环境</option>{environments.map(e=><option key={e.id}>{e.name}</option>)}</Select>
      </div>
    </div>
<div className="metrics">
<a className="metric metric--blue" href="#/interfaces">
<span className="metric__label">接口数量</span>
<span className="metric__num">{overview.endpointCount}<small>个</small></span>
<span className="metric__foot">当前工作区已登记接口</span>
<span aria-hidden="true" className="metric__jump"><Icon name="arrow-up-right" /></span>
</a>
<a className="metric" href="#/cases">
<span className="metric__label">自动化用例</span>
<span className="metric__num">{cases.length}<small>条</small></span>
<span className="metric__lines">
<span>业务流用例 <b>{multi}</b> 条</span>
<span>单接口用例 <b>{cases.length - multi}</b> 条</span>
<span>启用 {cases.filter(c=>c.enabled).length} · 已验证 {cases.filter(c=>c.verified).length}</span>
</span>
<span aria-hidden="true" className="metric__jump"><Icon name="arrow-up-right" /></span>
</a>
<a className="metric" href="#/reports">
<span className="metric__label">用例执行次数</span>
<span className="metric__num">{total}<small>次</small></span>
<span className="metric__foot">平均耗时 {average(rows)}</span>
<span aria-hidden="true" className="metric__jump"><Icon name="arrow-up-right" /></span>
</a>
<a className="metric metric--ok" href="#/reports">
<span className="metric__label">执行通过率</span>
<span className="metric__num">{percent(pass,pass+fail).replace('%','')}<small>%</small></span>
<span className="metric__foot">通过 <b>{pass}</b> / 已判定 <b>{pass+fail}</b></span>
<span aria-hidden="true" className="metric__jump"><Icon name="arrow-up-right" /></span>
</a>
</div>    <div className="charts" style={{marginTop:16}}><section className="card chart-card">
      <div className="chart-card__head"><div><h2 className="chart-card__title">用例执行趋势</h2><p className="chart-card__sub">单独执行及套件、计划、业务流产生的单条记录</p></div><span className="chart-card__unit">单位：次</span></div>
      <svg className="chart" viewBox="0 0 560 196" preserveAspectRatio="none" role="img" aria-label="用例执行趋势">
        {[0,1,2,3].map(n=><g key={n}><path stroke="#e6e8eb" d={'M36 '+(168-152*n/3)+'H548'}/><text className="axis" x="26" y={172-152*n/3} textAnchor="end">{n*top/3}</text></g>)}
        <polygon points={'60,168 '+points.join(' ')+' 528,168'} fill="#eef2ff"/><polyline points={points.join(' ')} fill="none" stroke="#1d4ed8" strokeWidth="2.5"/>
        {points.map(([x,y],i)=><g key={i}><circle cx={x} cy={y} r="3" stroke="#1d4ed8" strokeWidth="2" fill="white"><title>{dates[i]} · {series[i]} 次</title></circle>{i%Math.ceil(range/7)===0 && <text className="axis" x={x} y="187" textAnchor="middle">{dates[i].slice(5)}</text>}</g>)}
      </svg><div className="legend-dots"><span><i style={{background:'#1d4ed8'}}/>执行次数</span><span className="muted">{high ? '最高 '+dates[series.indexOf(high)].slice(5)+' · '+high+' 次' : '暂无执行记录'}</span></div>
    </section><section className="card chart-card"><div className="chart-card__head"><div><h2 className="chart-card__title">执行结果分布</h2><p className="chart-card__sub">按报告中的通过、失败和其他结果统计</p></div><span className="chart-card__unit">共 {total} 次</span></div>
      <RunDonut run={{passCount:pass,failCount:fail,caseTotal:total}}/>
    </section></div>
    <section className="card chart-card" style={{marginTop:16}}><div className="chart-card__head"><div><h2 className="chart-card__title">环境表现</h2><p className="chart-card__sub">按执行环境对比通过率与平均耗时</p></div><a className="btn--link small" href="#/environment">环境管理</a></div>
      <div style={{marginTop:12}}>{environments.filter(e=> !env || e.name===env).map(e=>{
        const records = rows.filter(r=>r.environmentName===e.name)
        const rate = percent(records.reduce((n,r)=>n+r.passCount,0),records.reduce((n,r)=>n+r.passCount+r.failCount,0))
        return <div className="env-row" key={e.id}><span className="env">{e.name}</span><span className="bar bar--ok"><i style={{width:rate==='—'?0:rate}}/></span><span className="val ok">{rate}</span><span className="val">{average(records)}</span></div>
      })}</div>
    </section>
    {trends && (
      <div className="charts" style={{marginTop:16}}>
        <section className="card chart-card">
          <div className="chart-card__head">
            <div>
              <h2 className="chart-card__title">接口响应耗时 Top（P50 / P95）</h2>
              <p className="chart-card__sub">
                全局 P50：{trends.summary.p50LatencyMs != null ? `${trends.summary.p50LatencyMs} ms` : '—'} ·
                全局 P95：{trends.summary.p95LatencyMs != null ? `${trends.summary.p95LatencyMs} ms` : '—'}
              </p>
            </div>
            <span className="chart-card__unit">近 {range} 天</span>
          </div>
          {trends.slowestEndpoints.length ? (
            <ul className="overview-insight-list">
              {trends.slowestEndpoints.slice(0, 6).map((ep) => (
                <li key={`${ep.method}:${ep.path}`}>
                  <div className="overview-insight-list__main">
                    <div className="overview-insight-list__title">
                      <Method method={ep.method} />
                      <code title={ep.path}>{ep.path}</code>
                    </div>
                    <span className="overview-insight-list__sub">
                      采样 {ep.sampleCount} 次 · 平均 {ep.avgMs}ms · P50 {ep.p50Ms ?? '—'}ms
                    </span>
                  </div>
                  <Tag value={`P95 ${ep.p95Ms ?? ep.maxMs}ms`} />
                </li>
              ))}
            </ul>
          ) : (
            <Empty>近 {range} 天暂无带耗时的接口执行数据</Empty>
          )}
        </section>
        <section className="card chart-card">
          <div className="chart-card__head">
            <div>
              <h2 className="chart-card__title">高频失败与不稳定用例（Flaky）</h2>
              <p className="chart-card__sub">检测到 {trends.summary.flakyCaseCount} 条时好时坏（Flaky）用例</p>
            </div>
            <a className="btn--link small" href="#/cases">用例库</a>
          </div>
          {trends.topFailingCases.length ? (
            <ul className="overview-insight-list">
              {trends.topFailingCases.slice(0, 6).map((item) => (
                <li key={item.caseId || item.name}>
                  <div className="overview-insight-list__main">
                    <div className="overview-insight-list__title">{item.name}</div>
                    <span className="overview-insight-list__sub">
                      {item.method} {item.path} · 失败 {item.failCount}/{item.total} ({item.failRate}%)
                    </span>
                  </div>
                  <Tag value={item.flaky ? '不稳定' : '持续失败'} />
                </li>
              ))}
            </ul>
          ) : (
            <Empty>近 {range} 天无失败用例，整体稳定性良好</Empty>
          )}
        </section>
      </div>
    )}
    {qualitySnap && (
      <div className="metrics" style={{marginTop:16}} aria-label="质量效能与任务监控">
        <div className="metric">
          <span className="metric__label">缺陷跟踪</span>
          <span className="metric__num">{qualitySnap.defects.open}<small>待处理</small></span>
          <span className="metric__foot">累计 {qualitySnap.defects.total} 条缺陷记录</span>
        </div>
        <div className="metric">
          <span className="metric__label">项目知识库</span>
          <span className="metric__num">{qualitySnap.knowledge.chunkCount}<small>分块</small></span>
          <span className="metric__foot">已索引 {qualitySnap.knowledge.docCount} 份 PRD/规则文档</span>
        </div>
        <div className="metric">
          <span className="metric__label">LLM 调用账本</span>
          <span className="metric__num">{qualitySnap.llmUsage.totalCalls}<small>次</small></span>
          <span className="metric__foot">
            ≈ {qualitySnap.llmUsage.estTotalTokens} tokens · 成功率 {qualitySnap.llmUsage.successRate}%
          </span>
        </div>
        <div className="metric">
          <span className="metric__label">执行队列监控</span>
          <span className="metric__num">{qualitySnap.jobs.running + qualitySnap.jobs.queued}<small>活跃</small></span>
          <span className="metric__foot">
            排队 {qualitySnap.jobs.queued} · 运行 {qualitySnap.jobs.running} · 失败 {qualitySnap.jobs.failed}
          </span>
        </div>
      </div>
    )}
    {queueSnap && (
      <section className="card chart-card" style={{marginTop:16}} aria-label="任务队列与 Worker 监控">
        <div className="chart-card__head">
          <div>
            <h2 className="chart-card__title">任务队列与 Worker 监控</h2>
            <p className="chart-card__sub">
              模式：{queueSnap.workerMode} · 全局并发上限 {queueSnap.maxConcurrentRuns} · 单环境并发 {queueSnap.maxConcurrentRunsPerEnv}
              {queueMsg ? ` · ${queueMsg}` : ''}
            </p>
          </div>
          <div className="row" style={{gap:8}}>
            <button type="button" className="btn btn--sm" onClick={() => void recoverStuck()}>回收超时任务</button>
            <button type="button" className="btn btn--sm" onClick={loadQueue}>刷新</button>
          </div>
        </div>
        {queueSnap.items.length ? (
          <ul className="overview-insight-list">
            {queueSnap.items.slice(0, 8).map((job) => (
              <li key={job.id}>
                <div className="overview-insight-list__main">
                  <div className="overview-insight-list__title">
                    <a className="btn--link mono" href={`#/report-detail/${job.runId}`}>{job.runId}</a>
                    <span className="small muted">{job.environmentId}{job.workerId ? ` · Worker ${job.workerId}` : ''}</span>
                  </div>
                  <span className="overview-insight-list__sub">
                    创建 {job.createdAt.slice(0, 19).replace('T', ' ')}
                    {job.finishedAt ? ` · 结束 ${job.finishedAt.slice(11, 19)}` : ''}
                  </span>
                </div>
                <div className="row" style={{gap:8}}>
                  <Tag value={job.status} />
                  {job.status === 'queued' && (
                    <button type="button" className="btn btn--sm" onClick={() => void cancelQueued(job.runId)}>取消排队</button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <Empty>当前无独立 Worker 队列记录（inline 模式下请求在本地进程内直接执行）</Empty>
        )}
      </section>
    )}
  </Frame>
}

export function CoveragePage({endpoints,onGenerate,onSingle}:{endpoints:Endpoint[];onGenerate:()=>void;onSingle:(e:Endpoint)=>void}) {
  const {cases} = useContext(Platform)
  const [service,setService] = useState('')
  const rows = endpoints.map(e=>{
    const linked = cases.filter(c=>c.endpointId===e.id || c.steps?.some(s=>s.endpointId===e.id))
    const expected = linked.flatMap(c=>c.steps?.length ? c.steps.filter(s=>s.endpointId===e.id).map(s=>Number(s.expectedStatus)) : [c.expectedStatus])
    const codes = Object.keys(e.responses || {}).filter(s=>/^\d{3}$/.test(s))
    const fields = e.params.filter(p=>['query','path','header'].includes(p.in))
    const requests = linked.flatMap(c=>c.steps?.length ? c.steps.filter(s=>s.endpointId===e.id) : [c])
    const used = fields.filter(p=>requests.some(r=>Object.hasOwn(r[p.in==='query'?'query':p.in==='header'?'headers':'pathValues'] || {},p.name))).length
    return {e,linked,service:e.tags[0] || '未分组',used,fields:fields.length,errors:expected.filter(s=>s>=400).length,codes:codes.length,hit:codes.filter(code=>expected.includes(Number(code))).length}
  }).sort((a,b)=>a.linked.length-b.linked.length)
  const visible = rows.filter(r=>!service || r.service===service)
  const covered = rows.filter(r=>r.linked.length).length
  const rate = percent(covered,rows.length)
  const sum = (key:'codes'|'hit'|'fields'|'used')=>rows.reduce((n,r)=>n+r[key],0)
  return <Frame count={rows.length+' 个接口 · 覆盖率 '+rate} actions={<Primary icon="sparkle" onClick={onGenerate}>生成补充用例</Primary>}>
    <div className="stack-4"><div className="stats">
      <Stat label="接口覆盖率" value={rate.replace('%','')} unit="%" foot={'目标 90%，还差 '+Math.max(0,Math.ceil(rows.length*.9)-covered)+' 个接口'}/>
      <Stat label="参数覆盖" value={percent(sum('used'),sum('fields')).replace('%','')} unit="%" foot="用例中配置的路径、查询、请求头参数"/>
      <Stat label="异常路径覆盖" value={percent(rows.filter(r=>r.errors).length,rows.length).replace('%','')} unit="%" foot="含预期 4xx 或 5xx 的接口"/>
      <Stat label="状态码覆盖" value={sum('hit')} unit={' / '+sum('codes')} foot="接口文档声明的 HTTP 状态码"/>
    </div><div className="card"><div className="card__head"><div className="card__title">按接口查看覆盖率</div><span className="grow"/><Select label="服务" value={service} set={setService}><option value="">全部服务</option>{[...new Set(rows.map(r=>r.service))].map(v=><option key={v}>{v}</option>)}</Select><button className="btn btn--sm" onClick={()=>visible[0] ? onSingle(visible[0].e) : onGenerate()}>去补用例</button></div>
      <Table view="coverage" empty={visible.length ? undefined : '导入接口文档后查看覆盖率'}>{visible.map(r=><tr key={r.e.id} className="clickable" onClick={()=>onSingle(r.e)}><td><Method method={r.e.method}/> <button className="link-name strong" title="生成补充用例">{r.e.path}</button><span className="sub mono">{r.e.summary}</span></td><td>{r.service}</td><td>{r.linked.length}</td><td>{percent(r.used,r.fields)}</td><td>{r.errors} 条</td><td title="当前接口已覆盖的文档状态码比例"><Bar value={percent(r.hit,r.codes)}/></td></tr>)}</Table>
    </div></div>
  </Frame>
}

export function DependenciesPage({flows,endpoints,onCreate,onCreateDraft,onEdit}:{flows:TestFlow[];endpoints:Endpoint[];onCreate:()=>void;onCreateDraft:(draft:FlowDraftSeed)=>void;onEdit:(f:TestFlow)=>void}) {
  const {notify} = useContext(Platform)
  const [mode,setMode] = useState<'auto'|'flows'>('auto')
  const [graph,setGraph] = useState<DependencyGraphData|null>(null)
  const [loading,setLoading] = useState(false)
  const [building,setBuilding] = useState('')
  const [moduleFilter,setModuleFilter] = useState('')
  const [search,setSearch] = useState('')
  const [edgeFilter,setEdgeFilter] = useState<'data'|'all'>('data')
  const [selectedNodeId,setSelectedNodeId] = useState('')
  const [id,setId] = useState('')
  const [index,setIndex] = useState(0)

  useEffect(() => {
    let active = true
    setLoading(true)
    void api<DependencyGraphData>('/dependencies/graph')
      .then((data) => {
        if (!active) return
        setGraph(data)
        setSelectedNodeId((cur) => (cur && data.nodes.some((n) => n.id === cur)) ? cur : (data.nodes.find((n) => n.dataInCount > 0)?.id || data.nodes[0]?.id || ''))
      })
      .catch(() => { if (active) setGraph(null) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [endpoints.length, flows.length])

  const buildFromTarget = async (targetEndpointId: string, label?: string) => {
    if (building) return
    setBuilding(targetEndpointId)
    try {
      const draft = await api<FlowDraftSeed>('/dependencies/build-flow', jsonBody({ targetEndpointId, includePrerequisites: true }))
      notify(`已根据依赖图谱生成「${draft.name}」（${draft.steps.length} 步，自动串联 ${draft.wires?.length || 0} 处变量）`)
      onCreateDraft(draft)
    } catch (reason) {
      notify(reason instanceof Error ? reason.message : `生成${label || ''}流程失败`)
    } finally {
      setBuilding('')
    }
  }

  const buildFromChain = async (endpointIds: string[], name: string, key: string) => {
    if (building) return
    setBuilding(key)
    try {
      const draft = await api<FlowDraftSeed>('/dependencies/build-flow', jsonBody({ endpointIds, includePrerequisites: true, name }))
      notify(`已按推荐链路生成「${draft.name}」（${draft.steps.length} 步，自动串联 ${draft.wires?.length || 0} 处变量）`)
      onCreateDraft(draft)
    } catch (reason) {
      notify(reason instanceof Error ? reason.message : '生成推荐流程失败')
    } finally {
      setBuilding('')
    }
  }

  const allNodes = graph?.nodes || []
  const allEdges = graph?.edges || []
  const visibleNodes = allNodes.filter((n) => {
    if (moduleFilter && n.module !== moduleFilter) return false
    const q = search.trim().toLowerCase()
    if (q && !`${n.method} ${n.path} ${n.summary} ${n.module}`.toLowerCase().includes(q)) return false
    if (!moduleFilter && !q && edgeFilter === 'data') {
      return n.isLogin || n.dataInCount > 0 || n.dataOutCount > 0
    }
    return true
  }).slice(0, 36)
  const visibleNodeIds = new Set(visibleNodes.map((n) => n.id))
  const visibleEdges = allEdges.filter((e) => {
    if (!visibleNodeIds.has(e.from) || !visibleNodeIds.has(e.to)) return false
    if (edgeFilter === 'data' && e.kind === 'auth') return false
    return true
  })

  const activeNode = allNodes.find((n) => n.id === selectedNodeId) || visibleNodes[0] || allNodes[0]
  const nodeById = new Map(allNodes.map((n) => [n.id, n]))
  const upstreamEdges = activeNode ? allEdges.filter((e) => e.to === activeNode.id) : []
  const downstreamEdges = activeNode ? allEdges.filter((e) => e.from === activeNode.id) : []

  const layerMap = new Map<number, typeof visibleNodes>()
  for (const node of visibleNodes) {
    const arr = layerMap.get(node.layer) || []
    arr.push(node)
    layerMap.set(node.layer, arr)
  }
  const sortedLayers = [...layerMap.keys()].sort((a, b) => a - b)
  const nodePos = new Map<string, { x: number; y: number }>()
  const NODE_W = 176, NODE_H = 66, COL_GAP = 54, ROW_GAP = 22
  let maxRows = 1
  sortedLayers.forEach((layer, colIdx) => {
    const colNodes = layerMap.get(layer) || []
    maxRows = Math.max(maxRows, colNodes.length)
    colNodes.forEach((n, rowIdx) => {
      nodePos.set(n.id, { x: 20 + colIdx * (NODE_W + COL_GAP), y: 24 + rowIdx * (NODE_H + ROW_GAP) })
    })
  })
  const svgW = Math.max(760, sortedLayers.length * (NODE_W + COL_GAP) + 20)
  const svgH = Math.max(360, maxRows * (NODE_H + ROW_GAP) + 48)

  const flow = flows.find(f=>f.id===id) || flows[0]
  const steps = flow?.steps || []
  const item = steps[index] || steps[0]
  const flowAnalysis = flow && graph?.flowAnalysis ? graph.flowAnalysis[flow.id] : undefined
  const flowDataEdges = flowAnalysis?.dataEdges || []
  const flowRisks = flowAnalysis?.risks || []
  const stats = graph?.stats
  const headerCount = stats
    ? `${stats.nodeCount} 个接口 · ${stats.dataEdgeCount} 条数据依赖 · ${stats.authEdgeCount} 条鉴权依赖`
    : '正在解析接口依赖…'

  const openEndpointDetail = (endpointId?: string | null) => {
    if (!endpointId) {
      location.hash = '/interfaces'
      return
    }
    location.hash = '/interfaces?endpoint=' + encodeURIComponent(endpointId)
  }

  const endpointDetailHref = (endpointId?: string | null) => (
    endpointId ? '#/interfaces?endpoint=' + encodeURIComponent(endpointId) : '#/interfaces'
  )

  const resolveStepEndpointId = (step?: TestFlow['steps'][number]) => {
    if (!step) return null
    if (step.endpointId && endpoints.some((e) => e.id === step.endpointId)) return step.endpointId
    return endpoints.find((e) => e.method === step.method && e.path === step.path)?.id || step.endpointId || null
  }
  const stepPos = (i: number) => {
    const row = Math.floor(i / 3), reverse = row % 2, col = reverse ? 2 - i % 3 : i % 3
    return { x: 28 + 250 * col, y: 56 + 146 * row, row, reverse, col }
  }

  return <Frame count={headerCount} actions={
    <div className="row" style={{gap:8}}>
      {activeNode && mode === 'auto' && <Primary icon="sparkle" disabled={!!building} onClick={() => void buildFromTarget(activeNode.id, activeNode.summary)}>{building === activeNode.id ? '正在编排…' : '以选中接口生成流程'}</Primary>}
      <button className="btn" onClick={onCreate}><Icon name="flow"/>空白新建流程</button>
    </div>
  }>
    <div className="split split--wide">
      <div className="stack-4">
        <div className="card">
          <div className="card__head">
            <div className="row" style={{gap:8, flexWrap:'wrap'}}>
              <div className="dep-mode-tabs" role="tablist">
                <button type="button" role="tab" aria-selected={mode === 'auto'} className={'tab' + (mode === 'auto' ? ' is-active' : '')} onClick={() => setMode('auto')}>接口依赖图谱（自动解析）</button>
                <button type="button" role="tab" aria-selected={mode === 'flows'} className={'tab' + (mode === 'flows' ? ' is-active' : '')} onClick={() => setMode('flows')}>已有业务流分析 ({flows.length})</button>
              </div>
            </div>
            <span className="topbar__spacer"/>
            {mode === 'auto' ? <div className="row" style={{gap:6, flexWrap:'wrap'}}>
              <input className="dep-search-input" type="search" placeholder="筛选路径/名称…" value={search} onChange={(e) => setSearch(e.target.value)} />
              <Select label="模块" value={moduleFilter} set={setModuleFilter}>
                <option value="">核心依赖链路</option>
                {(graph?.modules || []).map((m) => <option key={m} value={m}>{m}</option>)}
              </Select>
              <Select label="边类型" value={edgeFilter} set={(v) => setEdgeFilter(v as 'data'|'all')}>
                <option value="data">数据 + 生命周期</option>
                <option value="all">含鉴权依赖</option>
              </Select>
            </div> : <Select label="业务流程" value={flow?.id || ''} set={v=>{setId(v);setIndex(0)}}>{flows.map(f=><option key={f.id} value={f.id}>{f.name}</option>)}{!flow && <option>暂无流程</option>}</Select>}
          </div>

          <div className="card__body">
            {mode === 'auto' ? (
              loading && !graph ? <Empty>正在解析接口文档依赖关系…</Empty> :
              visibleNodes.length ? <>
                <div className="graph dep-graph-scroll">
                  <svg viewBox={`0 0 ${svgW} ${svgH}`} width={svgW} height={svgH} role="group" aria-label="自动解析接口依赖图">
                    <defs>
                      <marker id="dep-arr-data" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 10 5 0 10z" fill="#c25e00"/></marker>
                      <marker id="dep-arr-auth" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 10 5 0 10z" fill="#3b82f6"/></marker>
                      <marker id="dep-arr-life" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 10 5 0 10z" fill="#94a3b8"/></marker>
                    </defs>
                    {visibleEdges.map((ed, idx) => {
                      const a = nodePos.get(ed.from), b = nodePos.get(ed.to)
                      if (!a || !b) return null
                      const highlight = activeNode && (ed.from === activeNode.id || ed.to === activeNode.id)
                      const x1 = a.x + NODE_W, y1 = a.y + NODE_H / 2
                      const x2 = b.x, y2 = b.y + NODE_H / 2
                      const dx = Math.max(36, Math.abs(x2 - x1) * 0.45)
                      const pathD = x2 >= x1
                        ? `M${x1} ${y1} C${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`
                        : `M${a.x + NODE_W / 2} ${a.y + NODE_H} C${a.x + NODE_W / 2} ${a.y + NODE_H + 36}, ${b.x + NODE_W / 2} ${b.y - 36}, ${b.x + NODE_W / 2} ${b.y}`
                      const color = ed.kind === 'data' ? '#c25e00' : ed.kind === 'auth' ? '#3b82f6' : '#94a3b8'
                      const marker = ed.kind === 'data' ? 'url(#dep-arr-data)' : ed.kind === 'auth' ? 'url(#dep-arr-auth)' : 'url(#dep-arr-life)'
                      return <g key={`${ed.from}-${ed.to}-${ed.label}-${idx}`} opacity={activeNode && !highlight ? 0.25 : 0.92}>
                        <path d={pathD} fill="none" stroke={color} strokeWidth={highlight ? 2.1 : 1.3} strokeDasharray={ed.kind === 'auth' ? '4 3' : undefined} markerEnd={marker} />
                        {highlight && ed.kind === 'data' && <text x={(x1 + x2) / 2} y={(y1 + y2) / 2 - 5} fontSize="10.5" fill="#9a3412" textAnchor="middle" fontFamily="Menlo,monospace">{ed.label}</text>}
                      </g>
                    })}
                    {visibleNodes.map((n) => {
                      const pos = nodePos.get(n.id)!
                      const isSel = activeNode?.id === n.id
                      const isRelated = activeNode && (upstreamEdges.some((e) => e.from === n.id) || downstreamEdges.some((e) => e.to === n.id))
                      return <g key={n.id} transform={`translate(${pos.x} ${pos.y})`} role="button" tabIndex={0} style={{cursor:'pointer'}}
                        opacity={activeNode && !isSel && !isRelated ? 0.55 : 1}
                        onClick={() => setSelectedNodeId(n.id)} onKeyDown={(e) => { if (e.key === 'Enter') setSelectedNodeId(n.id) }}>
                        <rect width={NODE_W} height={NODE_H} rx="8" fill={isSel ? '#eef6f3' : n.isLogin ? '#eff6ff' : '#ffffff'} stroke={isSel ? '#276e57' : isRelated ? '#c25e00' : '#d5d9de'} strokeWidth={isSel ? 2 : 1.2} />
                        <title>{`${n.method} ${n.path} · ${n.summary}（点击节点选中，点击 URL 路径进入接口详情）`}</title>
                        <text x="10" y="21" fontSize="11.5" fill={n.method === 'POST' ? '#0f6b48' : n.method === 'DELETE' ? '#b91c1c' : '#1d4ed8'} fontFamily="Menlo,monospace" fontWeight="700" className="dep-node-link" onClick={(e) => { e.stopPropagation(); openEndpointDetail(n.id) }}>{`${n.method} ${n.path}`.slice(0, 22)}</text>
                        <text x="10" y="40" fontSize="12" fill="#1f2328">{n.summary.slice(0, 12)}</text>
                        <text x="10" y="56" fontSize="10.5" fill="#6b7280">{n.module} · 入{n.dataInCount}/出{n.dataOutCount}</text>
                      </g>
                    })}
                  </svg>
                </div>
                <div className="row small muted" style={{gap:14, marginTop:8, flexWrap:'wrap'}}>
                  <span style={{color:'#c25e00'}}>→ 数据传递（字段匹配）</span>
                  <span style={{color:'#3b82f6'}}>⇢ 鉴权依赖（Bearer）</span>
                  <span>→ 资源生命周期</span>
                  <span>点击任意节点查看上下游并一键生成前置完整流程</span>
                </div>
              </> : <Empty>当前筛选条件无匹配接口，可切换模块或清空搜索词</Empty>
            ) : (
              steps.length ? <>
                <div className="graph"><svg viewBox={'0 0 760 '+Math.max(420,Math.ceil(steps.length/3)*146+75)} width="100%" role="group" aria-label="业务流依赖图">
                  <defs>{['#8a9099','#b45309'].map((c,i)=><marker id={'arrow'+i} key={i} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 10 5 0 10z" fill={c}/></marker>)}</defs>
                  {steps.map((s,i)=>{
                    const { x, y, reverse } = stepPos(i)
                    const directData = flowDataEdges.some((e) => e.fromStep === i && e.toStep === i + 1)
                    return <g key={i} transform={'translate('+x+' '+y+')'} role="button" tabIndex={0} onClick={()=>setIndex(i)} onKeyDown={e=>{if(e.key==='Enter') setIndex(i)}} style={{cursor:'pointer'}}>
                      {i<steps.length-1 && <path d={i%3===2?'M99 80v66':reverse?'M0 40h-52':'M198 40h52'} stroke={directData?'#b45309':'#8a9099'} strokeWidth="1.5" markerEnd={'url(#arrow'+(directData?1:0)+')'}/>}
                      <rect width="198" height="80" rx="10" fill={i===index?'#eef2ff':'#fafbfc'} stroke={i===index?'#1d4ed8':'#d5d9de'}/>
                      <title>{s.method} {s.path} · {s.name}（点击节点选中，点击 URL 路径进入接口详情）</title>
                      <text x="14" y="26" fontSize="13" fill="#0f6b48" fontFamily="Menlo,monospace" fontWeight="700" className="dep-node-link" onClick={(e) => { e.stopPropagation(); openEndpointDetail(resolveStepEndpointId(s)) }}>{(s.method+' '+s.path).slice(0,21)}</text>
                      <text x="14" y="48" fontSize="13" fill="#1f2328">{s.name.slice(0,12)}</text>
                      <text x="14" y="66" fontSize="11" fill="#6b7280">步骤 {i+1} · {i===index?'当前选中':'HTTP '+s.expectedStatus}</text>
                    </g>
                  })}
                  {flowDataEdges.filter((e) => e.toStep !== e.fromStep + 1).map((e, idx) => {
                    const a = stepPos(e.fromStep), b = stepPos(e.toStep)
                    const x1 = a.x + 99, y1 = a.y + 8
                    const x2 = b.x + 99, y2 = b.y + 8
                    const cy = Math.min(y1, y2) - 34 - (idx % 3) * 14
                    return <g key={`cross-${idx}`}>
                      <path d={`M${x1} ${y1} Q${(x1 + x2) / 2} ${cy}, ${x2} ${y2}`} fill="none" stroke="#b45309" strokeWidth="1.6" strokeDasharray="5 3" markerEnd="url(#arrow1)" />
                      <text x={(x1 + x2) / 2} y={cy + 10} fontSize="10.5" fill="#9a3412" textAnchor="middle" fontFamily="Menlo,monospace">{e.variable}</text>
                    </g>
                  })}
                </svg></div>
                <div className="row small muted" style={{gap:14}}><span>→ 调用顺序</span><span style={{color:'var(--warning)'}}>→ 相邻数据传递</span><span style={{color:'var(--warning)'}}>⇢ 跨步骤数据传递（标注变量名）</span></div>
              </> : <div className="empty"><span className="empty__icon"><Icon name="graph"/></span><p className="empty__title">暂无业务流程</p><p className="empty__desc">可切换到「接口依赖图谱（自动解析）」一键生成流程，或手动新建。</p><div className="empty__actions"><button className="btn" onClick={() => setMode('auto')}>查看自动解析图谱</button><button className="btn" onClick={onCreate}>新建流程</button></div></div>
            )}
          </div>
        </div>

        {mode === 'auto' && (graph?.recommendedFlows?.length || 0) > 0 && <div className="card">
          <div className="card__head">
            <div>
              <div className="card__title">系统自动发现的推荐业务链路</div>
              <div className="card__sub">基于接口文档的字段生产/消费与资源生命周期自动反推，点击即可一键生成带变量串联的业务流程</div>
            </div>
          </div>
          <ul className="list">
            {graph!.recommendedFlows.map((rec) => <li key={rec.id} className="dep-rec-row">
              <div className="dep-rec-info">
                <div className="row" style={{gap:6, alignItems:'center'}}>
                  <strong>{rec.name}</strong>
                  <Tag value={rec.kind === 'e2e' ? '端到端链路' : '增删改查闭环'} />
                </div>
                <span className="sub">{rec.description}</span>
                <div className="dep-rec-chain">{rec.stepsPreview.map((s, idx) => <span key={idx}>{idx > 0 ? ' → ' : ''}<a className="dep-inline-link" href={endpointDetailHref(rec.endpointIds[idx])} title={`查看「${s.summary}」接口详情`}><code>{s.method} {s.path}</code></a></span>)}</div>
              </div>
              <button type="button" className="btn btn--primary btn--sm" disabled={!!building} onClick={() => void buildFromChain(rec.endpointIds, rec.name, rec.id)}>
                {building === rec.id ? '生成中…' : '一键生成流程'}
              </button>
            </li>)}
          </ul>
        </div>}
      </div>

      <div className="stack-4">
        {mode === 'auto' ? <>
          <div className="card">
            <div className="card__head">
              <div className="card__title">{activeNode ? <a className="dep-title-link" href={endpointDetailHref(activeNode.id)} title="进入接口详情页">{`${activeNode.method} ${activeNode.path}`}</a> : '接口详情'}</div>
              <span className="grow"/>
              <Tag value="当前选中"/>
            </div>
            <div className="card__body">
              {activeNode ? <>
                <p style={{margin:'0 0 10px', fontSize:13, color:'var(--muted)'}}>{activeNode.summary} · 模块：{activeNode.module}</p>
                <dl className="kv">
                  <dt>上游依赖 ({upstreamEdges.length})</dt>
                  <dd>{upstreamEdges.length ? upstreamEdges.slice(0, 6).map((e, i) => {
                    const src = nodeById.get(e.from)
                    return <div key={i} className="dep-edge-pill" onClick={() => setSelectedNodeId(e.from)}>
                      <div><a className="dep-inline-link" href={endpointDetailHref(e.from)} onClick={(ev) => ev.stopPropagation()} title="点击 URL 进入该接口详情页"><code>{src ? `${src.method} ${src.path}` : e.from}</code></a>{src?.summary ? <small style={{color:'#6d7e83'}}> · {src.summary}</small> : null}</div>
                      <span>{e.kind === 'data' ? `传递 ${e.label} (${e.pointer} → ${e.targetParam})` : e.label}</span>
                    </div>
                  }) : '无前置依赖（入口接口）'}</dd>
                  <dt>下游消费 ({downstreamEdges.length})</dt>
                  <dd>{downstreamEdges.length ? downstreamEdges.slice(0, 6).map((e, i) => {
                    const dst = nodeById.get(e.to)
                    return <div key={i} className="dep-edge-pill" onClick={() => setSelectedNodeId(e.to)}>
                      <div><a className="dep-inline-link" href={endpointDetailHref(e.to)} onClick={(ev) => ev.stopPropagation()} title="点击 URL 进入该接口详情页"><code>{dst ? `${dst.method} ${dst.path}` : e.to}</code></a>{dst?.summary ? <small style={{color:'#6d7e83'}}> · {dst.summary}</small> : null}</div>
                      <span>{e.kind === 'data' ? `消费 ${e.label}` : e.label}</span>
                    </div>
                  }) : '暂无下游依赖'}</dd>
                  <dt>可提取产出</dt>
                  <dd>{activeNode.outputs.length ? activeNode.outputs.map((o) => `${o.varName}(${o.pointer})`).join('、') : '—'}</dd>
                </dl>
                <hr className="divider" style={{marginBlock:14}}/>
                <div className="stack-4">
                  <button type="button" className="btn btn--primary" disabled={!!building} onClick={() => void buildFromTarget(activeNode.id, activeNode.summary)}>
                    <Icon name="sparkle"/>{building === activeNode.id ? '正在反推并串联…' : '以此接口为终点生成流程'}
                  </button>
                  <a className="btn" href={endpointDetailHref(activeNode.id)}><Icon name="api"/>查看接口详情</a>
                  <a className="btn" href={`#/cases?endpoint=${encodeURIComponent(activeNode.id)}`}><Icon name="list"/>查看关联用例</a>
                </div>
              </> : <Empty>点击左侧图谱节点查看依赖详情</Empty>}
            </div>
          </div>
        </> : <>
          <div className="card">
            <div className="card__head"><div className="card__title">{item ? <a className="dep-title-link" href={endpointDetailHref(resolveStepEndpointId(item))} title="进入接口详情页">{item.method+' '+item.path}</a> : '接口详情'}</div><span className="grow"/><Tag value="当前选中"/></div>
            <div className="card__body"><dl className="kv">
              <dt>上游步骤</dt><dd>{steps[index-1] ? <>{steps[index-1].name} <a className="dep-inline-link" href={endpointDetailHref(resolveStepEndpointId(steps[index-1]))}><code>{steps[index-1].method} {steps[index-1].path}</code></a></> : '—'}</dd>
              <dt>下游步骤</dt><dd>{steps[index+1] ? <>{steps[index+1].name} <a className="dep-inline-link" href={endpointDetailHref(resolveStepEndpointId(steps[index+1]))}><code>{steps[index+1].method} {steps[index+1].path}</code></a></> : '—'}</dd>
              <dt>提取变量</dt><dd>{item?.captures?.map(c=>`${c.name}(${c.pointer})`).join('、') || '—'}</dd>
              <dt>跨步传递</dt><dd>{flowDataEdges.filter((e) => e.fromStep === index || e.toStep === index).map((e) => `步骤${e.fromStep+1}→步骤${e.toStep+1}: ${e.variable}`).join('；') || '—'}</dd>
            </dl><hr className="divider" style={{marginBlock:16}}/>
              <div className="stack-4"><a className="btn" href={endpointDetailHref(resolveStepEndpointId(item))}><Icon name="api"/>查看接口详情</a><a className="btn btn--primary" href={item?.endpointId?'#/cases?endpoint='+encodeURIComponent(item.endpointId):'#/cases'}><Icon name="list"/>查看关联用例</a>{flow && <button className="btn" onClick={()=>onEdit(flow)}>编辑当前流程</button>}</div></div>
          </div>
          <div className="card">
            <div className="card__head"><div className="card__title">依赖与阻塞风险诊断</div><span className="grow"/><Tag value={flowRisks.length ? `${flowRisks.length} 项提示` : '健康'}/></div>
            {flowRisks.length ? <ul className="list">
              {flowRisks.map((risk, i) => <li key={i}>
                <Tag value={risk.severity === 'error' ? '阻塞' : risk.severity === 'warning' ? '路径异常' : '提醒'} />
                <span>{risk.message}</span>
              </li>)}
            </ul> : <Empty>{flow ? '变量传递、提取路径与接口定义均校验通过' : '暂无分析结果'}</Empty>}
          </div>
        </>}
      </div>
    </div>
  </Frame>
}

const defaultSpec = {
  "rules": [
    [
      "HTTP 状态码断言",
      "按接口定义的预期状态码校验，失败直接判定用例失败",
      "必选"
    ],
    [
      "响应包裹路径规范",
      "业务字段位于 $.data.* 下（统一外层 {code, message, data, traceId}），编写 JSONPath 断言必须使用 $.data.<字段名>（如 $.data.city），避免误写根路径",
      "必选"
    ],
    [
      "业务码断言",
      "正向场景校验 $.code == 0（或文档声明成功码），失败场景按文档校验对应错误业务码（如 10001/10002/20003/20004/20005/10051）",
      "必选"
    ],
    [
      "失败用例错误码全覆盖",
      "失败/异常用例必须完整覆盖接口文档 responses 中声明的所有 400/401/403/500 状态码与触发条件（含非法 JSON 语法、损坏 multipart 与故障注入契约）",
      "必选"
    ],
    [
      "用例生成去重规范",
      "追加生成或 AI 自动匹配前先核对目标接口已有用例，禁止仅更换测试值或措辞重复创建相同校验条件",
      "必选"
    ],
    [
      "响应体 schema 校验",
      "必填字段存在、类型一致、枚举值与边界在范围内",
      "必选"
    ],
    [
      "响应时间断言",
      "业务接口 P95 不超过 800ms",
      "建议"
    ],
    [
      "幂等性校验",
      "重复提交同一请求，结果一致且不产生重复数据",
      "建议"
    ]
  ],
  "sections": [
    {
      "title": "用例命名规范",
      "fields": [
        [
          "命名格式",
          "[模块] 动作_场景_预期"
        ],
        [
          "示例",
          "[认证] 用户登录_账号为空字符串_返回 400 (code=10001)"
        ],
        [
          "用例分层",
          "冒烟（P0）/ 核心（P1）/ 边界与异常（P2）"
        ],
        [
          "默认启用",
          "P0、P1 默认启用；5xx 故障注入契约用例默认关闭按需启用"
        ]
      ]
    },
    {
      "title": "数据与环境规范",
      "fields": [
        [
          "特殊账号占位",
          "账号禁用（403/20005）使用 ${disabled_account}、账号锁定（403/20004）使用 ${locked_account}，禁止写入真实账号凭据"
        ],
        [
          "多文档消歧",
          "同时存在内置演示文档与真实导入文档重名路径时，优先采用真实导入文档定义"
        ],
        [
          "数据隔离",
          "用例数据使用虚构测试值或 autotest_ 前缀，避免污染真实数据"
        ],
        [
          "敏感字段",
          "密码、Token、手机号、身份证等在报告与记忆中脱敏或通过环境变量注入"
        ]
      ]
    }
  ]
}
export function SpecPage() {
  const {cases,notify} = useContext(Platform)
  const [spec,setSpec] = useState<typeof defaultSpec>(defaultSpec)
  const [draft,setDraft] = useState<{section:number;values:string[]}>()
  const [saving,setSaving] = useState(false)
  const [syncing,setSyncing] = useState(false)

  useEffect(() => {
    let active = true
    void api<typeof defaultSpec>('/spec-rules').then((data) => {
      if (active && Array.isArray(data.rules) && Array.isArray(data.sections)) setSpec({ rules: data.rules, sections: data.sections })
    }).catch(() => undefined)
    return () => { active = false }
  }, [])

  const persistSpec = async (next: typeof defaultSpec, message: string) => {
    setSaving(true)
    try {
      const saved = await api<typeof defaultSpec>('/spec-rules', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(next),
      })
      setSpec({ rules: saved.rules, sections: saved.sections })
      setDraft(undefined)
      notify(message)
    } catch (error) {
      notify(error instanceof Error ? error.message : '无法保存规范')
    } finally {
      setSaving(false)
    }
  }

  const save = async () => {
    if (!draft || saving) return
    const next = structuredClone(spec)
    if (draft.section>=0) next.rules[draft.section]=draft.values
    else next.sections[-draft.section-1].fields.forEach((field,i)=>field[1]=draft.values[i])
    await persistSpec(next, '团队测试规范已保存，后续生成与编写用例将自动遵循')
  }

  const removeRule = async (idx: number) => {
    if (saving || !window.confirm(`确定删除规范「${spec.rules[idx]?.[0]}」吗？`)) return
    const next = structuredClone(spec)
    next.rules.splice(idx, 1)
    await persistSpec(next, '已删除该条测试规范')
  }

  const syncFromMemories = async () => {
    if (syncing) return
    setSyncing(true)
    try {
      const res = await api<typeof defaultSpec & { addedCount: number; memoryCount: number }>('/spec-rules/sync-memories', { method: 'POST' })
      setSpec({ rules: res.rules, sections: res.sections })
      notify(res.addedCount > 0 ? `已从项目记忆同步 ${res.addedCount} 条新规范` : `已检查 ${res.memoryCount} 条项目记忆，规范均已同步`)
    } catch (error) {
      notify(error instanceof Error ? error.message : '同步项目记忆失败')
    } finally {
      setSyncing(false)
    }
  }

  const missing = cases.filter(c=>!c.expectedStatus || !/^\[.+?\]/.test(c.name))
  return <Frame count={spec.rules.length+' 条规范 · '+missing.length+' 条用例需复核'} actions={<div className="row" style={{gap:8}}>
    <button type="button" className="btn" disabled={syncing} onClick={() => void syncFromMemories()}><Icon name="sparkle"/>{syncing ? '正在同步…' : '从项目记忆同步'}</button>
    <Primary onClick={()=>setDraft({section:spec.rules.length,values:['','','必选']})}>新增规范</Primary>
  </div>}>
    <div className="spec-enforcement-banner">
      <strong>规范已自动生效：</strong>这里的必选与建议规范会自动注入「AI / Schema 生成测试用例」「AI 生成流程」以及「用例编辑实时校验」，确保生成和编写的用例严格遵守团队约定。
    </div>
    <div className="split split--wide"><div className="stack-4"><div className="card"><div className="card__head"><div className="card__title">全局断言与生成规范</div><span className="card__sub">项目级团队测试规范，已与项目记忆和用例生成打通</span></div>
      <ul className="list">{spec.rules.map(([title,desc,level],i)=><li key={i}><span className={'tag '+(level==='必选'?'tag--ok':'tag--warn')}>{level}</span><span className="t">{title}<span>{desc}</span></span><div className="row" style={{gap:6}}><button className="btn--link small" onClick={()=>setDraft({section:i,values:[title,desc,level]})}>编辑</button><button className="btn--link small danger-text" onClick={()=>void removeRule(i)}>删除</button></div></li>)}</ul>
    </div>{spec.sections.map(({title,fields},i)=><div className="card" key={title}><div className="card__head"><div className="card__title">{title}</div><span className="topbar__spacer"/><button className="btn btn--sm" onClick={()=>setDraft({section:-i-1,values:fields.map(f=>f[1])})}>编辑</button></div>
      <div className="card__body"><dl className="kv">{fields.flatMap(([key,value])=>[<dt key={key}>{key}</dt>,<dd key={key+'-value'}>{value}</dd>])}</dl></div>
    </div>)}</div>
    <div className="stack-4"><div className="card"><div className="card__head"><div className="card__title">规范达标情况</div></div><div className="stack-4 card__body">
      {['状态码断言覆盖','带服务前缀','已验证用例'].map((name,i)=><div key={name}><div className="small">{name}</div><Bar value={percent(cases.filter(c=>i===0 ? c.expectedStatus : i===1 ? /^\[.+?\]/.test(c.name) : c.verified).length,cases.length)}/></div>)}
    </div></div><div className="card"><div className="card__head"><div className="card__title">待复核用例</div><span className="grow"/><span className="small muted">{missing.length} 条</span></div><ul className="list">{missing.slice(0,8).map(c=><li key={c.id}><span className="tag tag--warn">{c.expectedStatus?'命名':'断言'}</span><a className="t" href={'#/cases?selected='+c.id}>{c.name}<span>{c.expectedStatus?'未带服务前缀':'未配置预期状态码'}</span></a></li>)}</ul></div></div></div>
    {draft && <Modal title="测试规范" subtitle="修改会保存到服务端，并在用例生成与编写时立即生效。" onClose={()=>setDraft(undefined)}>
      {draft.values.map((value,i)=>{
        const change = (v:string)=>setDraft({...draft,values:draft.values.map((old,k)=>i===k?v:old)})
        return <label key={i} className="form-field">{draft.section<0 ? spec.sections[-draft.section-1].fields[i][0] : ['名称','说明','级别'][i]}
          {draft.section>=0 && i===2 ? <select value={value} onChange={e=>change(e.target.value)}><option>必选</option><option>建议</option></select> : <input value={value} onChange={e=>change(e.target.value)}/>}</label>
      })}<div className="modal-actions"><button className="btn" onClick={()=>setDraft(undefined)}>取消</button><button className="btn btn--primary" disabled={saving || draft.values.some(v=>!v.trim())} onClick={() => void save()}>保存</button></div>
    </Modal>}
  </Frame>
}
