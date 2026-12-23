import { useCallback, useContext, useEffect, useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import { Empty, Frame, Icon, Pills, Platform, Primary, Stamp, Tag } from './reference/Layout'
import { Table } from './reference/Table'
import { Modal } from './WorkbenchUI'
import { api, jsonBody } from './lib/api'
import { formatDate } from './lib/formatDate'
import type { DataRecipe, FlowStep, TestEnvironment } from './types'

type DatasetItem = { id: string; name: string; source: string; rowCount: number; updatedAt: string }

type EditableRecipe = {
  id?: string
  name: string
  description: string
  kind: 'setup' | 'teardown'
  environmentId: string
  enabled: boolean
  stepsText: string
}

const DEFAULT_SETUP_STEPS: FlowStep[] = [
  {
    name: '创建测试数据',
    method: 'POST',
    path: '/api/orders',
    expectedStatus: 200,
    body: { remark: 'setup-fixture' },
    captures: [{ name: 'recordId', pointer: '/data/id', secret: false }],
  },
]

const DEFAULT_TEARDOWN_STEPS: FlowStep[] = [
  {
    name: '清理测试数据',
    method: 'DELETE',
    path: '/api/orders/${setup.recordId}',
    expectedStatus: 200,
    captures: [],
  },
]

export function DatasetsPage({
  projectId,
  datasets,
  environments,
  onImport,
}: {
  projectId: string
  datasets: DatasetItem[]
  environments: TestEnvironment[]
  onImport: () => void
}) {
  const { notify } = useContext(Platform)
  const [type, setType] = useState('全部')
  const [recipes, setRecipes] = useState<DataRecipe[]>([])
  const [selectedKey, setSelectedKey] = useState('')
  const [editing, setEditing] = useState<EditableRecipe | null>(null)
  const [saving, setSaving] = useState(false)
  const [formError, setFormError] = useState('')

  const loadRecipes = useCallback(async () => {
    try {
      const data = await api<{ items: DataRecipe[] }>('/recipes')
      setRecipes(data.items)
    } catch {
      setRecipes([])
    }
  }, [])

  useEffect(() => {
    void loadRecipes()
  }, [loadRecipes, projectId])

  type RowItem =
    | { key: string; category: '前置数据'; name: string; sub: string; trigger: string; updatedAt: string; dataset: DatasetItem }
    | { key: string; category: '造数配方' | '清理钩子'; name: string; sub: string; trigger: string; updatedAt: string; recipe: DataRecipe }

  const allRows: RowItem[] = [
    ...recipes.map((r) => ({
      key: `recipe:${r.id}`,
      category: (r.kind === 'setup' ? '造数配方' : '清理钩子') as '造数配方' | '清理钩子',
      name: r.name,
      sub: `${r.stepCount} 个 HTTP 步骤${r.enabled ? '' : ' · 已停用'}`,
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

  const rows = type === '全部' ? allRows : allRows.filter((item) => item.category === type)
  const current = rows.find((item) => item.key === selectedKey) || rows[0]

  const openNewRecipe = (kind: 'setup' | 'teardown') => {
    setFormError('')
    setEditing({
      name: '',
      description: '',
      kind,
      environmentId: '',
      enabled: true,
      stepsText: JSON.stringify(kind === 'setup' ? DEFAULT_SETUP_STEPS : DEFAULT_TEARDOWN_STEPS, null, 2),
    })
  }

  const openEditRecipe = (recipe: DataRecipe) => {
    setFormError('')
    setEditing({
      id: recipe.id,
      name: recipe.name,
      description: recipe.description,
      kind: recipe.kind,
      environmentId: recipe.environmentId || '',
      enabled: recipe.enabled,
      stepsText: JSON.stringify(recipe.steps, null, 2),
    })
  }

  const saveRecipe = async () => {
    if (!editing) return
    setFormError('')
    let parsedSteps: unknown
    try {
      parsedSteps = JSON.parse(editing.stepsText)
    } catch {
      setFormError('步骤 JSON 格式无效，请检查语法')
      return
    }
    if (!Array.isArray(parsedSteps) || !parsedSteps.length) {
      setFormError('请至少配置 1 个 HTTP 步骤')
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

  const deleteRecipe = async (recipe: DataRecipe) => {
    if (!window.confirm(`确认删除「${recipe.name}」？关联执行计划上的钩子引用将自动解绑。`)) return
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

  return (
    <Frame
      count={`${allRows.length} 个夹具 · ${recipes.filter((r) => r.kind === 'setup').length} 个造数 · ${recipes.filter((r) => r.kind === 'teardown').length} 个清理`}
      desc="管理参数化 JSON 数据集，以及可在执行计划前后自动运行的通用 HTTP 造数配方（Setup）与清理钩子（Teardown）。"
      actions={
        <div className="row" style={{ gap: 8 }}>
          <button className="btn" onClick={onImport}><Icon name="plus" />导入数据集</button>
          <button className="btn" onClick={() => openNewRecipe('teardown')}><Plus size={13} />新建清理钩子</button>
          <Primary onClick={() => openNewRecipe('setup')}>新建造数配方</Primary>
        </div>
      }
    >
      <div className="split split--wide">
        <div className="card">
          <div className="toolbar">
            <Pills
              labels={['全部', '造数配方', '清理钩子', '前置数据', '变量集']}
              values={allRows.map((item) => item.category)}
              value={type}
              set={setType}
            />
            <span className="grow" />
            <button className="btn btn--sm" onClick={() => openNewRecipe('setup')}><Icon name="plus" />新建配方</button>
          </div>
          <Table
            view="fixtures"
            empty={
              !rows.length
                ? type === '变量集'
                  ? '环境变量集在「测试环境」页面集中维护（支持服务端加密托管）'
                  : '暂无数据夹具，可新建 Setup 造数配方、Teardown 清理钩子或导入 JSON 数据集'
                : undefined
            }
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
                    <button className="btn--link small" onClick={() => openEditRecipe(item.recipe)}>编辑</button>
                  ) : (
                    <button className="btn--link small" onClick={() => setSelectedKey(item.key)}>详情</button>
                  )}
                </td>
              </tr>
            ))}
          </Table>
          <div className="card__body small muted">共 {rows.length} 个夹具</div>
        </div>

        <div className="stack-4">
          <div className="card">
            {current ? (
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
                      <dt>步骤数</dt>
                      <dd>{current.recipe.stepCount} 步</dd>
                      <dt>更新时间</dt>
                      <dd>{formatDate(current.recipe.updatedAt)}</dd>
                    </dl>
                    <pre className="mono small" style={{ maxHeight: 200, overflow: 'auto', padding: 10, borderRadius: 8, background: 'var(--bg-muted, #f6f7f9)' }}>
                      {JSON.stringify(current.recipe.steps, null, 2)}
                    </pre>
                    <div className="row" style={{ gap: 8 }}>
                      <button className="btn btn--primary btn--sm" onClick={() => openEditRecipe(current.recipe)}>编辑配方</button>
                      <button className="btn btn--danger btn--sm" onClick={() => void deleteRecipe(current.recipe)}>
                        <Trash2 size={13} />删除
                      </button>
                    </div>
                  </div>
                </>
              ) : (
                <>
                  <div className="card__head">
                    <div className="card__title">{current.dataset.name}</div>
                    <Tag value="前置数据" />
                  </div>
                  <div className="card__body">
                    <dl className="kv">
                      <dt>数据来源</dt><dd>{current.dataset.source}</dd>
                      <dt>数据行数</dt><dd>{current.dataset.rowCount}</dd>
                      <dt>更新时间</dt><dd>{formatDate(current.dataset.updatedAt)}</dd>
                    </dl>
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
              <li><span className="t">前置造数（Setup）<span>通过 captures 提取响应字段（如 <code>recordId</code>），下游用例可通过 <code>{'${setup.recordId}'}</code> 直接引用。</span></span></li>
              <li><span className="t">后置清理（Teardown）<span>在「执行计划」绑定清理钩子，每次回归结束后自动销毁测试数据，保持环境干净。</span></span></li>
              <li><a className="btn--link small" href="#/plans">去执行计划绑定钩子 →</a></li>
            </ul>
          </div>
        </div>
      </div>

      {editing && (
        <Modal
          title={editing.id ? '编辑数据配方' : editing.kind === 'setup' ? '新建前置造数配方 (Setup)' : '新建后置清理钩子 (Teardown)'}
          subtitle="配置一组按序执行的 HTTP 请求步骤，支持变量引用与 JSON Pointer 响应提取。"
          onClose={() => setEditing(null)}
        >
          <div className="stack-4">
            <label className="form-field">
              配方名称
              <input value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} placeholder="例如：创建临时订单与账号" />
            </label>
            <div className="row" style={{ gap: 12 }}>
              <label className="form-field" style={{ flex: 1 }}>
                钩子类型
                <select value={editing.kind} onChange={(e) => setEditing({ ...editing, kind: e.target.value as 'setup' | 'teardown' })}>
                  <option value="setup">执行前造数 (Setup)</option>
                  <option value="teardown">执行后清理 (Teardown)</option>
                </select>
              </label>
              <label className="form-field" style={{ flex: 1 }}>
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
            <label className="form-field">
              HTTP 步骤定义 JSON（数组，每项含 method / path / expectedStatus / body / captures）
              <textarea
                className="mono small"
                rows={10}
                spellCheck={false}
                value={editing.stepsText}
                onChange={(e) => setEditing({ ...editing, stepsText: e.target.value })}
              />
            </label>
            <label className="small">
              <input type="checkbox" checked={editing.enabled} onChange={(e) => setEditing({ ...editing, enabled: e.target.checked })} /> 启用此配方
            </label>
            {formError && <div className="form-error">{formError}</div>}
          </div>
          <div className="modal-actions">
            <button className="btn" onClick={() => setEditing(null)}>取消</button>
            <button className="btn btn--primary" disabled={saving || !editing.name.trim()} onClick={() => void saveRecipe()}>
              {saving ? '保存中…' : '保存配方'}
            </button>
          </div>
        </Modal>
      )}
    </Frame>
  )
}
