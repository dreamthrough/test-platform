import { useState, type FormEvent } from 'react'
import { ShieldCheck } from 'lucide-react'
import { api, jsonBody } from './lib/api'
import type { PlatformUser, ProjectSummary } from './types'
import './auth-gate.css'

type AuthPayload = {
  user: PlatformUser
  projects: ProjectSummary[]
}

export function AuthGate({
  needsSetup,
  onAuthenticated,
}: {
  needsSetup: boolean
  onAuthenticated: (payload: AuthPayload) => void
}) {
  const [username, setUsername] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    try {
      const endpoint = needsSetup ? '/auth/setup' : '/auth/login'
      const body = needsSetup
        ? { username: username.trim(), password, displayName: displayName.trim() || undefined, email: email.trim() || undefined }
        : { username: username.trim(), password }
      const result = await api<AuthPayload>(endpoint, jsonBody(body))
      onAuthenticated(result)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '认证失败，请重试')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="auth-gate">
      <section className="auth-card" aria-label={needsSetup ? '初始化管理员账号' : '登录测试平台'}>
        <div className="auth-card__brand">
          <ShieldCheck size={20} aria-hidden="true" />
          <span>接口测试自动化 Agent 平台</span>
        </div>
        <h1 className="auth-card__title">{needsSetup ? '初始化管理员账号' : '团队成员登录'}</h1>
        <p className="auth-card__desc">
          {needsSetup
            ? '首次部署需要创建系统管理员账号。完成后可在「项目与团队」添加研发与测试成员。'
            : '使用团队分配的用户名或邮箱登录，按项目空间协作管理接口测试资产。'}
        </p>
        <form className="auth-card__form" onSubmit={submit}>
          <label>
            <span>{needsSetup ? '管理员用户名' : '用户名或邮箱'}</span>
            <input
              autoFocus
              required
              autoComplete="username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder={needsSetup ? '例如 admin' : '输入用户名或邮箱'}
            />
          </label>
          {needsSetup && (
            <>
              <label>
                <span>显示名称（可选）</span>
                <input
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="例如 测试负责人"
                />
              </label>
              <label>
                <span>邮箱（可选）</span>
                <input
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="name@company.com"
                />
              </label>
            </>
          )}
          <label>
            <span>密码</span>
            <input
              type="password"
              required
              minLength={needsSetup ? 6 : 1}
              autoComplete={needsSetup ? 'new-password' : 'current-password'}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={needsSetup ? '至少 6 位字符' : '输入登录密码'}
            />
          </label>
          {error && <p className="auth-card__error" role="alert">{error}</p>}
          <button type="submit" className="btn btn--primary" disabled={busy}>
            {busy ? '正在提交…' : needsSetup ? '完成初始化并进入平台' : '登录'}
          </button>
        </form>
      </section>
    </div>
  )
}
