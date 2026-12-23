import { useContext } from 'react'
import { Frame, Platform, Stamp, Empty, Primary, SearchBox, Tag, Icon, RunDonut, elapsed, percent } from './reference/Layout'
import { Table } from './reference/Table'
import { useState, type FormEvent } from 'react'
import { Check, LoaderCircle, Search } from 'lucide-react'
import { api, jsonBody } from './lib/api'
import { canRunInEnvironment } from './lib/environment'
import { formatDate } from './lib/formatDate'
import type { SuiteKind, TestCase, TestEnvironment, TestSuite } from './types'
import { MethodPill, Modal } from './WorkbenchUI'

const suiteKinds: Record<SuiteKind, string> = {
  smoke: '冒烟测试',
  regression: '回归测试',
  module: '模块测试',
  custom: '自定义',
}

export function SuitesPage({ suites, cases, environment, busy, onCreate, onEdit, onRun, onRemove }: {
  suites: TestSuite[]; cases: TestCase[]; environment?: TestEnvironment; busy: boolean
  onCreate: () => void; onEdit: (suite: TestSuite) => void
  onRun: (suite: TestSuite) => void; onRemove: (suite: TestSuite) => void
}) {
  const {runs,showRun} = useContext(Platform)
  const [query,setQuery] = useState('')
  const [id,setId] = useState('')
  const last = (suite: TestSuite) => runs.find(r => r.kind === 'suite' && r.name === suite.name)
  const rows = suites.filter(s => s.name.toLowerCase().includes(query.trim().toLowerCase())).sort((a,b) => (last(b)?.startedAt || '').localeCompare(last(a)?.startedAt || ''))
  const current = rows.find(s => s.id === id) ?? rows[0]
  const run = current && last(current)
  const contents = (s:TestSuite) => cases.filter(c => s.caseIds.includes(c.id))
  const runnable = (s:TestSuite) => environment && contents(s).some(c => canRunInEnvironment(c,environment.id))
  return <Frame count={suites.length + ' 个套件 · ' + suites.reduce((n,s) => n + s.caseIds.length,0) + ' 条用例'} actions={<Primary onClick={onCreate}>新建套件</Primary>}>
    <div className="split split--wide"><div className="stack-4"><div className="card">
      <div className="toolbar"><SearchBox value={query} set={setQuery} label="搜索套件" placeholder="搜索套件名称..." /><span className="grow" /><span className="xs muted">按最近执行排序</span></div>
      <Table view="suites" empty={!rows.length ? '暂无匹配的测试套件' : undefined}>{rows.map(s => {
        const r = last(s)
        return <tr className="clickable" onClick={() => setId(s.id)} key={s.id}>
          <td><button className="strong link-name" title={s.name}>{s.name}</button><span className="sub">{s.description || suiteKinds[s.kind]}</span></td>
          <td className="num">{s.caseIds.length}</td><td className="num">{r?.finishedAt ? percent(r.passCount,r.caseTotal) : '—'}</td><td><Stamp date={r?.startedAt} /></td><td>{elapsed(r)}</td>
          <td className="actions"><button className="btn--link small" disabled={busy || !runnable(s)} aria-label={'运行套件 ' + s.name} onClick={() => onRun(s)}>执行</button><button className="btn--link small" onClick={() => onEdit(s)}>编辑</button></td>
        </tr>
      })}</Table>
    </div>
    {current && <div className="card"><div className="card__head"><div className="card__title">{current.name} · 最近一次结果</div><span className="topbar__spacer"/><span className="small muted">{run && formatDate(run.startedAt) + ' · ' + elapsed(run)}</span></div>
      {run ? <><RunDonut run={run} /><div className="card__body"><button className="btn btn--sm" onClick={() => showRun(run.id)}>查看报告</button></div></> : <Empty>尚无执行记录</Empty>}</div>}
    </div>
    <div className="card">{current ? <><div className="card__head"><div className="card__title">{current.name}</div><span className="topbar__spacer"/><button className="btn btn--sm" disabled={busy || !runnable(current)} onClick={() => onRun(current)}><Icon name="play"/>执行</button></div>
      <ul className="list">{contents(current).map(c => <li key={c.id}><span className="t">{c.name}<span>{c.method} {c.path}</span></span><Tag value={!c.enabled ? '已停用' : c.verified ? '已验证' : '待验证'}/></li>)}</ul>
      <div className="card__body row"><span className="small muted">当前环境 · {environment?.name || '未激活'}</span><span className="grow"/><button className="btn btn--danger btn--sm" disabled={busy} onClick={() => onRemove(current)}>删除套件</button></div></> : <Empty>选择套件查看用例</Empty>}</div>
    </div>
  </Frame>
}

