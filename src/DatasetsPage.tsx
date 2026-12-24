import { useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { ArrowDown, ArrowUp, CheckCircle2, Code2, Copy, LoaderCircle, Play, Plus, Sparkles, Trash2, XCircle } from 'lucide-react'
import { Empty, Frame, Icon, Method, Pills, Platform, Primary, SearchBox, Stamp, Tag } from './reference/Layout'
import { Table } from './reference/Table'
import { extractResponseJsonPointers } from './CasesPage'
import { Modal } from './WorkbenchUI'
import { api, jsonBody } from './lib/api'
import { readEnvironmentSession } from './lib/environment'
import { formatDate } from './lib/formatDate'
import { formatJson, schemaExample } from './lib/schemaForm'
import type { DataRecipe, Endpoint, FlowStep, RecipeDryRunResult, RecipeTemplatePair, ResponseCapture, TestEnvironment } from './types'

type DatasetItem = { id: string; name: string; source: string; rowCount: number; updatedAt: string }
type DatasetDetail = DatasetItem & { rows: unknown[] }

type VisualStep = {
  key: number
  endpointId?: string
  name: string
  method: string
  path: string
  expectedStatus: number
  pathValuesText: string
  queryText: string
  bodyText: string
  captures: ResponseCapture[]
}

type EditableRecipe = {
  id?: string
  name: string
  description: string
  kind: 'setup' | 'teardown'
  environmentId: string
  enabled: boolean
  steps: VisualStep[]
  rawJsonMode: boolean
  stepsText: string
}

let nextStepKey = 1

function toVisualStep(step: FlowStep): VisualStep {
  return {
    key: nextStepKey++,
    endpointId: step.endpointId,
    name: step.name || step.path || 'HTTP 步骤',
    method: (step.method || 'POST').toUpperCase(),
    path: step.path || '/',
    expectedStatus: Number(step.expectedStatus || 200),
    pathValuesText: step.pathValues && Object.keys(step.pathValues).length ? JSON.stringify(step.pathValues, null, 2) : '',
    queryText: step.query && Object.keys(step.query).length ? JSON.stringify(step.query, null, 2) : '',
    bodyText: step.body !== undefined && step.body !== null ? JSON.stringify(step.body, null, 2) : '',
    captures: (step.captures || []).map((c) => ({ name: c.name, pointer: c.pointer, secret: !!c.secret })),
  }
}

function serializeVisualSteps(steps: VisualStep[]): FlowStep[] {
  return steps.map((st, idx) => {
    const label = `第 ${idx + 1} 步`
    if (!st.path.trim()) throw new Error(`${label}请填写请求路径`)
    let pathValues: Record<string, unknown> = {}
    let query: Record<string, unknown> = {}
    let body: unknown = null
    if (st.pathValuesText.trim()) {
      try { pathValues = JSON.parse(st.pathValuesText) } catch { throw new Error(`${label}的 Path 参数不是有效 JSON`) }
    }
    if (st.queryText.trim()) {
      try { query = JSON.parse(st.queryText) } catch { throw new Error(`${label}的 Query 参数不是有效 JSON`) }
    }
    if (st.bodyText.trim()) {
      try { body = JSON.parse(st.bodyText) } catch { throw new Error(`${label}的请求体不是有效 JSON`) }
    }
    const cleanCaptures = st.captures
      .map((c) => ({ name: c.name.trim(), pointer: c.pointer.trim(), secret: !!c.secret }))
      .filter((c) => c.name || c.pointer)
    return {
      ...(st.endpointId ? { endpointId: st.endpointId } : {}),
      name: st.name.trim() || st.path.trim(),
      method: st.method.toUpperCase(),
      path: st.path.trim(),
      expectedStatus: Number(st.expectedStatus) || 200,
      ...(Object.keys(pathValues).length ? { pathValues } : {}),
      ...(Object.keys(query).length ? { query } : {}),
      ...(body !== null ? { body } : {}),
      captures: cleanCaptures,
    }
  })
}

function visualStepFromEndpoint(ep: Endpoint, kind: 'setup' | 'teardown', setupVars: string[]): VisualStep {
  const status = Object.keys(ep.responses || {}).find((code) => /^2\d\d$/.test(code))
  const expectedStatus = status ? Number(status) : 200
  const bodySample = ep.body?.schema ? schemaExample(ep.body.schema) : null
  const pathValues: Record<string, string> = {}
  for (const match of ep.path.matchAll(/\{([^}]+)\}/g)) {
    const pname = match[1]
    const matchedVar = kind === 'teardown' ? setupVars.find((v) => v.toLowerCase().includes(pname.replace(/_/g, '').toLowerCase())) || setupVars[0] : undefined
    pathValues[pname] = matchedVar ? `\${setup.${matchedVar}}` : '1'
  }
  const pointers = kind === 'setup' ? extractResponseJsonPointers(ep, String(expectedStatus)) : []
  const suggestedId = pointers.find((p) => /id|no|token/i.test(p.field) && !/trace|code/i.test(p.field))
  return {
    key: nextStepKey++,
    endpointId: ep.id,
    name: ep.summary || ep.path,
    method: ep.method,
    path: ep.path,
    expectedStatus,
    pathValuesText: Object.keys(pathValues).length ? JSON.stringify(pathValues, null, 2) : '',
    queryText: '',
    bodyText: bodySample !== null && bodySample !== undefined ? formatJson(bodySample) : '',
    captures: suggestedId ? [{ name: suggestedId.varName, pointer: suggestedId.pointer, secret: false }] : [],
  }
}

