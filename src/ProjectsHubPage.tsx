import { useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { Archive, ArrowRight, Check, Edit3, RotateCcw } from 'lucide-react'
import { Empty, Frame, Pills, Platform, Primary, SearchBox, Select, Tag } from './reference/Layout'
import { Modal } from './WorkbenchUI'
import { api, jsonBody } from './lib/api'
import { formatDate } from './lib/formatDate'
import type { ProjectPortfolioItem, ProjectSummary } from './types'

export const PROJECT_COLORS = [
  { label: '工程蓝', value: '#1d4ed8' },
  { label: '青碧', value: '#0f8f8e' },
  { label: '森绿', value: '#13855a' },
  { label: '琥珀', value: '#b45309' },
  { label: '靛紫', value: '#7c3aed' },
  { label: '赤红', value: '#c0362c' },
  { label: '天蓝', value: '#0284c7' },
  { label: '冷灰', value: '#475569' },
]

export function ProjectFormModal({
  project,
  onClose,
  onSaved,
}: {
  project?: ProjectSummary | null
  onClose: () => void
  onSaved: (saved: ProjectSummary, created: boolean) => Promise<void>
}) {
  const { notify } = useContext(Platform)
  const [name, setName] = useState(project?.name || '')
  const [slug, setSlug] = useState(project?.slug || '')
  const [businessLine, setBusinessLine] = useState(project?.businessLine || '')
  const [description, setDescription] = useState(project?.description || '')
  const [color, setColor] = useState(project?.color || '#1d4ed8')
  const [seedEnvironments, setSeedEnvironments] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const submit = async () => {
    if (!name.trim() || saving) return
    setSaving(true)
    setError('')
    try {
      if (project) {
        const updated = await api<ProjectSummary>(`/projects/${project.id}`, {
          ...jsonBody({
            name: name.trim(),
            description: description.trim(),
            businessLine: businessLine.trim(),
            color,
          }),
          method: 'PATCH',
        })
        await onSaved(updated, false)
      } else {
        const created = await api<ProjectSummary>('/projects', jsonBody({
          name: name.trim(),
          slug: slug.trim() || undefined,
          description: description.trim(),
          businessLine: businessLine.trim(),
          color,
          seedEnvironments,
        }))
        await onSaved(created, true)
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : '保存项目失败'
      setError(msg)
      notify(msg)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      title={project ? `编辑项目 · ${project.name}` : '新建业务线项目'}
      subtitle="每个项目拥有完全隔离的接口目录、用例库、环境密钥、执行计划与测试报告。"
      onClose={onClose}
    >
      <div className="stack-4">
        <div className="form-row-2">
          <label className="form-field">
            项目名称
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="例如：电商交易平台"
              autoFocus
            />
          </label>
          <label className="form-field">
            所属业务线（可选）
            <input
              value={businessLine}
              onChange={(e) => setBusinessLine(e.target.value)}
              placeholder="例如：核心电商 / 会员营销"
            />
          </label>
        </div>

        {!project && (
          <label className="form-field">
            项目标识 Slug（可选，用于 URL 与 CI 集成）
            <input
              className="mono"
              value={slug}
              onChange={(e) => setSlug(e.target.value)}
              placeholder="例如：ecommerce-trade（留空自动生成）"
            />
          </label>
        )}

        <label className="form-field">
          项目说明（可选）
          <input
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="例如：负责订单、购物车、支付与履约核心链路自动化回归"
          />
        </label>

        <div className="form-field">
          <span>项目色标（用于侧栏切换器与顶栏上下文标识，防止跨业务线误操作）</span>
          <div className="color-swatches" role="radiogroup" aria-label="选择项目色标">
            {PROJECT_COLORS.map((swatch) => (
              <button
                key={swatch.value}
                type="button"
                className={'color-swatch' + (color === swatch.value ? ' is-active' : '')}
                style={{ background: swatch.value }}
                title={swatch.label}
                aria-label={swatch.label}
                aria-checked={color === swatch.value}
                role="radio"
                onClick={() => setColor(swatch.value)}
              >
                {color === swatch.value && <Check size={13} color="#fff" strokeWidth={2.5} />}
              </button>
            ))}
          </div>
        </div>

        {!project && (
          <label className="small">
            <input
              type="checkbox"
              checked={seedEnvironments}
              onChange={(e) => setSeedEnvironments(e.target.checked)}
            />{' '}
            自动初始化标准环境模板（开发环境 / 测试环境 / 预发环境）
          </label>
        )}

        {error && <div className="form-error" role="alert">{error}</div>}
      </div>

      <div className="modal-actions">
        <button className="btn" onClick={onClose} disabled={saving}>取消</button>
        <button className="btn btn--primary" disabled={saving || !name.trim()} onClick={() => void submit()}>
          {saving ? '保存中…' : project ? '保存修改' : '创建并进入'}
        </button>
      </div>
    </Modal>
  )
}

export function ProjectsHubPage({
  activeProjectId,
  isAdmin,
  onEnterProject,
  onProjectsChanged,
}: {
  activeProjectId: string
  isAdmin: boolean
  onEnterProject: (projectId: string, navigateToOverview?: boolean) => void
  onProjectsChanged: () => Promise<void>
}) {
  const { notify } = useContext(Platform)
  const [items, setItems] = useState<ProjectPortfolioItem[]>([])
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [lineFilter, setLineFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('活跃项目')
  const [editing, setEditing] = useState<ProjectSummary | null | 'new'>(null)
  const [busyId, setBusyId] = useState('')

  const loadPortfolio = useCallback(async () => {
    setLoading(true)
    try {
      const res = await api<{ items: ProjectPortfolioItem[] }>('/projects/overview')
      setItems(res.items)
    } catch (e) {
      notify(e instanceof Error ? e.message : '加载项目总览失败')
    } finally {
      setLoading(false)
    }
  }, [notify])

  useEffect(() => {
    void loadPortfolio()
  }, [loadPortfolio])

  const businessLines = useMemo(
    () => Array.from(new Set(items.map((p) => p.businessLine).filter((v): v is string => !!v))).sort((a, b) => a.localeCompare(b, 'zh-CN')),
    [items],
  )

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return items.filter((item) => {
      const isArchived = !!item.archivedAt
      if (statusFilter === '活跃项目' && isArchived) return false
      if (statusFilter === '已归档' && !isArchived) return false
      if (lineFilter && (item.businessLine || '') !== lineFilter) return false
      if (!q) return true
      return [item.name, item.slug, item.businessLine || '', item.description].join(' ').toLowerCase().includes(q)
    })
  }, [items, query, lineFilter, statusFilter])

  const activeCount = items.filter((item) => !item.archivedAt).length
  const archivedCount = items.length - activeCount

  const toggleArchive = async (item: ProjectPortfolioItem) => {
    const nextArchived = !item.archivedAt
    if (nextArchived && !window.confirm(`确认归档项目「${item.name}」？归档后数据会保留，可随时恢复。`)) return
    setBusyId(item.id)
    try {
      await api(`/projects/${item.id}`, { ...jsonBody({ archived: nextArchived }), method: 'PATCH' })
      await Promise.all([loadPortfolio(), onProjectsChanged()])
      notify(nextArchived ? `已归档项目「${item.name}」` : `已恢复项目「${item.name}」`)
    } catch (e) {
      notify(e instanceof Error ? e.message : '操作失败')
    } finally {
      setBusyId('')
    }
  }

  return (
    <Frame
      count={`${activeCount} 个活跃项目${archivedCount ? ` · ${archivedCount} 个已归档` : ''}`}
      actions={<Primary onClick={() => setEditing('new')}>新建业务线项目</Primary>}
      onRefresh={async () => {
        await Promise.all([loadPortfolio(), onProjectsChanged()])
      }}
    >
      <div className="stack-4">
        <div className="card">
          <div className="toolbar">
            <SearchBox value={query} set={setQuery} label="搜索项目" placeholder="搜索项目名称、业务线或标识..." />
            <Pills
              labels={['全部', '活跃项目', '已归档']}
              values={items.map((p) => (p.archivedAt ? '已归档' : '活跃项目'))}
              value={statusFilter}
              set={setStatusFilter}
            />
            {businessLines.length > 0 && (
              <Select label="按业务线筛选" value={lineFilter} set={setLineFilter}>
                <option value="">全部业务线</option>
                {businessLines.map((line) => (
                  <option key={line} value={line}>{line}</option>
                ))}
              </Select>
            )}
          </div>
        </div>

        {loading ? (
          <div className="card"><Empty>正在加载项目空间与质量统计…</Empty></div>
        ) : !filtered.length ? (
          <div className="card">
            <Empty>
              {items.length ? '没有符合筛选条件的项目' : '还没有项目空间，点击右上角「新建业务线项目」开始按业务线隔离管理'}
            </Empty>
          </div>
        ) : (
          <div className="project-grid">
            {filtered.map((item) => {
              const isCurrent = item.id === activeProjectId
              const canEdit = isAdmin || item.role === 'owner'
              const accent = item.color || '#1d4ed8'
              const passRateText = item.stats.passRate7d != null ? `${item.stats.passRate7d}%` : '—'
              return (
                <article
                  key={item.id}
                  className={'project-card' + (isCurrent ? ' is-current' : '') + (item.archivedAt ? ' is-archived' : '')}
                  onClick={() => onEnterProject(item.id, true)}
                >
                  <div className="project-card__head">
                    <span className="project-dot project-dot--lg" style={{ background: accent }} aria-hidden="true" />
                    <div className="project-card__title-wrap">
                      <h2 className="project-card__title">{item.name}</h2>
                      <div className="project-card__meta">
                        <code className="mono">{item.slug}</code>
                        {item.businessLine && <span className="project-line-badge">{item.businessLine}</span>}
                      </div>
                    </div>
                    <Tag value={item.archivedAt ? '已停用' : isCurrent ? '已激活' : '就绪'} />
                  </div>

                  <p className="project-card__desc">{item.description || '暂无项目说明'}</p>

                  <dl className="project-card__kpis">
                    <div>
                      <dt>接口</dt>
                      <dd>{item.stats.endpointCount}</dd>
                    </div>
                    <div>
                      <dt>用例</dt>
                      <dd>{item.stats.caseCount}</dd>
                    </div>
                    <div>
                      <dt>计划</dt>
                      <dd>{item.stats.planCount}</dd>
                    </div>
                    <div>
                      <dt>7日通过率</dt>
                      <dd className={item.stats.passRate7d != null && item.stats.passRate7d < 90 ? 'is-warn' : ''}>
                        {passRateText}
                      </dd>
                    </div>
                  </dl>

                  <div className="project-card__lastrun">
                    {item.lastRun ? (
                      <>
                        <span className={'status status--' + (item.lastRun.status === 'passed' ? 'ok' : item.lastRun.status === 'failed' || item.lastRun.status === 'error' ? 'fail' : 'run')}>
                          最近执行：{item.lastRun.name}
                        </span>
                        <span className="small muted">{formatDate(item.lastRun.startedAt)}</span>
                      </>
                    ) : (
                      <span className="small muted">近 7 天暂无执行记录 · {item.stats.envCount} 个环境</span>
                    )}
                  </div>

                  <div className="project-card__foot" onClick={(e) => e.stopPropagation()}>
                    <button
                      type="button"
                      className={isCurrent ? 'btn btn--sm' : 'btn btn--primary btn--sm'}
                      onClick={() => onEnterProject(item.id, true)}
                    >
                      {isCurrent ? '进入当前工作台' : '进入工作台'}
                      <ArrowRight size={13} />
                    </button>
                    <span className="grow" />
                    {canEdit && (
                      <button
                        type="button"
                        className="icon-btn"
                        title="编辑项目信息与色标"
                        aria-label={`编辑 ${item.name}`}
                        onClick={() => setEditing(item)}
                      >
                        <Edit3 size={14} />
                      </button>
                    )}
                    {canEdit && item.id !== 'default' && (
                      <button
                        type="button"
                        className="icon-btn"
                        disabled={busyId === item.id}
                        title={item.archivedAt ? '恢复项目' : '归档项目'}
                        aria-label={item.archivedAt ? `恢复 ${item.name}` : `归档 ${item.name}`}
                        onClick={() => void toggleArchive(item)}
                      >
                        {item.archivedAt ? <RotateCcw size={14} /> : <Archive size={14} />}
                      </button>
                    )}
                  </div>
                </article>
              )
            })}
          </div>
        )}
      </div>

      {editing && (
        <ProjectFormModal
          project={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={async (saved, created) => {
            setEditing(null)
            await Promise.all([loadPortfolio(), onProjectsChanged()])
            if (created) {
              notify(`已创建业务线项目「${saved.name}」并初始化默认环境`)
              onEnterProject(saved.id, true)
            } else {
              notify(`已更新项目「${saved.name}」`)
            }
          }}
        />
      )}
    </Frame>
  )
}
