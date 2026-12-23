import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { navPages } from './pages'
import type { PageKey, PlatformUser, ProjectSummary, RunSummary, TestCase } from '../types'
import { formatDate } from '../lib/formatDate'

export const Platform = createContext({
  setAgentEntry: (_host: HTMLDivElement | null) => {},
  page: 'cases' as PageKey, refresh: async () => {}, runs: [] as RunSummary[], cases: [] as TestCase[],
  notify: (_message: string) => {}, showRun: (_id: string) => {},
  mobile: false, setMobile: (_open: boolean) => {},
})
export function Icon({ name, className }: {name: string; className?: string}) {
  return <svg aria-hidden="true" className={className}><use href={'/icons.svg#i-' + name} /></svg>
}
const groups = [...new Set(navPages.map(item => item.group))]
const detail = { group: '执行分析', title: '执行报告详情', desc: '' }
const info = (page: PageKey) => navPages.find(item => item.key === page) ?? detail
export function Sidebar({
  collapsed,
  toggle,
  user,
  authRequired,
  projects = [],
  activeProjectId,
  onSelectProject,
  onLogout,
}: {
  collapsed: boolean
  toggle: () => void
  user?: PlatformUser | null
  authRequired?: boolean
  projects?: ProjectSummary[]
  activeProjectId?: string
  onSelectProject?: (id: string) => void
  onLogout?: () => void
}) {
  const {page, mobile, setMobile} = useContext(Platform)
  const current = page === 'report-detail' ? 'reports' : page
  const sidebar = useRef<HTMLElement>(null)
  useEffect(() => {
    document.title = info(page).title + ' · 接口自动化测试'
    sidebar.current?.querySelector('[aria-current]')?.scrollIntoView({block:'nearest'})
  }, [page, mobile])
  return <>
    {mobile && <button aria-label="关闭菜单" className="nav-shade" onClick={() => setMobile(false)} />}
    <aside className={'sidebar' + (mobile ? ' is-open' : '')} ref={sidebar} id="navigation">
      <div className="brand">
        <a className="brand__logo" href="#/overview" aria-label="返回测试概览"><Icon name="flask" className="icon" /></a>
        <a className="brand__name" href="#/overview">接口自动化测试</a>
        <button className="brand__collapse" onClick={() => mobile ? setMobile(false) : toggle()} aria-label={collapsed ? '展开侧栏' : '收起侧栏'}><Icon name="panel" className="icon" /></button>
      </div>
      {projects.length > 0 && onSelectProject && (
        <div className="sidebar__workspace">
          <label htmlFor="sidebar-project-select">当前项目</label>
          <select
            id="sidebar-project-select"
            value={activeProjectId || projects[0]?.id || 'default'}
            onChange={(event) => onSelectProject(event.target.value)}
          >
            {projects.map((project) => (
              <option key={project.id} value={project.id}>{project.name}</option>
            ))}
          </select>
        </div>
      )}
      <nav className="nav" aria-label="主导航" onClick={() => setMobile(false)}>
        {groups.map(group => <div className="nav__group" key={group}>
          <div className="nav__title">{group}</div>
          {navPages.filter(item => item.group === group).map(({key,title,icon}) => <a key={key} className={'nav__item' + (current === key ? ' is-active' : '')} aria-current={current === key ? 'page' : undefined} aria-label={title} title={title} href={'#/' + key}>
            <Icon name={icon} /><span>{title}</span>
          </a>)}
        </div>)}
      </nav>
      {user && (
        <div className="sidebar__account">
          <div className="sidebar__account-info">
            <strong title={user.displayName}>{user.displayName}</strong>
            <span>{user.role === 'admin' ? '系统管理员' : user.username}</span>
          </div>
          {authRequired && onLogout && (
            <button type="button" className="btn--link small" onClick={onLogout}>退出</button>
          )}
        </div>
      )}
    </aside>
  </>
}
const refreshLabels: Partial<Record<PageKey, string>> = { cases:'重新读取用例列表', flows:'重新读取', coverage:'刷新统计', dependencies:'重新分析', environment:'执行健康检查', 'report-detail':'复制链接' }
export function Frame({children, count, actions, desc, onRefresh, customHead, editor}: {
  children: ReactNode; count?: ReactNode; actions?: ReactNode; desc?: ReactNode; onRefresh?: () => void | Promise<void>; customHead?: ReactNode; editor?: boolean
}) {
  const {page, refresh, setMobile, runs, showRun, setAgentEntry} = useContext(Platform)
  const {title,group,desc:description} = info(page)
  const [refreshing,setRefreshing] = useState(false)
  const pending = runs.find(run => ['running','queued'].includes(run.status))
  const refreshPage = async () => {
    setRefreshing(true)
    try { await (onRefresh || refresh)() } finally { setRefreshing(false) }
  }
  return <>
    <header className="topbar">
      <button className="icon-btn mobile-navigation" aria-controls="navigation" aria-label="打开模块导航" onClick={() => setMobile(true)}><Icon name="panel" /></button>
      <div className="crumbs"><a href="#/overview">{group}</a><span className="crumbs__sep">/</span><strong>{title}</strong></div>
      <span className="topbar__spacer" />
      {pending && <button className="btn btn--text" onClick={() => showRun(pending.id)}>正在执行</button>}
      {count != null && <span className="small muted nums">{count}</span>}
      {!['interfaces','spec'].includes(page) && !editor && <button className={'btn ' + (page === 'overview' ? 'btn--floating' : 'btn--text')} disabled={refreshing} onClick={refreshPage}>
        <Icon name={page === 'report-detail' ? 'copy' : page === 'dependencies' ? 'magic' : page === 'environment' ? 'gauge' : 'refresh'} />{refreshLabels[page] || '刷新'}
      </button>}
    </header>
    {editor ? children : <section className="page">
      {customHead || <div className={'page__head' + (actions ? ' page__head-row' : '')}>
        <div><h1 className="page__title">{title}</h1><p className="page__desc">{desc ?? description}</p></div>
        {actions && <div className="page__actions">{actions}</div>}
      </div>}
      {(page === 'cases' || page === 'overview') && <div ref={setAgentEntry} className="agent-entry-slot" />}
      {children}
    </section>}
  </>
}
export function Primary({onClick, children, icon='plus', disabled}: {onClick: () => void; children: ReactNode; icon?: string; disabled?: boolean}) {
  return <button className="btn btn--primary" onClick={onClick} disabled={disabled}><Icon name={icon} />{children}</button>
}
export function SearchBox({value, set, placeholder, label}: {value:string;set:(s:string)=>void;placeholder:string;label:string}) {
  return <div className="search"><Icon name="search" /><input className="input" type="search" placeholder={placeholder} aria-label={label} value={value} onChange={e => set(e.target.value)} /></div>
}
export function Select({label, value, set, children, disabled}: {label:string; value:string; set:(s:string)=>void;children: ReactNode; disabled?:boolean}) {
  return <div className="select"><select aria-label={label} value={value} onChange={e => set(e.target.value)} disabled={disabled}>{children}</select><Icon name="chevron-down" className="icon" /></div>
}
export const states = ['全部','已验证','待验证','已停用']
export function Pills({labels=states, values, value, set}: {labels?:string[];values:string[];value:string;set:(s:string)=>void}) {
  return <div className="pills" role="group" aria-label="按状态筛选">{labels.map((label,i) => <button key={label} className={'pill' + (value === label ? ' is-active' : '')} aria-pressed={value === label} onClick={() => set(label)}>{label} <span className="pill__n">{i ? values.filter(v => v === label).length : values.length}</span></button>)}</div>
}
export function Tag({value}: {value: string}) {
  const okExact = ['通过','已验证','已配置','正常','已启用','已激活','就绪','定时中','新增','已复测通过']
  const failExact = ['失败','错误','异常','移除','破坏性','破坏性变更','持续失败','需核对']
  const warnExact = ['待验证','待配置','变更','不稳定','跳过','造数配方']
  const offExact = ['已停用','取消','未执行','已暂停','已忽略']
  const style =
    okExact.includes(value) || value.startsWith('通过 ') ? 'ok'
    : failExact.includes(value) || value.startsWith('未过门禁') ? 'fail'
    : warnExact.includes(value) ? 'warn'
    : offExact.includes(value) ? 'off'
    : 'info'
  return <span className={'tag tag--' + style}>{value}</span>
}
export function Method({method}: {method: string}) { return <span className={'method method--' + method.toLowerCase()}>{method}</span> }
export function Stamp({date}: {date?: string | null}) {
  const stamp = formatDate(date)
  return <span className="stamp" title={stamp}>{stamp === '—' ? stamp : <>{stamp.slice(0,10)}<br />{stamp.slice(11,16)}</>}</span>
}
export function Empty({children}: {children:ReactNode}) {return <div className="empty-note">{children}</div>}
export function percent(n:number, total:number) {return total ? Math.round(n * 1000 / total) / 10 + '%' : '—'}
export function elapsed(run?:RunSummary) {
  if (!run?.finishedAt) return run ? '执行中' : '—'
  const s = Math.max(0,Math.round((Date.parse(run.finishedAt)-Date.parse(run.startedAt))/1000))
  return (s >= 60 ? Math.floor(s / 60) + ' 分 ' : '') + s % 60 + ' 秒'
}
export function RunDonut({run}: {run:Pick<RunSummary,'caseTotal'|'passCount'|'failCount'>}) {
  const total = run.caseTotal
  const values = [run.passCount,run.failCount,Math.max(0,total-run.passCount-run.failCount)]
  const colors = ['#13855a','#c0362c','#d5d9de']
  return <div className="donut"><svg width="132" height="132" viewBox="0 0 132 132" role="img" aria-label={'通过 ' + values[0] + '、失败 ' + values[1]}>
    <circle cx="66" cy="66" r="52" fill="none" stroke="#e8f6ef" strokeWidth="16"/>
    {total > 0 && values.map((n,i) => <circle key={i} cx="66" cy="66" r="52" fill="none" stroke={colors[i]} strokeWidth="16" transform="rotate(-90 66 66)" pathLength="100" strokeDasharray={100*n/total + ' 100'} strokeDashoffset={-100*values.slice(0,i).reduce((a,b) => a+b,0)/total} />)}
    <text x="66" y="62" fontSize="22" fill="#1f2328" textAnchor="middle" fontWeight="600">{percent(values[0],total)}</text><text x="66" y="82" fontSize="11" fill="#6b7280" textAnchor="middle">通过率</text>
  </svg><div className="donut__legend">{['通过','失败','其他'].map((label,i) => <div className="row" key={label}><span><i style={{background:colors[i]}}/>{label}</span><b>{values[i]}</b></div>)}</div></div>
}
