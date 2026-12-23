import { useCallback, useContext, useEffect, useState } from 'react'
import { Copy, KeyRound, Plus, Trash2, UserPlus } from 'lucide-react'
import { Empty, Frame, Platform, Primary, Tag } from './reference/Layout'
import { Modal } from './WorkbenchUI'
import { api, jsonBody } from './lib/api'
import { formatDate } from './lib/formatDate'
import type { ApiTokenItem, PlatformUser, ProjectMember, ProjectRole, ProjectSummary } from './types'

const ROLE_LABELS: Record<ProjectRole, string> = {
  owner: '负责人 (Owner)',
  qa: '测试工程师 (QA)',
  dev: '研发工程师 (Dev)',
  viewer: '只读访客 (Viewer)',
}

const ALL_SCOPES = ['read', 'run', 'write', 'ci'] as const

export function TeamProjectsPage({
  user,
  projects,
  activeProjectId,
  onSelectProject,
  onProjectsChanged,
}: {
  user: PlatformUser | null
  projects: ProjectSummary[]
  activeProjectId: string
  onSelectProject: (projectId: string) => void
  onProjectsChanged: () => Promise<void>
}) {
  const { notify } = useContext(Platform)
  const activeProject = projects.find((item) => item.id === activeProjectId) || projects[0]
  const canManageProject = user?.role === 'admin' || activeProject?.role === 'owner'
  const isAdmin = user?.role === 'admin'

  const [members, setMembers] = useState<ProjectMember[]>([])
  const [tokens, setTokens] = useState<ApiTokenItem[]>([])
  const [users, setUsers] = useState<PlatformUser[]>([])
  const [busy, setBusy] = useState(false)

  const [newProjectModal, setNewProjectModal] = useState(false)
  const [projectName, setProjectName] = useState('')
  const [projectSlug, setProjectSlug] = useState('')
  const [projectDesc, setProjectDesc] = useState('')

  const [memberModal, setMemberModal] = useState(false)
  const [memberUserId, setMemberUserId] = useState('')
  const [memberRole, setMemberRole] = useState<ProjectRole>('qa')

  const [tokenModal, setTokenModal] = useState(false)
  const [tokenName, setTokenName] = useState('')
  const [tokenScopes, setTokenScopes] = useState<string[]>(['read', 'run', 'ci'])
  const [tokenDays, setTokenDays] = useState(90)
  const [createdToken, setCreatedToken] = useState<{ name: string; token: string } | null>(null)

  const [userModal, setUserModal] = useState(false)
  const [newUsername, setNewUsername] = useState('')
  const [newDisplayName, setNewDisplayName] = useState('')
  const [newEmail, setNewEmail] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [newRole, setNewRole] = useState<'admin' | 'member'>('member')

  const loadDetails = useCallback(async () => {
    if (!activeProject) return
    try {
      const memberRes = await api<{ items: ProjectMember[] }>(`/projects/${activeProject.id}/members`)
      setMembers(memberRes.items)
    } catch {
      setMembers([])
    }
    if (canManageProject) {
      try {
        const tokenRes = await api<{ items: ApiTokenItem[] }>(`/projects/${activeProject.id}/tokens`)
        setTokens(tokenRes.items)
      } catch {
        setTokens([])
      }
    } else {
      setTokens([])
    }
    if (isAdmin) {
      try {
        const userRes = await api<{ items: PlatformUser[] }>('/users')
        setUsers(userRes.items)
      } catch {
        setUsers([])
      }
    }
  }, [activeProject, canManageProject, isAdmin])

  useEffect(() => {
    void loadDetails()
  }, [loadDetails])

  async function createProject() {
    if (!projectName.trim() || busy) return
    setBusy(true)
    try {
      const created = await api<ProjectSummary>('/projects', jsonBody({
        name: projectName.trim(),
        slug: projectSlug.trim() || undefined,
        description: projectDesc.trim(),
      }))
      setNewProjectModal(false)
      setProjectName('')
      setProjectSlug('')
      setProjectDesc('')
      await onProjectsChanged()
      onSelectProject(created.id)
      notify(`已创建并切换到项目「${created.name}」`)
    } catch (error) {
      notify(error instanceof Error ? error.message : '创建项目失败')
    } finally {
      setBusy(false)
    }
  }

  async function addMember() {
    if (!activeProject || !memberUserId || busy) return
    setBusy(true)
    try {
      await api(`/projects/${activeProject.id}/members`, jsonBody({ userId: memberUserId, role: memberRole }))
      setMemberModal(false)
      setMemberUserId('')
      await loadDetails()
      notify('已更新项目成员权限')
    } catch (error) {
      notify(error instanceof Error ? error.message : '添加成员失败')
    } finally {
      setBusy(false)
    }
  }

  async function removeMember(userId: string) {
    if (!activeProject || busy || !window.confirm('确定从当前项目移除该成员？')) return
    setBusy(true)
    try {
      await api(`/projects/${activeProject.id}/members/${userId}`, { method: 'DELETE' })
      await loadDetails()
      notify('已移除项目成员')
    } catch (error) {
      notify(error instanceof Error ? error.message : '移除成员失败')
    } finally {
      setBusy(false)
    }
  }

  async function createToken() {
    if (!activeProject || !tokenName.trim() || !tokenScopes.length || busy) return
    setBusy(true)
    try {
      const result = await api<{ name: string; token: string }>(`/projects/${activeProject.id}/tokens`, jsonBody({
        name: tokenName.trim(),
        scopes: tokenScopes,
        expiresInDays: tokenDays,
      }))
      setTokenModal(false)
      setTokenName('')
      setCreatedToken(result)
      await loadDetails()
    } catch (error) {
      notify(error instanceof Error ? error.message : '生成令牌失败')
    } finally {
      setBusy(false)
    }
  }

  async function revokeToken(tokenId: string) {
    if (!activeProject || busy || !window.confirm('撤销后使用该 Token 的 CI 流水线将立即失效，确认撤销？')) return
    setBusy(true)
    try {
      await api(`/projects/${activeProject.id}/tokens/${tokenId}`, { method: 'DELETE' })
      await loadDetails()
      notify('已撤销 API Token')
    } catch (error) {
      notify(error instanceof Error ? error.message : '撤销令牌失败')
    } finally {
      setBusy(false)
    }
  }

  async function createUser() {
    if (!newUsername.trim() || newPassword.length < 6 || busy) return
    setBusy(true)
    try {
      await api('/users', jsonBody({
        username: newUsername.trim(),
        displayName: newDisplayName.trim() || undefined,
        email: newEmail.trim() || undefined,
        password: newPassword,
        role: newRole,
      }))
      setUserModal(false)
      setNewUsername('')
      setNewDisplayName('')
      setNewEmail('')
      setNewPassword('')
      await loadDetails()
      notify('已创建团队成员账号')
    } catch (error) {
      notify(error instanceof Error ? error.message : '创建用户失败')
    } finally {
      setBusy(false)
    }
  }

  async function toggleUserActive(target: PlatformUser) {
    if (busy) return
    setBusy(true)
    try {
      await api(`/users/${target.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ isActive: !target.isActive }),
      })
      await loadDetails()
      notify(target.isActive ? `已停用 ${target.username}` : `已启用 ${target.username}`)
    } catch (error) {
      notify(error instanceof Error ? error.message : '更新账号状态失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Frame
      count={`${projects.length} 个项目`}
      actions={<Primary onClick={() => setNewProjectModal(true)}>新建项目</Primary>}
      onRefresh={async () => {
        await onProjectsChanged()
        await loadDetails()
      }}
    >
      <div className="stack-4">
        <section className="card">
          <div className="card__head">
            <div className="card__title">项目空间</div>
            <span className="card__sub">不同项目的接口文档、用例、环境、报告与 Agent 任务完全隔离</span>
          </div>
          <ul className="list">
            {projects.map((item) => (
              <li key={item.id}>
                <span className="project-dot project-dot--lg" style={{ background: item.color || '#1d4ed8' }} aria-hidden="true" />
                <span className="t">
                  <strong>{item.name}</strong>{' '}
                  {item.businessLine && <span className="project-line-badge" style={{ display: 'inline-flex', marginLeft: 4 }}>{item.businessLine}</span>}
                  <span>{item.slug} · {item.description || '无描述'}</span>
                </span>
                <Tag value={item.archivedAt ? '已停用' : item.id === activeProject?.id ? '已激活' : ROLE_LABELS[item.role]} />
                {item.id !== activeProject?.id && (
                  <button className="btn btn--sm" onClick={() => onSelectProject(item.id)}>切换</button>
                )}
              </li>
            ))}
          </ul>
        </section>

        {activeProject && (
          <div className="split split--wide">
            <section className="card">
              <div className="card__head">
                <div className="card__title">项目成员 · {activeProject.name}</div>
                <span className="grow" />
                {canManageProject && (
                  <button className="btn btn--sm" onClick={() => setMemberModal(true)}>
                    <UserPlus size={14} /> 添加成员
                  </button>
                )}
              </div>
              {members.length ? (
                <ul className="list">
                  {members.map((member) => (
                    <li key={member.userId}>
                      <span className="t">
                        {member.displayName} ({member.username})
                        <span>{ROLE_LABELS[member.role]} · 加入于 {formatDate(member.createdAt)}</span>
                      </span>
                      {canManageProject && (
                        <button className="btn--link small" onClick={() => void removeMember(member.userId)}>
                          <Trash2 size={13} /> 移除
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <Empty>暂未单独分配项目成员（系统管理员默认拥有所有项目负责人权限）</Empty>
              )}
            </section>

            <section className="card">
              <div className="card__head">
                <div className="card__title">CI / API Token · {activeProject.name}</div>
                <span className="grow" />
                {canManageProject && (
                  <button className="btn btn--sm" onClick={() => setTokenModal(true)}>
                    <KeyRound size={14} /> 生成 Token
                  </button>
                )}
              </div>
              {!canManageProject ? (
                <Empty>仅项目负责人或系统管理员可管理 CI API Token</Empty>
              ) : tokens.length ? (
                <ul className="list">
                  {tokens.map((token) => (
                    <li key={token.id}>
                      <span className="t">
                        {token.name} <code className="mono">{token.tokenPrefix}…</code>
                        <span>权限：{token.scopes.join(', ')} · {token.lastUsedAt ? `最近使用 ${formatDate(token.lastUsedAt)}` : '尚未使用'}</span>
                      </span>
                      <Tag value={token.revokedAt ? '已停用' : '正常'} />
                      {!token.revokedAt && (
                        <button className="btn--link small" onClick={() => void revokeToken(token.id)}>撤销</button>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <Empty>生成项目级 API Token，用于 GitLab CI / GitHub Actions 触发测试与查询门禁</Empty>
              )}
            </section>
          </div>
        )}

        {isAdmin && (
          <section className="card">
            <div className="card__head">
              <div className="card__title">团队账号管理</div>
              <span className="grow" />
              <button className="btn btn--sm" onClick={() => setUserModal(true)}>
                <Plus size={14} /> 新建账号
              </button>
            </div>
            {users.length ? (
              <ul className="list">
                {users.map((item) => (
                  <li key={item.id}>
                    <span className="t">
                      {item.displayName} ({item.username})
                      <span>{item.email || '未填邮箱'} · {item.role === 'admin' ? '系统管理员' : '普通成员'}</span>
                    </span>
                    <Tag value={item.isActive ? '正常' : '已停用'} />
                    {item.id !== user?.id && (
                      <button className="btn btn--sm" onClick={() => void toggleUserActive(item)}>
                        {item.isActive ? '停用' : '启用'}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <Empty>当前处于本地免登录模式，尚未创建团队账号</Empty>
            )}
          </section>
        )}
      </div>

      {newProjectModal && (
        <Modal title="新建项目空间" subtitle="为独立业务线或微服务创建隔离的测试空间。" onClose={() => setNewProjectModal(false)}>
          <label className="form-field">
            项目名称
            <input value={projectName} onChange={(e) => setProjectName(e.target.value)} placeholder="例如：订单中心" />
          </label>
          <label className="form-field">
            项目标识（可选，小写字母/数字/连字符）
            <input value={projectSlug} onChange={(e) => setProjectSlug(e.target.value)} placeholder="例如：order-service" />
          </label>
          <label className="form-field">
            说明（可选）
            <input value={projectDesc} onChange={(e) => setProjectDesc(e.target.value)} placeholder="核心交易与结算接口自动化" />
          </label>
          <div className="modal-actions">
            <button className="btn" onClick={() => setNewProjectModal(false)}>取消</button>
            <button className="btn btn--primary" disabled={busy || !projectName.trim()} onClick={() => void createProject()}>创建</button>
          </div>
        </Modal>
      )}

      {memberModal && (
        <Modal title="添加项目成员" subtitle={`为「${activeProject?.name}」分配访问角色`} onClose={() => setMemberModal(false)}>
          <label className="form-field">
            选择成员
            <select value={memberUserId} onChange={(e) => setMemberUserId(e.target.value)}>
              <option value="">请选择团队账号</option>
              {users.map((item) => (
                <option key={item.id} value={item.id}>{item.displayName} ({item.username})</option>
              ))}
            </select>
          </label>
          <label className="form-field">
            项目角色
            <select value={memberRole} onChange={(e) => setMemberRole(e.target.value as ProjectRole)}>
              {(Object.keys(ROLE_LABELS) as ProjectRole[]).map((role) => (
                <option key={role} value={role}>{ROLE_LABELS[role]}</option>
              ))}
            </select>
          </label>
          <div className="modal-actions">
            <button className="btn" onClick={() => setMemberModal(false)}>取消</button>
            <button className="btn btn--primary" disabled={busy || !memberUserId} onClick={() => void addMember()}>保存</button>
          </div>
        </Modal>
      )}

      {tokenModal && (
        <Modal title="生成 CI API Token" subtitle="Token 仅在创建成功时展示一次明文，请妥善存入 CI Secrets。" onClose={() => setTokenModal(false)}>
          <label className="form-field">
            令牌名称
            <input value={tokenName} onChange={(e) => setTokenName(e.target.value)} placeholder="例如：GitLab CI 预发回归" />
          </label>
          <div className="form-field">
            <span>权限范围</span>
            <div className="scope-grid">
              {ALL_SCOPES.map((scope) => (
                <label key={scope} className="scope-chip">
                  <input
                    type="checkbox"
                    checked={tokenScopes.includes(scope)}
                    onChange={(e) =>
                      setTokenScopes((prev) => e.target.checked ? [...prev, scope] : prev.filter((item) => item !== scope))
                    }
                  />
                  <span>{scope}</span>
                </label>
              ))}
            </div>
          </div>
          <label className="form-field">
            有效期（天）
            <input type="number" min={1} max={3650} value={tokenDays} onChange={(e) => setTokenDays(Number(e.target.value) || 90)} />
          </label>
          <div className="modal-actions">
            <button className="btn" onClick={() => setTokenModal(false)}>取消</button>
            <button className="btn btn--primary" disabled={busy || !tokenName.trim() || !tokenScopes.length} onClick={() => void createToken()}>生成</button>
          </div>
        </Modal>
      )}

      {createdToken && (
        <Modal title="API Token 已生成" subtitle={`令牌「${createdToken.name}」仅显示一次，关闭后无法再次查看明文。`} onClose={() => setCreatedToken(null)}>
          <div className="token-secret-box">{createdToken.token}</div>
          <div className="modal-actions">
            <button
              className="btn btn--primary"
              onClick={async () => {
                try {
                  await navigator.clipboard.writeText(createdToken.token)
                  notify('已复制到剪贴板')
                } catch {
                  notify('请手动复制上方令牌')
                }
              }}
            >
              <Copy size={14} /> 复制令牌
            </button>
            <button className="btn" onClick={() => setCreatedToken(null)}>我已保存</button>
          </div>
        </Modal>
      )}

      {userModal && (
        <Modal title="新建团队账号" subtitle="成员创建后可在对应项目中分配 Owner / QA / Dev / Viewer 角色。" onClose={() => setUserModal(false)}>
          <label className="form-field">
            用户名
            <input value={newUsername} onChange={(e) => setNewUsername(e.target.value)} placeholder="例如：zhangsan" />
          </label>
          <label className="form-field">
            显示名称
            <input value={newDisplayName} onChange={(e) => setNewDisplayName(e.target.value)} placeholder="例如：张三" />
          </label>
          <label className="form-field">
            邮箱（可选）
            <input type="email" value={newEmail} onChange={(e) => setNewEmail(e.target.value)} placeholder="zhangsan@company.com" />
          </label>
          <label className="form-field">
            初始密码（至少 6 位）
            <input type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} />
          </label>
          <label className="form-field">
            平台角色
            <select value={newRole} onChange={(e) => setNewRole(e.target.value as 'admin' | 'member')}>
              <option value="member">普通成员</option>
              <option value="admin">系统管理员</option>
            </select>
          </label>
          <div className="modal-actions">
            <button className="btn" onClick={() => setUserModal(false)}>取消</button>
            <button className="btn btn--primary" disabled={busy || !newUsername.trim() || newPassword.length < 6} onClick={() => void createUser()}>创建账号</button>
          </div>
        </Modal>
      )}
    </Frame>
  )
}
