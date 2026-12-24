const PROJECT_STORAGE_KEY = 'interfaceTest.activeProjectId'

export function getActiveProjectId(): string {
  try {
    return localStorage.getItem(PROJECT_STORAGE_KEY) || 'default'
  } catch {
    return 'default'
  }
}

export function setActiveProjectId(projectId: string): void {
  try {
    if (projectId) localStorage.setItem(PROJECT_STORAGE_KEY, projectId)
    else localStorage.removeItem(PROJECT_STORAGE_KEY)
  } catch {
    // Ignore storage errors in restricted browsing contexts.
  }
}

export function withProjectQuery(url: string): string {
  const projectId = getActiveProjectId()
  if (!projectId) return url
  const separator = url.includes('?') ? '&' : '?'
  return `${url}${separator}projectId=${encodeURIComponent(projectId)}`
}

export class ApiError extends Error {
  constructor(public readonly detail: unknown, fallback: string, public readonly status?: number) {
    super(typeof detail === 'string' ? detail :
      (detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string' ? detail.message : fallback))
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers)
  const projectId = getActiveProjectId()
  if (projectId && !headers.has('X-Project-Id')) {
    headers.set('X-Project-Id', projectId)
  }
  const response = await fetch(`/api${path}`, {
    credentials: 'same-origin',
    ...init,
    headers,
  })
  const body = await response.json().catch(() => ({}))
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/auth/')) {
      window.dispatchEvent(new CustomEvent('api:unauthorized'))
    }
    throw new ApiError(body.detail ?? body.message, `请求失败 (${response.status})`, response.status)
  }
  return body as T
}

export function jsonBody(data: unknown): RequestInit {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  }
}

export type GenerateCasesResult = {
  count: number
  mode: string
  endpointCount?: number
  skippedDuplicates?: number
}

export type GenerateStreamEvent =
  | { type: 'progress'; percent: number; stage: string; message: string }
  | { type: 'heartbeat' }
  | { type: 'done'; percent: number; message: string; result: GenerateCasesResult }
  | { type: 'error'; status?: number; detail: string }

export async function streamGenerateCases(
  payload: unknown,
  onEvent: (event: GenerateStreamEvent) => void,
): Promise<GenerateCasesResult> {
  const headers = new Headers({ 'Content-Type': 'application/json' })
  const projectId = getActiveProjectId()
  if (projectId) headers.set('X-Project-Id', projectId)
  const response = await fetch('/api/cases/generate/stream', {
    method: 'POST',
    credentials: 'same-origin',
    headers,
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    if (response.status === 401) window.dispatchEvent(new CustomEvent('api:unauthorized'))
    throw new ApiError(body.detail ?? body.message, `请求失败 (${response.status})`, response.status)
  }
  const reader = response.body?.getReader()
  if (!reader) throw new Error('浏览器不支持流式读取响应')
  const decoder = new TextDecoder()
  let buffer = ''
  let finalResult: GenerateCasesResult | null = null
  while (true) {
    const { done, value } = await reader.read()
    buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done })
    const lines = buffer.split('\n')
    buffer = lines.pop() || ''
    for (const rawLine of lines) {
      const line = rawLine.trim()
      if (!line) continue
      const evt = JSON.parse(line) as GenerateStreamEvent
      onEvent(evt)
      if (evt.type === 'error') {
        throw new ApiError(evt.detail, evt.detail || '生成失败', evt.status)
      }
      if (evt.type === 'done') {
        finalResult = evt.result
      }
    }
    if (done) break
  }
  if (buffer.trim()) {
    const evt = JSON.parse(buffer.trim()) as GenerateStreamEvent
    onEvent(evt)
    if (evt.type === 'error') throw new ApiError(evt.detail, evt.detail || '生成失败', evt.status)
    if (evt.type === 'done') finalResult = evt.result
  }
  if (!finalResult) throw new Error('生成流意外中断，请重试')
  return finalResult
}

export type FlowGenerateStreamEvent<T = unknown> =
  | { type: 'progress'; percent: number; stage: string; message: string }
  | { type: 'heartbeat' }
  | { type: 'done'; percent: number; message: string; result: T }
  | { type: 'error'; status?: number; detail: string }

export async function streamAiGenerateFlow<T>(
  payload: unknown,
  onEvent: (event: FlowGenerateStreamEvent<T>) => void,
): Promise<T> {
  const headers = new Headers({ 'Content-Type': 'application/json' })
  const projectId = getActiveProjectId()
  if (projectId) headers.set('X-Project-Id', projectId)
  const response = await fetch('/api/flows/ai-generate/stream', {
    method: 'POST',
    credentials: 'same-origin',
    headers,
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    if (response.status === 401) window.dispatchEvent(new CustomEvent('api:unauthorized'))
    throw new ApiError(body.detail ?? body.message, `请求失败 (${response.status})`, response.status)
  }
  const reader = response.body?.getReader()
  if (!reader) throw new Error('浏览器不支持流式读取响应')
  const decoder = new TextDecoder()
  let buffer = ''
  let finalResult: T | null = null
  while (true) {
    const { done, value } = await reader.read()
    buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done })
    const lines = buffer.split('\n')
    buffer = lines.pop() || ''
    for (const rawLine of lines) {
      const line = rawLine.trim()
      if (!line) continue
      const evt = JSON.parse(line) as FlowGenerateStreamEvent<T>
      onEvent(evt)
      if (evt.type === 'error') throw new ApiError(evt.detail, evt.detail || '流程生成失败', evt.status)
      if (evt.type === 'done') finalResult = evt.result
    }
    if (done) break
  }
  if (buffer.trim()) {
    const evt = JSON.parse(buffer.trim()) as FlowGenerateStreamEvent<T>
    onEvent(evt)
    if (evt.type === 'error') throw new ApiError(evt.detail, evt.detail || '流程生成失败', evt.status)
    if (evt.type === 'done') finalResult = evt.result
  }
  if (!finalResult) throw new Error('生成流意外中断，请重试')
  return finalResult
}
