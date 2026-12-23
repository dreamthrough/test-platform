export const providers = {
  openai: { label: 'OpenAI', baseUrl: 'https://api.openai.com/v1' },
  deepseek: { label: 'DeepSeek', baseUrl: 'https://api.deepseek.com/v1' },
  mimo: { label: 'MiMo（小米）', baseUrl: 'https://api.xiaomimimo.com/v1' },
  zhipu: { label: '智谱 GLM', baseUrl: 'https://open.bigmodel.cn/api/paas/v4' },
  kimi: { label: 'Kimi（月之暗面）', baseUrl: 'https://api.moonshot.cn/v1' },
  qwen: { label: '通义千问', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
  custom: { label: '其它 OpenAI 兼容端点（自填 Base URL / Model）', baseUrl: '' },
} as const

export const agentLabels = { codex: 'Codex CLI', claude: 'Claude Code' } as const
export type AgentId = keyof typeof agentLabels
export type ProviderId = keyof typeof providers
export type ApiConnection = { mode: 'api'; provider: ProviderId; baseUrl: string; model: string; apiKey: string }
export type AiConnection = ApiConnection | { mode: 'subscription'; agent: AgentId }

const storageKey = 'interface-test.ai.connection.v1'

export function readAiConnection(): AiConnection | null {
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey) || 'null') as AiConnection | null
    if (stored?.mode === 'subscription' && Object.hasOwn(agentLabels, stored.agent)) return stored
    if (stored?.mode === 'api' && Object.hasOwn(providers, stored.provider) &&
        [stored.baseUrl, stored.model, stored.apiKey].every((value) => typeof value === 'string' && value.trim())) return stored
  } catch { /* Discard unavailable or malformed browser configuration. */ }
  return null
}

export function saveAiConnection(connection: AiConnection | null) {
  if (connection) localStorage.setItem(storageKey, JSON.stringify(connection))
  else localStorage.removeItem(storageKey)
}

export function connectionLabel(connection: AiConnection) {
  if (connection.mode === 'subscription') return agentLabels[connection.agent]
  const provider = connection.provider === 'custom' ? '兼容 API' : providers[connection.provider].label
  return `${provider} · ${connection.model}`
}
