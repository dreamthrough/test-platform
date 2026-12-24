import { useId, useState, type ReactNode } from 'react'
import { ArrowLeft, Check, Copy, LoaderCircle, Save } from 'lucide-react'
import type { CasePriority, Endpoint, TestEnvironment } from './types'

export function WorkbenchHeader({ title, subtitle, status, caseId, backLabel, onBack, children }: {
  title: string; subtitle: string; status?: string; caseId?: string; backLabel: string; onBack: () => void; children?: ReactNode
}) {
  const [copied, setCopied] = useState(false)
  const copyId = async () => {
    if (!caseId) return
    try {
      await navigator.clipboard.writeText(caseId)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch { /* ignore clipboard errors */ }
  }
  return <header className="workbench-header">
    <div>
      <button className="button-secondary workbench-back" type="button" onClick={onBack}><ArrowLeft size={15} aria-hidden="true" />{backLabel}</button>
      <h1>{title}</h1>
      <div className="workbench-subtitle-row">
        <p>{subtitle}</p>
        {caseId && (
          <button type="button" className="workbench-case-id" onClick={() => void copyId()} title="点击复制用例 ID">
            <span>用例 ID</span>
            <code className="mono">{caseId}</code>
            {copied ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
          </button>
        )}
      </div>
      {status && <small>{status}</small>}
    </div>
    {children && <div className="workbench-actions">{children}</div>}
  </header>
}

export function WorkbenchSaveBar({ label, status, error, saving, disabled, onSave }: {
  label: string; status: string; error: string; saving: boolean; disabled?: boolean; onSave: () => void
}) {
  return <section className="workbench-save-bar" aria-label="保存操作">
    {error ? <div className="workbench-save-error" role="alert">{error}</div>
      : <span role="status">{saving ? '正在保存…' : status}</span>}
    <button className="button-primary" type="button" disabled={saving || disabled} onClick={onSave}>
      {saving ? <LoaderCircle size={15} className="spin" aria-hidden="true" /> : <Save size={15} aria-hidden="true" />}{label}
    </button>
  </section>
}

export function WorkbenchNode({ index, title, method, path, fields, selected, onSelect }: {
  index: number; title: string; method: string; path: string; fields: string[]; selected: boolean; onSelect?: () => void
}) {
  const contents = <>
    <span className="workbench-node-name"><i>{index + 1}</i><strong>{title || '未命名步骤'}</strong></span>
    <code className="workbench-route"><b>{method}</b><span>{path}</span></code>
    {fields.length > 0 && <span className="workbench-tags">{fields.map((field) => <code key={field}>{field}</code>)}</span>}
  </>
  return onSelect ? <button className="workbench-node" type="button" aria-pressed={selected} onClick={onSelect}>{contents}</button>
    : <div className="workbench-node is-selected">{contents}</div>
}

export function EditorEnvironment({ label, value, environments, active, onChange }: {
  label: string; value: string; environments: TestEnvironment[]; active?: TestEnvironment; onChange: (value: string) => void
}) {
  return <label className="form-field"><span>{label}</span><select value={value} onChange={(event) => onChange(event.target.value)}>
    <option value="">{active ? `不限（当前：${active.name}）` : '不限'}</option>
    {value && !environments.some((env) => env.id === value) && <option value={value}>环境不可用</option>}
    {environments.map((env) => <option key={env.id} value={env.id}>{env.name}</option>)}
  </select></label>
}

export function EditorPriority({ value, onChange }: { value: CasePriority; onChange: (value: CasePriority) => void }) {
  return <label className="form-field"><span>优先级</span><select value={value} onChange={(event) => onChange(event.target.value as CasePriority)}>
    <option value="important">重要</option><option value="high">高</option><option value="medium">中</option><option value="low">低</option>
  </select></label>
}

export function EditorRequestRoute({ method, path, onMethod, onPath }: { method: string; path: string; onMethod: (method: string) => void; onPath: (path: string) => void }) {
  return <div className="workbench-method-path">
    <label className="form-field"><select aria-label="请求方法" value={method} onChange={(event) => onMethod(event.target.value)}>
      {Array.from(new Set(['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS', method])).map((value) => <option key={value}>{value}</option>)}
    </select></label>
    <label className="form-field"><input aria-label="请求路径" value={path} placeholder="/api/..." spellCheck={false} onChange={(event) => onPath(event.target.value)} /></label>
  </div>
}

export function DetailEditor({ title, method, path, actions, description, request, variables, definition }: {
  title: string; method: string; path: string; actions?: ReactNode; description?: ReactNode; request: ReactNode; variables: ReactNode; definition: ReactNode
}) {
  const [active, setActive] = useState<'request' | 'variables' | 'definition'>('request')
  const bodyId = useId()
  return <section className="workbench-pane workbench-detail" aria-label="请求编辑器">
    <header className="workbench-detail-heading">
      <div><h2>{title || '未命名步骤'}</h2><code className="workbench-route"><b>{method}</b><span>{path}</span></code></div>{actions}
    </header>
    <div className="workbench-detail-scroll">
      <div className="workbench-detail-switch">
        {description}
        <div className="workbench-segments" role="group" aria-label="编辑区域">
          {([['request', '请求配置'], ['variables', '变量依赖'], ['definition', '接口定义']] as const).map(([id, label]) =>
            <button type="button" key={id} onClick={() => setActive(id)} aria-controls={bodyId} aria-pressed={active === id}>{label}</button>)}
        </div>
      </div>
      <div className="workbench-detail-content" id={bodyId}>
        <div hidden={active !== 'request'}>{request}</div>
        <div hidden={active !== 'variables'}>{variables}</div>
        <div hidden={active !== 'definition'}>{definition}</div>
      </div>
    </div>
  </section>
}

export function VariableReferences({ names }: { names: string[] }) {
  return <div className="workbench-references">
    <h3>请求引用</h3>
    {names.length ? <span className="workbench-tags">{names.map((name) => <code key={name}>{'${' + name + '}'}</code>)}</span>
      : <p className="workbench-hint">此请求没有引用变量</p>}
  </div>
}

export function EditorEndpointDefinition({ endpoint }: { endpoint?: Endpoint }) {
  if (!endpoint) return <p className="workbench-hint">原始接口定义不可用</p>
  return <div className="workbench-definition">
    <h3>{endpoint.summary || endpoint.operationId || '接口定义'}</h3>
    <code className="workbench-route"><b>{endpoint.method}</b><span>{endpoint.path}</span></code>
    {endpoint.tags.length > 0 && <span className="workbench-tags">{endpoint.tags.map((tag) => <code key={tag}>{tag}</code>)}</span>}
    {!!endpoint.params.length && <><h3>参数</h3><dl>{endpoint.params.map((param) => <div key={`${param.in}/${param.name}`}>
      <dt><code>{param.name}</code></dt><dd>{param.in} · {param.schema?.type || '未指定'}{param.required ? ' · 必填' : ''}{param.description ? ` · ${param.description}` : ''}</dd>
    </div>)}</dl></>}
    {endpoint.body && <><h3>请求体</h3><pre>{JSON.stringify(endpoint.body.schema, null, 2)}</pre></>}
    {Object.keys(endpoint.responses).length > 0 && <><h3>响应</h3><dl>{Object.entries(endpoint.responses).map(([status, response]) => <div key={status}>
      <dt><code>{status}</code></dt><dd>{response.description || '无说明'}</dd>
    </div>)}</dl></>}
  </div>
}
