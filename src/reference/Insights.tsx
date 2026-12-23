import { useContext, useEffect, useState } from 'react'
import { Empty, Frame, Icon, Method, Platform, Primary, RunDonut, Select, Tag, percent } from './Layout'
import { Bar, Stat, Table } from './Table'
import { Modal } from '../WorkbenchUI'
import { api } from '../lib/api'
import type { AnalyticsTrends, Endpoint, RunSummary, TestEnvironment, TestFlow } from '../types'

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
  useEffect(() => {
    const q = new URLSearchParams({ days: String(range) })
    if (env) q.set('environmentName', env)
    void api<AnalyticsTrends>('/analytics/trends?' + q.toString()).then(setTrends).catch(() => setTrends(null))
  }, [range, env, runs.length])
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

export function DependenciesPage({flows,endpoints,onCreate,onEdit}:{flows:TestFlow[];endpoints:Endpoint[];onCreate:()=>void;onEdit:(f:TestFlow)=>void}) {
  const [id,setId] = useState('')
  const [index,setIndex] = useState(0)
  const flow = flows.find(f=>f.id===id) || flows[0]
  const steps = flow?.steps || []
  const item = steps[index] || steps[0]
  const count = flows.reduce((n,f)=>n+Math.max(f.stepCount-1,0),0)
  const link = (i:number)=>steps[i]?.name || '—'
  const missing = steps.filter(s=>!endpoints.some(e=>e.id===s.endpointId || (e.path===s.path && e.method===s.method)))
  return <Frame count={'已识别 '+count+' 条依赖'} actions={<Primary icon="flow" onClick={onCreate}>按图谱生成流程</Primary>}>
    <div className="split split--wide"><div className="card"><div className="card__head"><div className="card__title">接口依赖关系</div><span className="card__sub">箭头由上游指向下游，橙线表示数据传递，灰线表示调用顺序</span><span className="topbar__spacer"/>
      <Select label="业务流程" value={flow?.id || ''} set={v=>{setId(v);setIndex(0)}}>{flows.map(f=><option key={f.id} value={f.id}>{f.name}</option>)}{!flow && <option>暂无流程</option>}</Select></div>
      <div className="card__body">
        {steps.length ? <div className="graph"><svg viewBox={'0 0 760 '+Math.max(420,Math.ceil(steps.length/3)*146+55)} width="100%" role="group" aria-label="接口依赖图">
          <defs>{['#8a9099','#b45309'].map((c,i)=><marker id={'arrow'+i} key={i} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 10 5 0 10z" fill={c}/></marker>)}</defs>
          {steps.map((s,i)=>{
            const row = Math.floor(i/3), reverse=row%2, col=reverse ? 2-i%3 : i%3
            const x = 28+250*col,y=56+146*row
            const data = s.captures?.some(c=>JSON.stringify(steps[i+1] || {}).includes(c.name))
            return <g key={i} transform={'translate('+x+' '+y+')'} role="button" tabIndex={0} onClick={()=>setIndex(i)} onKeyDown={e=>{if(e.key==='Enter') setIndex(i)}} style={{cursor:'pointer'}}>
              {i<steps.length-1 && <path d={i%3===2?'M99 80v66':reverse?'M0 40h-52':'M198 40h52'} stroke={data?'#b45309':'#8a9099'} strokeWidth="1.5" markerEnd={'url(#arrow'+(data?1:0)+')'}/>}
              <rect width="198" height="80" rx="10" fill={i===index?'#eef2ff':'#fafbfc'} stroke={i===index?'#1d4ed8':'#d5d9de'}/>
              <title>{s.method} {s.path} · {s.name}</title><text x="14" y="26" fontSize="13" fill="#0f6b48" fontFamily="Menlo,monospace" fontWeight="700">{(s.method+' '+s.path).slice(0,21)}</text><text x="14" y="48" fontSize="13" fill="#1f2328">{s.name.slice(0,12)}</text><text x="14" y="66" fontSize="11" fill="#6b7280">步骤 {i+1} · {i===index?'当前选中':'HTTP '+s.expectedStatus}</text>
            </g>
          })}</svg></div> : <div className="empty"><span className="empty__icon"><Icon name="graph"/></span><p className="empty__title">暂无业务流程</p><p className="empty__desc">保存流程后，这里会显示接口调用顺序和变量传递。</p><div className="empty__actions"><button className="btn" onClick={onCreate}>新建流程</button></div></div>}
        <div className="row small muted">→ 调用顺序　<span style={{color:'var(--warning)'}}>→ 数据传递</span></div>
      </div></div>
      <div className="stack-4"><div className="card"><div className="card__head"><div className="card__title">{item ? item.method+' '+item.path : '接口详情'}</div><span className="grow"/><Tag value="当前选中"/></div>
        <div className="card__body"><dl className="kv"><dt>上游接口</dt><dd>{link(index-1)}</dd><dt>下游接口</dt><dd>{link(index+1)}</dd><dt>传递字段</dt><dd>{item?.captures?.map(c=>c.name).join('、') || '—'}</dd></dl><hr className="divider" style={{marginBlock:16}}/>
          <div className="stack-4"><a className="btn" href="#/interfaces"><Icon name="api"/>查看接口定义</a><a className="btn btn--primary" href={item?.endpointId?'#/cases?endpoint='+encodeURIComponent(item.endpointId):'#/cases'}><Icon name="list"/>查看关联用例</a>{flow && <button className="btn" onClick={()=>onEdit(flow)}>编辑当前流程</button>}</div></div></div>
        <div className="card"><div className="card__head"><div className="card__title">依赖风险</div></div><ul className="list">{missing.map((s,i)=><li key={i}><Tag value="待验证"/>{s.name} 未匹配接口定义</li>)}</ul>{!missing.length && <Empty>{flow?'已匹配当前流程接口定义':'暂无分析结果'}</Empty>}</div>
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
      "响应体 schema 校验",
      "必填字段存在、类型一致、枚举值在范围内",
      "必选"
    ],
    [
      "业务码断言",
      "code = 0，message 非空",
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
          "[服务] 动作_场景_预期"
        ],
        [
          "示例",
          "[订单] 创建订单_缺必填字段_返回 400"
        ],
        [
          "用例分层",
          "冒烟（P0）/ 核心（P1）/ 边界与异常（P2）"
        ],
        [
          "默认启用",
          "P0、P1 默认启用；P2 需执行计划显式勾选"
        ]
      ]
    },
    {
      "title": "数据与环境规范",
      "fields": [
        [
          "数据隔离",
          "用例数据必须带 autotest_ 前缀，执行后由夹具清理"
        ],
        [
          "禁止直连",
          "只能调用对外接口，不直连被测服务的数据库"
        ],
        [
          "环境标签",
          "仅可在「测试环境 / 预发环境」执行，生产环境只读巡检"
        ],
        [
          "敏感字段",
          "手机号、身份证、银行卡在记录中脱敏存储"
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

  useEffect(() => {
    let active = true
    void api<typeof defaultSpec>('/spec-rules').then((data) => {
      if (active && Array.isArray(data.rules) && Array.isArray(data.sections)) setSpec({ rules: data.rules, sections: data.sections })
    }).catch(() => undefined)
    return () => { active = false }
  }, [])

  const save = async () => {
    if (!draft || saving) return
    const next = structuredClone(spec)
    if (draft.section>=0) next.rules[draft.section]=draft.values
    else next.sections[-draft.section-1].fields.forEach((field,i)=>field[1]=draft.values[i])
    setSaving(true)
    try {
      const saved = await api<typeof defaultSpec>('/spec-rules', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(next),
      })
      setSpec({ rules: saved.rules, sections: saved.sections })
      setDraft(undefined)
      notify('团队测试规范已保存')
    } catch (error) {
      notify(error instanceof Error ? error.message : '无法保存规范')
    } finally {
      setSaving(false)
    }
  }
  const missing = cases.filter(c=>!c.expectedStatus || !/^\[.+?\]/.test(c.name))
  return <Frame count={spec.rules.length+' 条规范 · '+missing.length+' 条用例需复核'} actions={<Primary onClick={()=>setDraft({section:spec.rules.length,values:['','','必选']})}>新增规范</Primary>}>
    <div className="split split--wide"><div className="stack-4"><div className="card"><div className="card__head"><div className="card__title">全局断言规范</div><span className="card__sub">项目级团队测试规范，保存在服务端并跨成员同步</span></div>
      <ul className="list">{spec.rules.map(([title,desc,level],i)=><li key={i}><span className={'tag '+(level==='必选'?'tag--ok':'tag--warn')}>{level}</span><span className="t">{title}<span>{desc}</span></span><button className="btn--link small" onClick={()=>setDraft({section:i,values:[title,desc,level]})}>编辑</button></li>)}</ul>
    </div>{spec.sections.map(({title,fields},i)=><div className="card" key={title}><div className="card__head"><div className="card__title">{title}</div><span className="topbar__spacer"/><button className="btn btn--sm" onClick={()=>setDraft({section:-i-1,values:fields.map(f=>f[1])})}>编辑</button></div>
      <div className="card__body"><dl className="kv">{fields.flatMap(([key,value])=>[<dt key={key}>{key}</dt>,<dd key={key+'-value'}>{value}</dd>])}</dl></div>
    </div>)}</div>
    <div className="stack-4"><div className="card"><div className="card__head"><div className="card__title">规范达标情况</div></div><div className="stack-4 card__body">
      {['状态码断言覆盖','带服务前缀','已验证用例'].map((name,i)=><div key={name}><div className="small">{name}</div><Bar value={percent(cases.filter(c=>i===0 ? c.expectedStatus : i===1 ? /^\[.+?\]/.test(c.name) : c.verified).length,cases.length)}/></div>)}
    </div></div><div className="card"><div className="card__head"><div className="card__title">待复核用例</div><span className="grow"/><span className="small muted">{missing.length} 条</span></div><ul className="list">{missing.slice(0,8).map(c=><li key={c.id}><span className="tag tag--warn">{c.expectedStatus?'命名':'断言'}</span><a className="t" href={'#/cases?selected='+c.id}>{c.name}<span>{c.expectedStatus?'未带服务前缀':'未配置预期状态码'}</span></a></li>)}</ul></div></div></div>
    {draft && <Modal title="测试规范" subtitle="修改会保存到服务端并在当前项目团队内同步。" onClose={()=>setDraft(undefined)}>
      {draft.values.map((value,i)=>{
        const change = (v:string)=>setDraft({...draft,values:draft.values.map((old,k)=>i===k?v:old)})
        return <label key={i} className="form-field">{draft.section<0 ? spec.sections[-draft.section-1].fields[i][0] : ['名称','说明','级别'][i]}
          {draft.section>=0 && i===2 ? <select value={value} onChange={e=>change(e.target.value)}><option>必选</option><option>建议</option></select> : <input value={value} onChange={e=>change(e.target.value)}/>}</label>
      })}<div className="modal-actions"><button className="btn" onClick={()=>setDraft(undefined)}>取消</button><button className="btn btn--primary" disabled={saving || draft.values.some(v=>!v.trim())} onClick={() => void save()}>保存</button></div>
    </Modal>}
  </Frame>
}
