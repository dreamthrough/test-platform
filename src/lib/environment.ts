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
