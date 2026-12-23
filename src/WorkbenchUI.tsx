import { X } from 'lucide-react'
import { useId, type ReactNode } from 'react'
import type { PreflightIssue } from './types'

export function MethodPill({ method }: { method: string }) {
  return <span className={'method-pill method-' + method.toLowerCase()}>{method}</span>
}

export function Modal({ title, subtitle, children, onClose, variant }: {
  title: string; subtitle: string; children: ReactNode; onClose: () => void; variant?: string
}) {
  const titleId = useId()
  return <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
    <section className={'modal' + (variant ? ' modal-' + variant : '')} role="dialog" aria-modal="true" aria-labelledby={titleId}>
      <header className="modal-head">
        <div><h2 id={titleId}>{title}</h2><p>{subtitle}</p></div>
        <button className="icon-button" onClick={onClose} aria-label="关闭"><X size={16} /></button>
      </header>
      <div className="modal-body">{children}</div>
    </section>
  </div>
}

export function PreflightIssueList({ issues }: { issues: PreflightIssue[] }) {
  return <ul className="preflight-issues">
    {issues.map(({ caseName, stepName, stepIndex, fields, missingVariables }, index) => <li key={index}>
      <b>{caseName}</b>{stepName && <span> · 步骤 {stepIndex}：{stepName}</span>}
      {!!fields.length && <p className="result-field-details">{fields.map((field) => <code key={field}>{field}</code>)}</p>}
      {!!missingVariables?.length && <>
        <p className="result-field-details">缺少环境变量：{missingVariables.map((name) => <code key={name}>{name}</code>)}</p>
        <p className="preflight-hint">请在「环境管理」确认变量已声明并填写；敏感变量的值只保存在当前浏览器会话，换标签页或重启浏览器后需要重新填写。</p>
      </>}
    </li>)}
  </ul>
}
