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
