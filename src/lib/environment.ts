import type { TestCase } from '../types'

type EnvironmentSession = {
  auth: Record<string, string>
  secretVariables: Record<string, string>
  timeoutSec: number
  tokenBaseUrl?: string
  revision?: string
}

function loadSessionValue<T>(key: string, fallback: T): T {
  try {
    const value = sessionStorage.getItem(key)
    return value ? JSON.parse(value) as T : fallback
  } catch {
    return fallback
  }
}

export function readEnvironmentSession(id: string): EnvironmentSession {
  const saved = loadSessionValue<EnvironmentSession | null>(`api-agent-environment:${id}`, null)
  if (saved) return saved

  // Credentials from the original single-environment form belong to its default environment.
  const legacySettings = id === 'test' ? loadSessionValue('api-agent-settings', { timeoutSec: 10 }) : { timeoutSec: 10 }
  return {
    auth: id === 'test' ? loadSessionValue('api-agent-auth', {}) : {},
    secretVariables: {},
    timeoutSec: legacySettings.timeoutSec || 10,
  }
}

export function saveEnvironmentSession(id: string, data: EnvironmentSession) {
  sessionStorage.setItem(`api-agent-environment:${id}`, JSON.stringify({ ...data, revision: crypto.randomUUID() }))
  if (id === 'test') {
    sessionStorage.removeItem('api-agent-auth')
    sessionStorage.removeItem('api-agent-settings')
  }
}

export function cacheEnvironmentToken(id: string, baseUrl: string, accessToken: string) {
  try {
    const settings = readEnvironmentSession(id)
    saveEnvironmentSession(id, { ...settings, tokenBaseUrl: baseUrl,
      secretVariables: { ...settings.secretVariables, access_token: accessToken } })
  } catch {
    // A disabled browser session store does not undo a run the server already started.
  }
}

export function canRunInEnvironment(item: TestCase, environmentId?: string) {
  return item.enabled && (item.environmentId == null || item.environmentId === environmentId)
}

export type InteractiveAuthorize = {
  bearerToken: string
  apiKeys: Record<string, string>
  label?: string
}

const EMPTY_AUTHORIZE: InteractiveAuthorize = { bearerToken: '', apiKeys: {} }

export function cleanBearerToken(raw: string): string {
  return raw.trim().replace(/^Bearer\s+/i, '').trim()
}

export function readInteractiveAuthorize(envId?: string): InteractiveAuthorize {
  const key = `api-agent-authorize:${envId || 'default'}`
  const saved = loadSessionValue<Partial<InteractiveAuthorize> | null>(key, null)
  if (!saved || typeof saved !== 'object') return { bearerToken: '', apiKeys: {} }
  const apiKeys: Record<string, string> = {}
  if (saved.apiKeys && typeof saved.apiKeys === 'object') {
    for (const [k, v] of Object.entries(saved.apiKeys)) {
      if (typeof v === 'string' && v.trim()) apiKeys[k] = v.trim()
    }
  }
  return {
    bearerToken: typeof saved.bearerToken === 'string' ? cleanBearerToken(saved.bearerToken) : '',
    apiKeys,
    label: typeof saved.label === 'string' ? saved.label : undefined,
  }
}

export function saveInteractiveAuthorize(envId: string | undefined, data: InteractiveAuthorize): InteractiveAuthorize {
  const normalized: InteractiveAuthorize = {
    bearerToken: cleanBearerToken(data.bearerToken || ''),
    apiKeys: Object.fromEntries(
      Object.entries(data.apiKeys || {})
        .map(([k, v]) => [k, (v || '').trim()] as const)
        .filter(([, v]) => Boolean(v)),
    ),
    label: data.label?.trim() || undefined,
  }
  try {
    sessionStorage.setItem(`api-agent-authorize:${envId || 'default'}`, JSON.stringify(normalized))
  } catch {
    // Ignore restricted sessionStorage environments.
  }
  return normalized
}

export function clearInteractiveAuthorize(envId?: string): InteractiveAuthorize {
  try {
    sessionStorage.removeItem(`api-agent-authorize:${envId || 'default'}`)
  } catch {
    // Ignore restricted sessionStorage environments.
  }
  return { ...EMPTY_AUTHORIZE, apiKeys: {} }
}

export function hasInteractiveAuthorize(auth?: InteractiveAuthorize | null): boolean {
  if (!auth) return false
  return Boolean(cleanBearerToken(auth.bearerToken || '') || Object.values(auth.apiKeys || {}).some((v) => v.trim()))
}
