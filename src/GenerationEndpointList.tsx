import { memo, useLayoutEffect, useMemo, useRef } from 'react'
import { MethodPill } from './WorkbenchUI'
import type { Endpoint } from './types'
import './generation-endpoint-list.css'

const ROWS_PER_GROUP = 16

export const GenerationEndpointList = memo(function GenerationEndpointList({ endpoints, selectedIds, onToggle }: {
  endpoints: Endpoint[]
  selectedIds: ReadonlySet<string>
  onToggle: (id: string, checked: boolean) => void
}) {
  const list = useRef<HTMLDivElement>(null)
  const groups = useMemo(() => {
    const result: Endpoint[][] = []
    for (let start = 0; start < endpoints.length; start += ROWS_PER_GROUP) {
      result.push(endpoints.slice(start, start + ROWS_PER_GROUP))
    }
    return result
  }, [endpoints])

  useLayoutEffect(() => {
    if (list.current) list.current.scrollTop = 0
  }, [endpoints])

  return <div ref={list} className="endpoint-picker-list" role="group" aria-label="匹配的接口">
    {groups.map((items) => <div className="endpoint-picker-group" key={items[0].id}
      style={{ containIntrinsicBlockSize: `calc(${items.length} * var(--endpoint-row-height))` }}>
      {items.map((item) => {
        const name = item.summary || item.operationId || '未命名接口'
        return <label key={item.id}>
          <input type="checkbox" checked={selectedIds.has(item.id)} onChange={(event) => onToggle(item.id, event.currentTarget.checked)} />
          <MethodPill method={item.method} /><code title={item.path}>{item.path}</code><span title={name}>{name}</span>
        </label>
      })}
    </div>)}
    {endpoints.length === 0 && <div className="endpoint-picker-empty">没有匹配的接口</div>}
  </div>
})
