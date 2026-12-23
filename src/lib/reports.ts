import type { RunRecord, RunResult, RunSummary } from '../types'

export const runStatusText: Record<string, string> = {
  queued: '排队中', running: '执行中', passed: '已通过', failed: '有失败', error: '执行异常', skipped: '已跳过',
}

export function toRunSummary({ results: _results, ...summary }: RunRecord): RunSummary {
  return summary
}

export function isRunPending(status: RunSummary['status']) {
  return status === 'queued' || status === 'running'
}

export function firstRunFailure({ results }: RunRecord) {
  const failed = (result: RunResult) => result.outcome === 'failed' || result.outcome === 'error'
  for (const result of results) {
    const step = result.steps?.find(failed)
    if (!step && !failed(result)) continue
    const issue = step ?? result
    const detail = issue.missingFields?.length ? `缺少必填字段：${issue.missingFields.join('、')}`
      : issue.message || issue.responseMessage || (issue.actualStatus != null ? `HTTP ${issue.actualStatus}` : undefined)
    return { name: step ? `${result.name} · ${step.name}` : result.name, detail: detail && (detail.length > 240 ? `${detail.slice(0, 240)}…` : detail) }
  }
}
