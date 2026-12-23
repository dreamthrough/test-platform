// This tab's recovery journal stores opaque IDs and a digest only, never prompts or files.
const pendingKey = 'interface-test.agent.pending.v1'
const taskKey = 'interface-test.agent.open-task.v1'
type Receipt = { digest: string; requestId: string }

function read(key: string) {
  try { return sessionStorage.getItem(key) } catch { return null }
}
function write(key: string, value?: string) {
  try {
    if (value) sessionStorage.setItem(key, value)
    else sessionStorage.removeItem(key)
  } catch { /* In-memory recovery still works in restricted browsers. */ }
}
export function openTaskId() {
  const id = read(taskKey)
  return id && /^[0-9a-f]{16}$/.test(id) ? id : undefined
}
export const rememberTask = (id?: string) => write(taskKey, id)
export function pendingReceipt(): Receipt | undefined {
  try {
    const item = JSON.parse(read(pendingKey) || 'null')
    if (/^[0-9a-f-]{36}$/.test(item?.requestId) && /^[0-9a-f]{64}$/.test(item?.digest)) return item
  } catch { /* Ignore malformed receipts. */ }
}
export function clearReceipt() { write(pendingKey) }
export async function startSubmission(data: unknown, previous?: Receipt): Promise<Receipt> {
  const bytes = new TextEncoder().encode(JSON.stringify(data))
  const hash = await crypto.subtle.digest('SHA-256', bytes)
  const digest = Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, '0')).join('')
  const item = previous?.digest === digest ? previous : { digest, requestId: crypto.randomUUID() }
  write(pendingKey, JSON.stringify(item))
  return item
}