export function DatasetsPage({
  projectId,
  datasets,
  endpoints = [],
  environments,
  onImport,
  onRefresh,
}: {
  projectId: string
  datasets: DatasetItem[]
  endpoints?: Endpoint[]
  environments: TestEnvironment[]
  onImport: () => void
  onRefresh?: () => Promise<void>
}) {
  const { notify } = useContext(Platform)
  const [type, setType] = useState('全部')
  const [search, setSearch] = useState('')
  const [recipes, setRecipes] = useState<DataRecipe[]>([])
  const [templates, setTemplates] = useState<RecipeTemplatePair[]>([])
  const [templatesOpen, setTemplatesOpen] = useState(true)
  const [creatingTpl, setCreatingTpl] = useState('')
  const [selectedKey, setSelectedKey] = useState('')
  const [editing, setEditing] = useState<EditableRecipe | null>(null)
  const [pickEndpointId, setPickEndpointId] = useState('')
  const [saving, setSaving] = useState(false)
  const [formError, setFormError] = useState('')
  const [showRawDetail, setShowRawDetail] = useState(false)
  const [testingId, setTestingId] = useState('')
  const [dryRunResult, setDryRunResult] = useState<RecipeDryRunResult | null>(null)
  const [datasetDetail, setDatasetDetail] = useState<DatasetDetail | null>(null)
  const [editingDataset, setEditingDataset] = useState<{ id: string; name: string; jsonText: string } | null>(null)

  const activeEnv = environments.find((e) => e.isActive) || environments[0]
  const endpointById = useMemo(() => new Map(endpoints.map((ep) => [ep.id, ep])), [endpoints])

  const loadRecipes = useCallback(async () => {
    try {
      const data = await api<{ items: DataRecipe[] }>('/recipes')
      setRecipes(data.items)
    } catch {
      setRecipes([])
    }
  }, [])

  const loadTemplates = useCallback(async () => {
    try {
      const data = await api<{ items: RecipeTemplatePair[] }>('/recipes/templates')
      setTemplates(data.items)
    } catch {
      setTemplates([])
    }
  }, [])

  useEffect(() => {
    void loadRecipes()
    void loadTemplates()
  }, [loadRecipes, loadTemplates, projectId])

  const allSetupVars = useMemo(() => {
    const vars: string[] = []
    for (const r of recipes) {
      if (r.kind !== 'setup') continue
      for (const st of r.steps || []) {
        for (const c of st.captures || []) {
          if (c.name && !vars.includes(c.name)) vars.push(c.name)
        }
      }
    }
    return vars
  }, [recipes])

  type RowItem =
    | { key: string; category: '前置数据'; name: string; sub: string; trigger: string; updatedAt: string; dataset: DatasetItem }
    | { key: string; category: '造数配方' | '清理钩子'; name: string; sub: string; trigger: string; updatedAt: string; recipe: DataRecipe }

  const allRows: RowItem[] = [
    ...recipes.map((r) => ({
      key: `recipe:${r.id}`,
      category: (r.kind === 'setup' ? '造数配方' : '清理钩子') as '造数配方' | '清理钩子',
      name: r.name,
      sub: `${r.stepCount} 个 HTTP 步骤${r.usedBy?.length ? ` · 已绑定 ${r.usedBy.length} 处` : ''}${r.enabled ? '' : ' · 已停用'}`,
      trigger: r.kind === 'setup' ? '执行前 (Setup)' : '执行后 (Teardown)',
      updatedAt: r.updatedAt,
      recipe: r,
    })),
    ...datasets.map((d) => ({
      key: `dataset:${d.id}`,
      category: '前置数据' as const,
      name: d.name,
      sub: `${d.rowCount} 条 JSON 数据`,
      trigger: '生成用例',
      updatedAt: d.updatedAt,
      dataset: d,
    })),
  ]

  const rows = allRows.filter((item) => {
    if (type !== '全部' && item.category !== type) return false
    const q = search.trim().toLowerCase()
    if (!q) return true
    return `${item.name} ${item.sub} ${item.category}`.toLowerCase().includes(q)
  })
  const current = rows.find((item) => item.key === selectedKey) || rows[0]

  useEffect(() => {
    setDryRunResult(null)
    setShowRawDetail(false)
    if (current && 'dataset' in current) {
      void api<DatasetDetail>(`/datasets/${current.dataset.id}`)
        .then(setDatasetDetail)
        .catch(() => setDatasetDetail(null))
    } else {
      setDatasetDetail(null)
    }
  }, [current?.key])

  const openNewRecipe = (kind: 'setup' | 'teardown') => {
    setFormError('')
    setPickEndpointId('')
    const firstCandidate = kind === 'setup'
      ? endpoints.find((e) => e.method === 'POST' && !e.path.includes('/auth/')) || endpoints[0]
      : endpoints.find((e) => e.method === 'DELETE') || endpoints[0]
    const initialSteps: VisualStep[] = firstCandidate
      ? [visualStepFromEndpoint(firstCandidate, kind, allSetupVars)]
      : [toVisualStep({ name: kind === 'setup' ? '创建测试数据' : '清理测试数据', method: kind === 'setup' ? 'POST' : 'DELETE', path: '/api/resource', expectedStatus: 200, captures: [] })]
    setEditing({
      name: '',
      description: '',
      kind,
      environmentId: '',
      enabled: true,
      steps: initialSteps,
      rawJsonMode: false,
      stepsText: JSON.stringify(serializeVisualSteps(initialSteps), null, 2),
    })
  }

  const openEditRecipe = (recipe: DataRecipe) => {
    setFormError('')
    setPickEndpointId('')
    setEditing({
      id: recipe.id,
      name: recipe.name,
      description: recipe.description,
      kind: recipe.kind,
      environmentId: recipe.environmentId || '',
      enabled: recipe.enabled,
      steps: (recipe.steps || []).map(toVisualStep),
      rawJsonMode: false,
      stepsText: JSON.stringify(recipe.steps, null, 2),
    })
  }

  const toggleRawJsonMode = () => {
    if (!editing) return
    setFormError('')
    if (!editing.rawJsonMode) {
      try {
        const serialized = serializeVisualSteps(editing.steps)
        setEditing({ ...editing, rawJsonMode: true, stepsText: JSON.stringify(serialized, null, 2) })
      } catch (e) {
        setFormError(e instanceof Error ? e.message : '当前步骤存在格式问题')
      }
    } else {
      try {
        const parsed = JSON.parse(editing.stepsText)
        if (!Array.isArray(parsed) || !parsed.length) throw new Error('步骤 JSON 必须是非空数组')
        setEditing({ ...editing, rawJsonMode: false, steps: parsed.map(toVisualStep) })
      } catch (e) {
        setFormError(e instanceof Error ? e.message : '步骤 JSON 格式无效')
      }
    }
  }

  const saveRecipe = async () => {
    if (!editing) return
    setFormError('')
    if (!editing.name.trim()) {
      setFormError('请填写配方名称')
      return
    }
    let parsedSteps: FlowStep[]
    try {
      if (editing.rawJsonMode) {
        const raw = JSON.parse(editing.stepsText)
        if (!Array.isArray(raw) || !raw.length) throw new Error('请至少配置 1 个 HTTP 步骤')
        parsedSteps = raw
      } else {
        if (!editing.steps.length) throw new Error('请至少添加 1 个 HTTP 步骤')
        parsedSteps = serializeVisualSteps(editing.steps)
      }
    } catch (e) {
      setFormError(e instanceof Error ? e.message : '步骤格式无效，请检查语法')
      return
    }
    setSaving(true)
    try {
      const payload = {
        name: editing.name.trim(),
        description: editing.description.trim(),
        kind: editing.kind,
        environmentId: editing.environmentId || null,
        enabled: editing.enabled,
        steps: parsedSteps,
      }
      if (editing.id) {
        await api<DataRecipe>(`/recipes/${editing.id}`, { ...jsonBody(payload), method: 'PUT' })
      } else {
        await api<DataRecipe>('/recipes', jsonBody(payload))
      }
      setEditing(null)
      await loadRecipes()
      notify(editing.id ? '数据配方已更新' : '数据配方已创建')
    } catch (e) {
      setFormError(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const toggleRecipeEnabled = async (recipe: DataRecipe) => {
    try {
      await api<DataRecipe>(`/recipes/${recipe.id}`, {
        ...jsonBody({
          name: recipe.name,
          description: recipe.description,
          kind: recipe.kind,
          environmentId: recipe.environmentId || null,
          enabled: !recipe.enabled,
          steps: recipe.steps,
        }),
        method: 'PUT',
      })
      await loadRecipes()
      notify(recipe.enabled ? `已停用「${recipe.name}」` : `已启用「${recipe.name}」`)
    } catch (e) {
      notify(e instanceof Error ? e.message : '切换状态失败')
    }
  }

  const duplicateRecipe = async (recipe: DataRecipe) => {
    try {
      const created = await api<DataRecipe>(`/recipes/${recipe.id}/duplicate`, { method: 'POST' })
      await loadRecipes()
      setSelectedKey(`recipe:${created.id}`)
      notify(`已复制配方「${created.name}」`)
    } catch (e) {
      notify(e instanceof Error ? e.message : '复制失败')
    }
  }

  const deleteRecipe = async (recipe: DataRecipe) => {
    if (!window.confirm(`确认删除「${recipe.name}」？关联执行计划与套件上的钩子引用将自动解绑。`)) return
    setSaving(true)
    try {
      await api(`/recipes/${recipe.id}`, { method: 'DELETE' })
      setEditing(null)
      await loadRecipes()
      notify('数据配方已删除')
    } catch (e) {
      notify(e instanceof Error ? e.message : '删除失败')
    } finally {
      setSaving(false)
    }
  }

  const runRecipeDryRun = async (recipe: DataRecipe) => {
    if (testingId) return
    const targetEnvId = recipe.environmentId || activeEnv?.id
    if (!targetEnvId) {
      notify('请先在「测试环境」中配置并激活运行环境')
      return
    }
    setTestingId(recipe.id)
    setDryRunResult(null)
    try {
      const { auth, secretVariables } = readEnvironmentSession(targetEnvId)
      const res = await api<RecipeDryRunResult>(
        `/recipes/${recipe.id}/test`,
        jsonBody({ environmentId: targetEnvId, auth, secretVariables }),
      )
      setDryRunResult(res)
      notify(res.passed ? `试跑通过（环境：${res.environmentName}）` : `试跑发现失败步骤，请查看下方明细`)
    } catch (e) {
      notify(e instanceof Error ? e.message : '试跑验证失败')
    } finally {
      setTestingId('')
    }
  }

  const createTemplatePair = async (tpl: RecipeTemplatePair) => {
    if (creatingTpl) return
    setCreatingTpl(tpl.id)
    try {
      const createdSetup = await api<DataRecipe>('/recipes', jsonBody({ ...tpl.setup, enabled: true }))
      await api<DataRecipe>('/recipes', jsonBody({ ...tpl.teardown, enabled: true }))
      await loadRecipes()
      setSelectedKey(`recipe:${createdSetup.id}`)
      notify(`已一键创建「${tpl.module}」配套造数（Setup）与清理（Teardown）夹具`)
    } catch (e) {
      notify(e instanceof Error ? e.message : '创建配套夹具失败')
    } finally {
      setCreatingTpl('')
    }
  }

  const saveDatasetEdit = async () => {
    if (!editingDataset) return
    let parsed: unknown
    try {
      parsed = JSON.parse(editingDataset.jsonText)
    } catch {
      notify('数据集 JSON 格式不正确')
      return
    }
    setSaving(true)
    try {
      await api(`/datasets/${editingDataset.id}`, {
        ...jsonBody({ name: editingDataset.name.trim(), rows: parsed }),
        method: 'PUT',
      })
      setEditingDataset(null)
      if (onRefresh) await onRefresh()
      const refreshed = await api<DatasetDetail>(`/datasets/${editingDataset.id}`)
      setDatasetDetail(refreshed)
      notify('数据集已更新')
    } catch (e) {
      notify(e instanceof Error ? e.message : '保存数据集失败')
    } finally {
      setSaving(false)
    }
  }

  const deleteDataset = async (dataset: DatasetItem) => {
    if (!window.confirm(`确认删除数据集「${dataset.name}」吗？`)) return
    try {
      await api(`/datasets/${dataset.id}`, { method: 'DELETE' })
      if (onRefresh) await onRefresh()
      notify(`已删除数据集「${dataset.name}」`)
    } catch (e) {
      notify(e instanceof Error ? e.message : '删除数据集失败')
    }
  }

  const updateVisualStep = (key: number, patch: Partial<VisualStep>) => {
    setEditing((cur) => cur ? { ...cur, steps: cur.steps.map((s) => s.key === key ? { ...s, ...patch } : s) } : cur)
  }

  const moveVisualStep = (index: number, delta: number) => {
    setEditing((cur) => {
      if (!cur) return cur
      const target = index + delta
      if (target < 0 || target >= cur.steps.length) return cur
      const next = [...cur.steps]
      const [item] = next.splice(index, 1)
      next.splice(target, 0, item)
      return { ...cur, steps: next }
    })
  }

  const addEndpointAsStep = () => {
    if (!editing || !pickEndpointId) return
    const ep = endpointById.get(pickEndpointId)
    if (!ep) return
    const newStep = visualStepFromEndpoint(ep, editing.kind, allSetupVars)
    setEditing({ ...editing, steps: [...editing.steps, newStep] })
    setPickEndpointId('')
  }

  return (
    <Frame
      count={`${allRows.length} 个夹具 · ${recipes.filter((r) => r.kind === 'setup').length} 个造数 · ${recipes.filter((r) => r.kind === 'teardown').length} 个清理`}
      desc="可视化配置执行前造数配方（Setup）、执行后清理钩子（Teardown）与参数化 JSON 数据集，支持从接口文档一键生成并在线试跑验证。"
      actions={
        <div className="row" style={{ gap: 8 }}>
          <button className="btn" onClick={onImport}><Icon name="plus" />导入数据集</button>
          <button className="btn" onClick={() => openNewRecipe('teardown')}><Plus size={13} />新建清理钩子</button>
          <Primary onClick={() => openNewRecipe('setup')}>新建造数配方</Primary>
        </div>
      }
    >
      {templates.length > 0 && (
        <div className="card fixture-tpl-card" style={{ marginBottom: 14 }}>
          <div className="card__head">
            <div className="row" style={{ gap: 6, alignItems: 'center' }}>
              <Sparkles size={15} style={{ color: '#276e57' }} />
              <div className="card__title">从当前接口文档推荐的配套夹具（Setup + Teardown）</div>
              <span className="card__sub">自动匹配创建与删除/取消接口，并串联 ${'{'}setup.*{'}'} 清理变量</span>
            </div>
            <span className="topbar__spacer" />
            <button type="button" className="btn--link small" onClick={() => setTemplatesOpen(!templatesOpen)}>
              {templatesOpen ? '收起推荐' : `展开推荐 (${templates.length})`}
            </button>
          </div>
          {templatesOpen && (
            <div className="fixture-tpl-grid">
              {templates.slice(0, 4).map((tpl) => {
                const alreadyExists = recipes.some((r) => r.name === tpl.setup.name)
                return (
                  <div key={tpl.id} className="fixture-tpl-item">
                    <div className="fixture-tpl-top">
                      <strong>{tpl.module}配套夹具</strong>
                      <Tag value={`\${setup.${tpl.variableName}}`} />
                    </div>
                    <div className="fixture-tpl-routes">
                      <span><em className="fixture-phase is-setup">Setup</em> <code>{tpl.setup.steps[0].method} {tpl.setup.steps[0].path}</code></span>
                      <span><em className="fixture-phase is-teardown">Clean</em> <code>{tpl.teardown.steps[0].method} {tpl.teardown.steps[0].path}</code></span>
                    </div>
                    <button
                      type="button"
                      className={alreadyExists ? 'btn btn--sm' : 'btn btn--primary btn--sm'}
                      disabled={!!creatingTpl}
                      onClick={() => void createTemplatePair(tpl)}
                    >
                      {creatingTpl === tpl.id ? '创建中…' : alreadyExists ? '再次创建一套' : '一键创建配套夹具'}
                    </button>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      )}

      <div className="split split--wide">
        <div className="card">
          <div className="toolbar" style={{ flexWrap: 'wrap', gap: 8 }}>
            <SearchBox value={search} set={setSearch} label="搜索夹具" placeholder="搜索配方或数据集名称..." />
            <Pills
              labels={['全部', '造数配方', '清理钩子', '前置数据', '变量集']}
              values={allRows.map((item) => item.category)}
              value={type}
              set={setType}
            />
            <span className="grow" />
          </div>

          {type === '变量集' ? (
            <div className="card__body stack-4">
              <div className="row row--between">
                <div>
                  <strong>当前激活环境：{activeEnv ? activeEnv.name : '未配置环境'}</strong>
                  <div className="small muted">环境变量（含服务端加密托管密钥）可在测试用例、业务流程与夹具中通过 <code>{'${变量名}'}</code> 引用。</div>
                </div>
                <a className="btn btn--primary btn--sm" href="#/environment">管理环境变量 →</a>
              </div>
              {activeEnv?.variables?.length ? (
                <ul className="list">
                  {activeEnv.variables.map((v) => (
                    <li key={v.name}>
                      <code className="strong">{`\${${v.name}}`}</code>
                      <span className="muted">{v.secret ? '已加密托管（敏感变量）' : (v.value || '未填值')}</span>
                      <Tag value={v.secret ? '密钥' : '普通变量'} />
                    </li>
                  ))}
                </ul>
              ) : (
                <Empty>当前环境暂无自定义变量，前往「测试环境」添加</Empty>
              )}
            </div>
          ) : (
            <>
              <Table
                view="fixtures"
                empty={!rows.length ? '暂无数据夹具，点击上方推荐夹具一键创建，或手动新建 Setup / Teardown 配方' : undefined}
              >
                {rows.map((item) => (
                  <tr
                    key={item.key}
                    className={current?.key === item.key ? 'clickable is-active' : 'clickable'}
                    onClick={() => setSelectedKey(item.key)}
                  >
                    <td>
                      <span className="strong">{item.name}</span>
                      <span className="sub">{item.sub}</span>
                    </td>
                    <td><Tag value={item.category} /></td>
                    <td>{item.trigger}</td>
                    <td>{'recipe' in item ? (item.recipe.enabled ? '已启用' : '已停用') : '—'}</td>
                    <td><Stamp date={item.updatedAt} /></td>
                    <td className="actions" onClick={(e) => e.stopPropagation()}>
                      {'recipe' in item ? (
                        <>
                          <button className="btn--link small" disabled={testingId === item.recipe.id} onClick={() => { setSelectedKey(item.key); void runRecipeDryRun(item.recipe) }}>
                            {testingId === item.recipe.id ? '试跑中…' : '试跑'}
                          </button>
                          <button className="btn--link small" onClick={() => openEditRecipe(item.recipe)}>编辑</button>
                          <button className="btn--link small" onClick={() => void toggleRecipeEnabled(item.recipe)}>
                            {item.recipe.enabled ? '停用' : '启用'}
                          </button>
                          <button className="btn--link small" onClick={() => void duplicateRecipe(item.recipe)}>复制</button>
                        </>
                      ) : (
                        <>
                          <button className="btn--link small" onClick={() => setSelectedKey(item.key)}>查看</button>
                          <button className="btn--link small danger-text" onClick={() => void deleteDataset(item.dataset)}>删除</button>
                        </>
                      )}
                    </td>
                  </tr>
                ))}
              </Table>
              <div className="card__body small muted">共 {rows.length} 个夹具</div>
            </>
          )}
        </div>

        <div className="stack-4">
          <div className="card">
            {current && type !== '变量集' ? (
              'recipe' in current ? (
                <>
                  <div className="card__head">
                    <div className="card__title">{current.recipe.name}</div>
                    <Tag value={current.category} />
                  </div>
                  <div className="card__body stack-2">
                    {current.recipe.description && <p className="small muted" style={{ margin: 0 }}>{current.recipe.description}</p>}
                    <dl className="kv">
                      <dt>配方 ID</dt>
                      <dd className="mono">{current.recipe.id}</dd>
                      <dt>触发时机</dt>
                      <dd>{current.recipe.kind === 'setup' ? '测试执行前（提取变量注入 ${setup.*}）' : '测试执行后（无论用例成败均执行清理）'}</dd>
                      <dt>绑定引用</dt>
                      <dd>{current.recipe.usedBy?.length ? current.recipe.usedBy.join('、') : '暂未绑定到执行计划或套件'}</dd>
                      <dt>更新时间</dt>
                      <dd>{formatDate(current.recipe.updatedAt)}</dd>
                    </dl>

                    <div className="row row--between" style={{ marginTop: 4 }}>
                      <strong className="small">执行步骤 ({current.recipe.stepCount})</strong>
                      <button type="button" className="btn--link small" onClick={() => setShowRawDetail(!showRawDetail)}>
                        {showRawDetail ? '可视化视图' : '查看 JSON'}
                      </button>
                    </div>

                    {showRawDetail ? (
                      <pre className="code-snippet code-snippet--compact">
                        {JSON.stringify(current.recipe.steps, null, 2)}
                      </pre>
                    ) : (
                      <div className="fixture-steps-preview">
                        {current.recipe.steps.map((st, idx) => (
                          <div key={idx} className="fixture-step-preview-row">
                            <span className="ai-flow-step-no">{idx + 1}</span>
                            <div className="fixture-step-preview-body">
                              <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>
                                <Method method={st.method} />
                                <code className="mono small">{st.path}</code>
                                <span className="small">{st.name}</span>
                              </div>
                              <div className="ai-flow-step-meta">
                                <span>预期 HTTP {st.expectedStatus}</span>
                                {(st.captures || []).map((c) => (
                                  <em key={c.name} className="ai-flow-cap-pill">
                                    产出 ${'{'}setup.{c.name}{'}'} ← {c.pointer}
                                  </em>
                                ))}
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}

                    <div className="action-group" style={{ marginTop: 6 }}>
                      <button className="btn btn--primary btn--sm" disabled={testingId === current.recipe.id} onClick={() => void runRecipeDryRun(current.recipe)}>
                        {testingId === current.recipe.id ? <LoaderCircle size={13} className="spin" /> : <Play size={13} />}
                        {testingId === current.recipe.id ? '试跑中…' : '试跑验证'}
                      </button>
                      <button className="btn btn--sm" onClick={() => openEditRecipe(current.recipe)}>编辑配方</button>
                      <button className="btn btn--sm" onClick={() => void duplicateRecipe(current.recipe)}><Copy size={13} />复制</button>
                      <button className="btn btn--danger btn--sm" onClick={() => void deleteRecipe(current.recipe)}>
                        <Trash2 size={13} />删除
                      </button>
                    </div>

                    {dryRunResult && dryRunResult.recipeId === current.recipe.id && (
                      <div className={'fixture-dryrun-box ' + (dryRunResult.passed ? 'is-ok' : 'is-fail')}>
                        <div className="row row--between">
                          <strong className="row" style={{ gap: 5 }}>
                            {dryRunResult.passed ? <CheckCircle2 size={14} /> : <XCircle size={14} />}
                            试跑{dryRunResult.passed ? '通过' : '失败'}（{dryRunResult.environmentName}）
                          </strong>
                        </div>
                        <ul className="fixture-dryrun-steps">
                          {dryRunResult.steps.map((st, idx) => (
                            <li key={idx}>
                              <span>{idx + 1}. {st.method} {st.path}</span>
                              <span>HTTP {st.actualStatus ?? '—'} · {st.durationMs ?? 0}ms · {st.outcome === 'passed' ? '通过' : (st.message || '失败')}</span>
                            </li>
                          ))}
                        </ul>
                        {Object.keys(dryRunResult.captured || {}).length > 0 && (
                          <div className="fixture-dryrun-vars">
                            <span>已提取变量：</span>
                            {Object.entries(dryRunResult.captured).map(([k, v]) => (
                              <code key={k}>{`\${${k}} = ${String(v)}`}</code>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </>
              ) : (
                <>
                  <div className="card__head">
                    <div className="card__title">{current.dataset.name}</div>
                    <Tag value="前置数据" />
                  </div>
                  <div className="card__body stack-2">
                    <dl className="kv">
                      <dt>数据来源</dt><dd>{current.dataset.source}</dd>
                      <dt>数据行数</dt><dd>{current.dataset.rowCount}</dd>
                      <dt>更新时间</dt><dd>{formatDate(current.dataset.updatedAt)}</dd>
                    </dl>
                    {datasetDetail && (
                      <pre className="code-snippet code-snippet--compact">
                        {JSON.stringify(datasetDetail.rows.slice(0, 10), null, 2)}
                      </pre>
                    )}
                    <div className="action-group">
                      <button
                        className="btn btn--primary btn--sm"
                        disabled={!datasetDetail}
                        onClick={() => datasetDetail && setEditingDataset({
                          id: datasetDetail.id,
                          name: datasetDetail.name,
                          jsonText: JSON.stringify(datasetDetail.rows, null, 2),
                        })}
                      >
                        编辑数据
                      </button>
                      <button className="btn btn--danger btn--sm" onClick={() => void deleteDataset(current.dataset)}>
                        <Trash2 size={13} />删除
                      </button>
                    </div>
                  </div>
                </>
              )
            ) : (
              <Empty>选择夹具或配方查看详情</Empty>
            )}
          </div>
          <div className="card">
            <div className="card__head"><div className="card__title">Setup / Teardown 使用方式</div></div>
            <ul className="list">
              <li><span className="t">前置造数（Setup）<span>通过可视化步骤或响应芯片提取变量（如 <code>addressId</code>），下游用例与清理钩子通过 <code>{'${setup.addressId}'}</code> 引用。</span></span></li>
              <li><span className="t">后置清理（Teardown）<span>在「测试套件」或「执行计划」绑定清理钩子，每次回归结束后自动销毁测试数据。</span></span></li>
              <li><a className="btn--link small" href="#/plans">去执行计划绑定钩子 →</a></li>
            </ul>
          </div>
        </div>
      </div>

      {editing && (
        <Modal
          title={editing.id ? '编辑数据配方' : editing.kind === 'setup' ? '新建前置造数配方 (Setup)' : '新建后置清理钩子 (Teardown)'}
          subtitle="可视化编排 HTTP 步骤（支持从接口文档选择、自动带出请求体与响应提取路径），也可切换 JSON 源码编辑。"
          onClose={() => !saving && setEditing(null)}
          variant="generation"
        >
          <div className="stack-4">
            <label className="form-field">
              配方名称
              <input value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} placeholder="例如：[地址] 造数：新增收货地址" />
            </label>
            <div className="form-row-2">
              <label className="form-field">
                钩子类型
                <select value={editing.kind} onChange={(e) => setEditing({ ...editing, kind: e.target.value as 'setup' | 'teardown' })}>
                  <option value="setup">执行前造数 (Setup)</option>
                  <option value="teardown">执行后清理 (Teardown)</option>
                </select>
              </label>
              <label className="form-field">
                适用环境（可选）
                <select value={editing.environmentId} onChange={(e) => setEditing({ ...editing, environmentId: e.target.value })}>
                  <option value="">不限环境</option>
                  {environments.map((env) => <option key={env.id} value={env.id}>{env.name}</option>)}
                </select>
              </label>
            </div>
            <label className="form-field">
              说明（可选）
              <input value={editing.description} onChange={(e) => setEditing({ ...editing, description: e.target.value })} placeholder="描述造数产出的变量或清理范围" />
            </label>

            {editing.kind === 'teardown' && allSetupVars.length > 0 && (
              <div className="flow-upstream-vars">
                <span>可用 Setup 变量（点击复制）：</span>
                {allSetupVars.map((v) => (
                  <button
                    key={v}
                    type="button"
                    className="flow-var-chip"
                    onClick={() => {
                      const expr = `\${setup.${v}}`
                      if (navigator.clipboard?.writeText) void navigator.clipboard.writeText(expr)
                      notify(`已复制 ${expr}`)
                    }}
                  >
                    <code>{`\${setup.${v}}`}</code>
                  </button>
                ))}
              </div>
            )}

            <div className="row row--between">
              <strong>HTTP 执行步骤（{editing.rawJsonMode ? 'JSON 源码' : `${editing.steps.length} 步`}）</strong>
              <button type="button" className="btn btn--sm" onClick={toggleRawJsonMode}>
                <Code2 size={13} />{editing.rawJsonMode ? '切回可视化编排' : '切换 JSON 源码'}
              </button>
            </div>

            {editing.rawJsonMode ? (
              <label className="form-field">
                步骤 JSON 数组
                <textarea
                  className="mono small"
                  rows={11}
                  spellCheck={false}
                  value={editing.stepsText}
                  onChange={(e) => setEditing({ ...editing, stepsText: e.target.value })}
                />
              </label>
            ) : (
              <div className="fixture-visual-builder">
                <div className="fixture-add-bar">
                  <select value={pickEndpointId} onChange={(e) => setPickEndpointId(e.target.value)}>
                    <option value="">从当前项目接口选择并添加步骤…</option>
                    {endpoints.map((ep) => (
                      <option key={ep.id} value={ep.id}>
                        {ep.method} {ep.path} · {ep.summary || ep.operationId || ''}
                      </option>
                    ))}
                  </select>
                  <button type="button" className="btn btn--sm" disabled={!pickEndpointId} onClick={addEndpointAsStep}>
                    <Plus size={13} />从接口添加
                  </button>
                  <button
                    type="button"
                    className="btn btn--sm"
                    onClick={() => setEditing({
                      ...editing,
                      steps: [...editing.steps, toVisualStep({ name: '自定义步骤', method: 'POST', path: '/api/', expectedStatus: 200, captures: [] })],
                    })}
                  >
                    + 空白步骤
                  </button>
                </div>

                <div className="fixture-step-editor-list">
                  {editing.steps.map((st, idx) => {
                    const matchedEp = st.endpointId ? endpointById.get(st.endpointId) : endpoints.find((e) => e.method === st.method && e.path === st.path)
                    const pointerHints = editing.kind === 'setup' ? extractResponseJsonPointers(matchedEp, String(st.expectedStatus)) : []
                    return (
                      <div key={st.key} className="fixture-step-editor-card">
                        <div className="fixture-step-editor-head">
                          <span className="ai-flow-step-no">{idx + 1}</span>
                          <input
                            className="fixture-step-name-input"
                            value={st.name}
                            onChange={(e) => updateVisualStep(st.key, { name: e.target.value })}
                            placeholder="步骤名称"
                          />
                          <div className="row" style={{ gap: 4 }}>
                            <button type="button" className="icon-button small" title="上移" disabled={idx === 0} onClick={() => moveVisualStep(idx, -1)}><ArrowUp size={13} /></button>
                            <button type="button" className="icon-button small" title="下移" disabled={idx === editing.steps.length - 1} onClick={() => moveVisualStep(idx, 1)}><ArrowDown size={13} /></button>
                            <button type="button" className="icon-button small danger-icon" title="删除步骤" disabled={editing.steps.length <= 1} onClick={() => setEditing({ ...editing, steps: editing.steps.filter((x) => x.key !== st.key) })}><Trash2 size={13} /></button>
                          </div>
                        </div>

                        <div className="fixture-step-route-row">
                          <select value={st.method} onChange={(e) => updateVisualStep(st.key, { method: e.target.value })}>
                            {['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => <option key={m}>{m}</option>)}
                          </select>
                          <input value={st.path} onChange={(e) => updateVisualStep(st.key, { path: e.target.value })} placeholder="/api/user/addresses/{id}" />
                          <input
                            type="number"
                            min={100}
                            max={599}
                            value={st.expectedStatus}
                            onChange={(e) => updateVisualStep(st.key, { expectedStatus: Number(e.target.value) })}
                            title="预期状态码"
                            style={{ width: 82 }}
                          />
                        </div>

                        {st.path.includes('{') && (
                          <label className="form-field">
                            <span className="small">路径参数 JSON（支持 {'${setup.xxx}'}）</span>
                            <textarea rows={2} className="mono small" spellCheck={false} value={st.pathValuesText} onChange={(e) => updateVisualStep(st.key, { pathValuesText: e.target.value })} placeholder='{"id": "${setup.addressId}"}' />
                          </label>
                        )}

                        {['POST', 'PUT', 'PATCH'].includes(st.method) && (
                          <label className="form-field">
                            <span className="small">请求体 JSON（可选）</span>
                            <textarea rows={3} className="mono small" spellCheck={false} value={st.bodyText} onChange={(e) => updateVisualStep(st.key, { bodyText: e.target.value })} placeholder='{"city": "北京"}' />
                          </label>
                        )}

                        <div className="fixture-step-captures">
                          <div className="row row--between">
                            <span className="small muted">响应提取变量（后续用 <code>{'${setup.变量名}'}</code> 引用）</span>
                            <button
                              type="button"
                              className="btn--link small"
                              onClick={() => updateVisualStep(st.key, { captures: [...st.captures, { name: '', pointer: '/data/id', secret: false }] })}
                            >
                              + 添加提取
                            </button>
                          </div>
                          {pointerHints.length > 0 && (
                            <div className="flow-capture-chips">
                              {pointerHints.slice(0, 8).map((p) => {
                                const exists = st.captures.some((c) => c.pointer === p.pointer)
                                return (
                                  <button
                                    key={p.pointer}
                                    type="button"
                                    className={'flow-var-chip' + (exists ? ' is-added' : '')}
                                    disabled={exists}
                                    onClick={() => updateVisualStep(st.key, { captures: [...st.captures, { name: p.varName, pointer: p.pointer, secret: false }] })}
                                  >
                                    <code>{p.pointer}</code>
                                    <em>{exists ? '已添加' : p.varName}</em>
                                  </button>
                                )
                              })}
                            </div>
                          )}
                          {st.captures.map((cap, ci) => (
                            <div key={ci} className="fixture-cap-row">
                              <input value={cap.name} placeholder="变量名，如 addressId" onChange={(e) => updateVisualStep(st.key, { captures: st.captures.map((x, j) => j === ci ? { ...x, name: e.target.value } : x) })} />
                              <input value={cap.pointer} placeholder="JSON Pointer，如 /data/id" onChange={(e) => updateVisualStep(st.key, { captures: st.captures.map((x, j) => j === ci ? { ...x, pointer: e.target.value } : x) })} />
                              <button type="button" className="icon-button small danger-icon" onClick={() => updateVisualStep(st.key, { captures: st.captures.filter((_, j) => j !== ci) })}><Trash2 size={12} /></button>
                            </div>
                          ))}
                        </div>
                      </div>
                    )
                  })}
                </div>
              </div>
            )}

            <label className="small">
              <input type="checkbox" checked={editing.enabled} onChange={(e) => setEditing({ ...editing, enabled: e.target.checked })} /> 启用此配方
            </label>
            {formError && <div className="form-error">{formError}</div>}
          </div>
          <div className="modal-actions">
            <button className="button-quiet" onClick={() => setEditing(null)} disabled={saving}>取消</button>
            <button className="button-primary" onClick={() => void saveRecipe()} disabled={saving || !editing.name.trim()}>
              {saving ? '保存中…' : '保存配方'}
            </button>
          </div>
        </Modal>
      )}

      {editingDataset && (
        <Modal title="编辑前置数据集" subtitle="修改 JSON 数组后将用于生成参数化测试用例。" onClose={() => !saving && setEditingDataset(null)}>
          <div className="stack-4">
            <label className="form-field">
              数据集名称
              <input value={editingDataset.name} onChange={(e) => setEditingDataset({ ...editingDataset, name: e.target.value })} />
            </label>
            <label className="form-field">
              JSON 数据行
              <textarea className="mono small" rows={10} spellCheck={false} value={editingDataset.jsonText} onChange={(e) => setEditingDataset({ ...editingDataset, jsonText: e.target.value })} />
            </label>
          </div>
          <div className="modal-actions">
            <button className="button-quiet" disabled={saving} onClick={() => setEditingDataset(null)}>取消</button>
            <button className="button-primary" disabled={saving || !editingDataset.name.trim()} onClick={() => void saveDatasetEdit()}>
              {saving ? '保存中…' : '保存数据集'}
            </button>
          </div>
        </Modal>
      )}
    </Frame>
  )
}
