import type { AgentTurn } from '../types'

const CONVERSATION_KEY = 'interface-test.agent.conversation.v1'

type StoredObject = Record<string, unknown>

function isObject(value: unknown): value is StoredObject {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function isTextList(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string')
}

function isSavedTurn(value: unknown): value is AgentTurn {
  if (!isObject(value) || typeof value.id !== 'string' || typeof value.prompt !== 'string' || typeof value.answer !== 'string') return false
  const { attachment, reportIds, run, caseCreation, execution } = value
  if (value.taskId !== undefined && (typeof value.taskId !== 'string' || !/^[0-9a-f]{16}$/.test(value.taskId))) return false
  if (attachment !== undefined && typeof attachment !== 'string') return false
  if (reportIds !== undefined && !isTextList(reportIds)) return false
  if (run !== undefined && (!isObject(run) || !isTextList(run.candidateKeys) || !isTextList(run.environmentIds))) return false
  if (caseCreation !== undefined) {
    if (!isObject(caseCreation) || typeof caseCreation.batchId !== 'string' ||
      typeof caseCreation.draftCount !== 'number' || typeof caseCreation.truncated !== 'boolean' ||
      typeof caseCreation.status !== 'string' ||
      (caseCreation.flow !== undefined && (!isObject(caseCreation.flow) || typeof caseCreation.flow.steps !== 'number' || typeof caseCreation.flow.description !== 'string')) ||
      (caseCreation.environmentName !== null && typeof caseCreation.environmentName !== 'string')) return false
    const runSummary = caseCreation.run
    if (runSummary !== null && (!isObject(runSummary) ||
      !['id', 'name', 'environmentName', 'startedAt'].every((key) => typeof runSummary[key] === 'string') ||
      !['caseTotal', 'passCount', 'failCount', 'skippedCount'].every((key) => typeof runSummary[key] === 'number'))) return false
  }
  if (execution === undefined) return true
  if (!isObject(execution)) return false
  if (execution.state === 'starting' || execution.state === 'interrupted') return true
  if (execution.state === 'blocked') {
    const { message, issues } = execution
    return typeof message === 'string' && (issues === undefined || Array.isArray(issues) && issues.every((issue) =>
      isObject(issue) && typeof issue.caseName === 'string' && isTextList(issue.fields) &&
      (issue.stepName === undefined || typeof issue.stepName === 'string') &&
      (issue.stepIndex === undefined || typeof issue.stepIndex === 'number') &&
      (issue.missingVariables === undefined || isTextList(issue.missingVariables))))
  }
  if (execution.state !== 'submitted') return false
  const { summary, failure, loadFailed } = execution
  return isObject(summary) && ['id', 'name', 'environmentName', 'startedAt'].every((key) => typeof summary[key] === 'string') &&
    ['caseTotal', 'passCount', 'failCount', 'skippedCount'].every((key) => typeof summary[key] === 'number') &&
    ['cases', 'suite', 'flow'].some((kind) => kind === summary.kind) &&
    ['queued', 'running', 'passed', 'failed', 'error'].some((status) => status === summary.status) &&
    (loadFailed === undefined || typeof loadFailed === 'boolean') && (failure === undefined ||
      isObject(failure) && typeof failure.name === 'string' && (failure.detail === undefined || typeof failure.detail === 'string'))
}

export function readAgentConversation(): AgentTurn[] {
  try {
    const saved = localStorage.getItem(CONVERSATION_KEY) ?? sessionStorage.getItem(CONVERSATION_KEY)
    const value: unknown = saved ? JSON.parse(saved) : []
    const turns = Array.isArray(value) ? value.filter(isSavedTurn).map((turn) => turn.execution?.state === 'starting'
      ? { ...turn, execution: { state: 'interrupted' as const } } : turn) : []
    if (turns.length) saveAgentConversation(turns)
    return turns
  } catch {
    return []
  }
}

export function saveAgentConversation(turns: AgentTurn[]) {
  try {
    if (turns.length) localStorage.setItem(CONVERSATION_KEY, JSON.stringify(turns))
    else localStorage.removeItem(CONVERSATION_KEY)
    sessionStorage.removeItem(CONVERSATION_KEY)
  } catch {
    // Keep the current conversation usable if persistent browser storage is unavailable.
  }
}