export function SuiteModal({ suite, cases, environments, onClose, onSaved }: {
  suite?: TestSuite; cases: TestCase[]; environments: TestEnvironment[]
  onClose: () => void; onSaved: (suite: TestSuite) => void
}) {
  const [name, setName] = useState(suite?.name || '')
  const [description, setDescription] = useState(suite?.description || '')
  const [kind, setKind] = useState<SuiteKind>(suite?.kind || 'custom')
  const [selected, setSelected] = useState(() => suite?.caseIds.filter((id) => cases.some((item) => item.id === id)) || [])
  const [search, setSearch] = useState('')
  const [selectedOnly, setSelectedOnly] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const query = search.trim().toLowerCase()
  const visible = cases.filter((item) => (!selectedOnly || selected.includes(item.id)) &&
    [item.name, item.path, item.method, item.category].some((value) => value.toLowerCase().includes(query)))
  const environmentNames = new Map(environments.map((env) => [env.id, env.name]))

  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError('')
    setSaving(true)
    try {
      const request = jsonBody({ name, kind, description, caseIds: selected })
      const saved = await api<TestSuite>(suite ? '/suites/' + suite.id : '/suites', {
        ...request, method: suite ? 'PUT' : 'POST',
      })
      onSaved(saved)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存套件失败')
    } finally {
      setSaving(false)
    }
  }

  return <Modal title={suite ? '编辑测试套件' : '新建测试套件'} subtitle="同一条用例可加入多个套件，运行时使用用例库中的最新配置。" onClose={onClose} variant="collection-editor">
    <form className="collection-form" onSubmit={(event) => void save(event)}>
      <div className="case-edit-fields">
        <label className="form-field"><span>套件名称</span><input required value={name} onChange={(event) => setName(event.target.value)} placeholder="例如：用户模块冒烟套件" /></label>
        <label className="form-field"><span>套件类型</span><select value={kind} onChange={(event) => setKind(event.target.value as SuiteKind)}>
          {Object.entries(suiteKinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
      </div>
      <label className="form-field"><span>说明（可选）</span><input value={description} onChange={(event) => setDescription(event.target.value)} /></label>
      <div className="collection-picker">
        <div className="collection-picker-toolbar">
          <label className="filter-search"><Search size={14} /><input aria-label="搜索套件用例" placeholder="搜索用例名称、类型或接口" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
          <label className="checkbox-line"><input type="checkbox" checked={selectedOnly} onChange={(event) => setSelectedOnly(event.target.checked)} />仅看已选</label>
        </div>
        <div className="collection-picker-toolbar">
          <b>已选 {selected.length} 条用例</b>
          <button className="button-quiet" type="button" disabled={!visible.some((item) => !selected.includes(item.id))} onClick={() => setSelected((ids) => [...new Set([...ids, ...visible.map((item) => item.id)])])}>选中当前列表</button>
        </div>
        <div className="collection-case-options">{visible.map((item) => <label key={item.id}>
          <input type="checkbox" checked={selected.includes(item.id)} onChange={(event) => {
            const checked = event.target.checked
            setSelected((ids) => checked ? [...ids, item.id] : ids.filter((id) => id !== item.id))
          }} />
          <MethodPill method={item.method} />
          <span><b>{item.name}</b><small>{item.path} · {item.environmentId ? environmentNames.get(item.environmentId) || '环境不可用' : '不限环境'}{item.enabled ? '' : ' · 已停用'}</small></span>
        </label>)}
          {!visible.length && <div className="subtle-empty">{cases.length ? '没有匹配的用例' : '用例库尚无测试用例'}</div>}
        </div>
      </div>
      {error && <div className="form-error" role="alert">{error}</div>}
      <div className="modal-actions">
        <button className="button-quiet" type="button" onClick={onClose}>取消</button>
        <button className="button-primary" type="submit" disabled={saving || !name.trim()}>{saving ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />}保存套件</button>
      </div>
    </form>
  </Modal>
}
