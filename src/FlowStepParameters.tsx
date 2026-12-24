import { useRef, useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import type { FlowStep } from './types'

const parameterLabels = { pathValues: '路径参数', query: '查询参数', headers: '请求头' } as const
type ParameterGroup = keyof typeof parameterLabels
const groups = Object.keys(parameterLabels) as ParameterGroup[]
type ParameterRow = { id: number; name: string; value: string; format: 'text' | 'json' }
export type RequestDraft = Record<ParameterGroup, ParameterRow[]> & { body: string }

function draftRows(params: Record<string, unknown> | undefined): ParameterRow[] {
  return Object.entries(params ?? {}).map(([name, value], id) => typeof value === 'string'
    ? { id, name, value, format: 'text' }
    : { id, name, value: JSON.stringify(value), format: 'json' })
}

export function draftRequest(step: Pick<FlowStep, 'pathValues' | 'query' | 'headers' | 'body'>): RequestDraft {
  return {
    pathValues: draftRows(step.pathValues),
    query: draftRows(step.query),
    headers: draftRows(step.headers),
    body: step.body == null ? '' : JSON.stringify(step.body, null, 2),
  }
}

export function readRequest(draft: RequestDraft, stepNumber?: number) {
  const prefix = stepNumber === undefined ? '用例' : `第 ${stepNumber} 步`
  const readRows = (group: ParameterGroup) => {
    const names = new Set<string>()
    return Object.fromEntries(draft[group].map((row, index) => {
      const label = `${prefix}的「${parameterLabels[group]}」第 ${index + 1} 行`
      if (!row.name.trim()) throw new Error(`${label}缺少名称`)
      if (names.has(row.name)) throw new Error(`${label}的名称「${row.name}」重复`)
      names.add(row.name)
      if (row.format === 'text') return [row.name, row.value]
      try {
        return [row.name, JSON.parse(row.value) as unknown]
      } catch {
        throw new Error(`${label}的值必须是有效 JSON`)
      }
    }))
  }

  const pathValues = readRows('pathValues')
  const query = readRows('query')
  const headers = readRows('headers')
  let body: unknown = null
  if (draft.body.trim()) {
    try { body = JSON.parse(draft.body) }
    catch { throw new Error(`${prefix}的请求体必须是有效 JSON`) }
  }
  return { pathValues, query, headers, body }
}

export function requestVariables(draft: RequestDraft, path: string) {
  const values = [path, draft.body, ...groups.flatMap((group) => draft[group].map((row) => row.value))]
  return Array.from(new Set(values.flatMap((value) => Array.from(value.matchAll(/\$\{([\p{L}\p{Nl}\p{No}_][\p{L}\p{N}_.-]*)\}/gu), (match) => match[1]))))
}

export function requestFieldSummary(draft: RequestDraft, path: string) {
  const fields = new Set(requestVariables(draft, path))
  for (const group of groups) {
    for (const { name } of draft[group]) if (name.trim()) fields.add(name.trim())
  }

  const visitBody = (value: unknown, parent = '') => {
    if (Array.isArray(value)) {
      for (const item of value) visitBody(item, `${parent}[]`)
    } else if (value && typeof value === 'object') {
      for (const [name, child] of Object.entries(value)) {
        const field = parent ? `${parent}.${name}` : name
        if (name) fields.add(field)
        visitBody(child, field)
      }
    }
  }
  if (draft.body.trim()) {
    try { visitBody(JSON.parse(draft.body)) }
    catch { /* JSON may be incomplete while the user is editing. */ }
  }
  return [...fields]
}

const tabLabels = { pathValues: '路径参数', query: 'Params', headers: 'Headers', body: 'Body' } as const

export function FlowStepParameters({ draft, onChange }: { draft: RequestDraft; onChange: (patch: Partial<RequestDraft>) => void }) {
  const [active, setActive] = useState<keyof RequestDraft>(() => draft.body ? 'body' : groups.find((group) => draft[group].length) || 'pathValues')
  const [formatError, setFormatError] = useState('')
  const gutter = useRef<HTMLDivElement>(null)
  const formatBody = () => {
    if (!draft.body.trim()) return
    try { onChange({ body: JSON.stringify(JSON.parse(draft.body), null, 2) }); setFormatError('') }
    catch { setFormatError('请求体不是有效的 JSON') }
  }

  return <div className="workbench-parameters">
    <div className="workbench-request-tabs" aria-label="请求参数分类">
      {([...groups, 'body'] as const).map((group) => <button key={group} type="button" aria-pressed={active === group}
        onClick={() => setActive(group)}>{tabLabels[group]}{group !== 'body' && draft[group].length > 0 && <small>{draft[group].length}</small>}</button>)}
    </div>
    {active !== 'body' && [active].map((group) => {
      const label = parameterLabels[group]
      const rows = draft[group]
      const update = (id: number, patch: Partial<ParameterRow>) =>
        onChange({ [group]: rows.map((row) => row.id === id ? { ...row, ...patch } : row) })
      const addRow = () => {
        const id = (rows.at(-1)?.id ?? -1) + 1
        onChange({ [group]: [...rows, { id, name: '', value: '', format: 'text' }] })
      }

      return <fieldset className="flow-parameter-group" key={group} aria-label={label}>
        {rows.map((row, index) => {
          const fieldLabel = `${label} ${index + 1}`
          return <div className="flow-parameter-row" key={row.id}>
            <label className="form-field"><input aria-label={`${fieldLabel}名称`} placeholder="名称" value={row.name} spellCheck={false}
              onChange={(event) => update(row.id, { name: event.target.value })} /></label>
            <label className="form-field"><input aria-label={`${fieldLabel}值`} placeholder={row.format === 'json' ? 'JSON 值' : '值'} value={row.value} spellCheck={false}
              onChange={(event) => update(row.id, { value: event.target.value })} /></label>
            <label className="form-field flow-parameter-format"><select aria-label={`${fieldLabel}值格式`} value={row.format}
              onChange={(event) => update(row.id, { format: event.target.value === 'json' ? 'json' : 'text' })}>
              <option value="text">文本</option><option value="json">JSON</option>
            </select></label>
            <button type="button" className="row-open danger-action" aria-label={`删除${fieldLabel}`} title={`删除${label}`}
              onClick={() => onChange({ [group]: rows.filter((item) => item.id !== row.id) })}><Trash2 size={14} /></button>
          </div>
        })}
        <button type="button" className="button-secondary flow-parameter-add" onClick={addRow}><Plus size={14} />添加{label}</button>
      </fieldset>
    })}
    {active === 'body' && (() => {
      const lines = draft.body.split('\n')
      const editorHeight = Math.min(Math.max(lines.length, 8), 28) * 21 + 18
      return <div className="workbench-body">
        <div className="workbench-body-tools"><span>JSON · {lines.length} 行</span><button type="button" className="button-quiet" onClick={formatBody} disabled={!draft.body.trim()}>格式化 JSON</button></div>
        {formatError && <p className="form-error" role="alert">{formatError}</p>}
        <div className="workbench-code" style={{ height: editorHeight }}>
          <div className="workbench-line-numbers" ref={gutter} aria-hidden="true">{lines.map((_, index) => <div key={index}>{index + 1}</div>)}</div>
          <textarea aria-label="请求体（JSON）" spellCheck={false} value={draft.body} placeholder="无请求体" wrap="off"
            onScroll={(event) => { if (gutter.current) gutter.current.scrollTop = event.currentTarget.scrollTop }}
            onChange={(event) => { setFormatError(''); onChange({ body: event.target.value }) }} />
        </div>
      </div>
    })()}
  </div>
}
