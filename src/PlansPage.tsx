import { useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { Empty, Frame, Icon, Pills, Platform, Primary, SearchBox, Tag } from './reference/Layout'
import { Table } from './reference/Table'
import { Modal } from './WorkbenchUI'
import { api, jsonBody } from './lib/api'
import { canRunInEnvironment } from './lib/environment'
import { formatDate } from './lib/formatDate'
import { isRunPending } from './lib/reports'
import type { DataRecipe, PlanTriggerRecord, RunSummary, TestCase, TestEnvironment, TestFlow, TestPlan, TestSuite } from './types'

type PlanDraft = {
  id?: string
  name: string
  description: string
  environmentId: string
  targetType: 'suite' | 'flow' | 'cases'
  targetIds: string[]
  cronExpr: string
  timezone: string
  enabled: boolean
  concurrencyPolicy: 'skip' | 'queue'
  passRateThreshold: number
  notifyChannel: 'none' | 'feishu' | 'wecom' | 'dingtalk' | 'webhook'
  notifyOn: 'failure' | 'always'
  notifyWebhookUrl: string
  clearWebhook: boolean
  hasWebhook: boolean
  setupRecipeId: string
  teardownRecipeId: string
}

const CRON_PRESETS = [
  { label: '仅手动 / CI', value: '' },
  { label: '每天 09:00', value: '0 9 * * *' },
  { label: '工作日 09:00', value: '0 9 * * 1-5' },
  { label: '每小时整点', value: '0 * * * *' },
  { label: '每 30 分钟', value: '*/30 * * * *' },
]

const CHANNEL_LABELS: Record<TestPlan['notifyChannel'], string> = {
  none: '未开启',
  feishu: '飞书机器人',
  wecom: '企业微信机器人',
  dingtalk: '钉钉机器人',
  webhook: '通用 Webhook',
}

const TRIGGER_LABELS: Record<string, string> = {
  manual: '手动',
  cron: '定时',
  ci: 'CI',
}

function planCategory(plan: TestPlan): '定时' | '手动' | '已暂停' {
  if (!plan.enabled) return '已暂停'
  return plan.cronExpr ? '定时' : '手动'
}

function runResultLabel(plan: TestPlan) {
  const run = plan.lastRun
  if (!run) return '—'
  if (isRunPending(run.status)) return '执行中'
  return `${run.gatePassed ? '通过' : '未过门禁'} ${run.passRate}%`
}

function emptyDraft(environments: TestEnvironment[], suites: TestSuite[], cases: TestCase[]): PlanDraft {
  const active = environments.find((item) => item.isActive) || environments[0]
  const defaultTargetType: PlanDraft['targetType'] = suites.length ? 'suite' : 'cases'
  const defaultTargetIds = suites.length
    ? [suites[0].id]
    : cases.filter((item) => canRunInEnvironment(item, active?.id)).slice(0, 5).map((item) => item.id)
  return {
    name: '',
    description: '',
    environmentId: active?.id || '',
    targetType: defaultTargetType,
    targetIds: defaultTargetIds,
    cronExpr: '',
    timezone: 'Asia/Shanghai',
    enabled: true,
    concurrencyPolicy: 'skip',
    passRateThreshold: 100,
    notifyChannel: 'none',
    notifyOn: 'failure',
    notifyWebhookUrl: '',
    clearWebhook: false,
    hasWebhook: false,
    setupRecipeId: '',
    teardownRecipeId: '',
  }
}

function draftFromPlan(plan: TestPlan): PlanDraft {
  return {
    id: plan.id,
    name: plan.name,
    description: plan.description,
    environmentId: plan.environmentId,
    targetType: plan.targetType,
    targetIds: [...plan.targetIds],
    cronExpr: plan.cronExpr || '',
    timezone: plan.timezone || 'Asia/Shanghai',
    enabled: plan.enabled,
    concurrencyPolicy: plan.concurrencyPolicy,
    passRateThreshold: plan.passRateThreshold,
    notifyChannel: plan.notifyChannel,
    notifyOn: plan.notifyOn,
    notifyWebhookUrl: '',
    clearWebhook: false,
    hasWebhook: plan.hasWebhook,
    setupRecipeId: plan.setupRecipeId || '',
    teardownRecipeId: plan.teardownRecipeId || '',
  }
}

function buildCiSnippets(plan: TestPlan, projectId: string) {
  const baseUrl = window.location.origin
  const gitlab = `api_regression:
  stage: test
  image: curlimages/curl:8.11.0
  variables:
    API_TEST_BASE_URL: "${baseUrl}"
    API_TEST_PROJECT_ID: "${projectId}"
    API_TEST_PLAN_ID: "${plan.id}"
    # 在 GitLab CI/CD Variables 中配置受保护变量 API_TEST_TOKEN（来自「团队与项目 -> CI API 令牌」）
  script:
    - |
      set -euo pipefail
      RESP=$(curl -fsS -X POST "$API_TEST_BASE_URL/api/ci/plans/$API_TEST_PLAN_ID/trigger" \\
        -H "Authorization: Bearer $API_TEST_TOKEN" \\
        -H "X-Project-Id: $API_TEST_PROJECT_ID" \\
        -H "Content-Type: application/json" \\
        -d "{\\"idempotencyKey\\":\\"$CI_PIPELINE_ID-$CI_JOB_ID\\",\\"gitBranch\\":\\"$CI_COMMIT_REF_NAME\\",\\"commitSha\\":\\"$CI_COMMIT_SHA\\",\\"pipelineUrl\\":\\"$CI_PIPELINE_URL\\"}")
      RUN_ID=$(echo "$RESP" | sed -n 's/.*"runId":"\\([^"]*\\)".*/\\1/p')
      echo "Triggered Run: $RUN_ID"
      while true; do
        STATUS=$(curl -fsS "$API_TEST_BASE_URL/api/ci/runs/$RUN_ID" \\
          -H "Authorization: Bearer $API_TEST_TOKEN" \\
          -H "X-Project-Id: $API_TEST_PROJECT_ID")
        echo "$STATUS"
        if echo "$STATUS" | grep -q '"finished":true'; then
          echo "$STATUS" | grep -q '"gatePassed":true' && exit 0 || exit 1
        fi
        sleep 3
      done`

  const github = `name: API Regression Gate (${plan.name})
on: [push, pull_request]

jobs:
  api-test:
    runs-on: ubuntu-latest
    steps:
      - name: Trigger & Wait for Quality Gate (>= ${plan.passRateThreshold}%)
        env:
          API_TEST_BASE_URL: "${baseUrl}"
          API_TEST_PROJECT_ID: "${projectId}"
          API_TEST_PLAN_ID: "${plan.id}"
          API_TEST_TOKEN: \${{ secrets.API_TEST_TOKEN }}
        run: |
          set -euo pipefail
          RUN_ID=$(curl -fsS -X POST "$API_TEST_BASE_URL/api/ci/plans/$API_TEST_PLAN_ID/trigger" \\
            -H "Authorization: Bearer $API_TEST_TOKEN" \\
            -H "X-Project-Id: $API_TEST_PROJECT_ID" \\
            -H "Content-Type: application/json" \\
            -d "{\\"idempotencyKey\\":\\"\${GITHUB_RUN_ID}-\${GITHUB_RUN_ATTEMPT}\\",\\"gitBranch\\":\\"\${GITHUB_REF_NAME}\\",\\"commitSha\\":\\"\${GITHUB_SHA}\\"}" \\
            | jq -r '.runId')
          echo "Run ID: $RUN_ID"
          for i in $(seq 1 120); do
            JSON=$(curl -fsS "$API_TEST_BASE_URL/api/ci/runs/$RUN_ID" \\
              -H "Authorization: Bearer $API_TEST_TOKEN" \\
              -H "X-Project-Id: $API_TEST_PROJECT_ID")
            FINISHED=$(echo "$JSON" | jq -r '.finished')
            if [ "$FINISHED" = "true" ]; then
              echo "$JSON" | jq .
              GATE=$(echo "$JSON" | jq -r '.gatePassed')
              [ "$GATE" = "true" ] && exit 0 || exit 1
            fi
            sleep 3
          done
          echo "Timed out waiting for API test run"
          exit 1`

  const curl = `# 1. 触发执行计划（支持 idempotencyKey 防重复触发）
curl -fsS -X POST "${baseUrl}/api/ci/plans/${plan.id}/trigger" \\
  -H "Authorization: Bearer <YOUR_PAT_TOKEN>" \\
  -H "X-Project-Id: ${projectId}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "idempotencyKey": "build-2026-001",
    "gitBranch": "main",
    "commitSha": "abc1234"
  }'

# 2. 轮询门禁结果（gatePassed=true 表示达到 ${plan.passRateThreshold}% 通过率门禁）
curl -fsS "${baseUrl}/api/ci/runs/<RUN_ID>" \\
  -H "Authorization: Bearer <YOUR_PAT_TOKEN>" \\
  -H "X-Project-Id: ${projectId}"`

  const specSync = `# 在 CI 构建阶段自动推送最新 OpenAPI JSON/YAML 到本项目
curl -fsS -X POST "${baseUrl}/api/ci/specs/sync" \\
  -H "Authorization: Bearer <YOUR_WRITE_PAT_TOKEN>" \\
  -H "X-Project-Id: ${projectId}" \\
  -H "Content-Type: application/json" \\
  -d "$(jq -Rs --arg label "CI 自动同步" '{sourceLabel: $label, content: .}' openapi.yaml)"`

  return { gitlab, github, curl, specSync }
}

export function PlansPage({
  projectId,
  cases,
  suites,
  flows,
  environments,
  runs,
  onDataChanged,
  onOpenRun,
}: {
  projectId: string
  cases: TestCase[]
  suites: TestSuite[]
  flows: TestFlow[]
  environments: TestEnvironment[]
  runs: RunSummary[]
  onDataChanged: () => Promise<void>
  onOpenRun: (runId: string) => void
}) {
  const { notify } = useContext(Platform)
  const [plans, setPlans] = useState<TestPlan[]>([])
  const [recipes, setRecipes] = useState<DataRecipe[]>([])
  const [loading, setLoading] = useState(true)
  const [filter, setFilter] = useState('全部')
  const [query, setQuery] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [triggers, setTriggers] = useState<PlanTriggerRecord[]>([])
  const [loadingTriggers, setLoadingTriggers] = useState(false)
  const [editing, setEditing] = useState<PlanDraft | null>(null)
  const [saving, setSaving] = useState(false)
  const [busyPlanId, setBusyPlanId] = useState('')
  const [ciModalPlan, setCiModalPlan] = useState<TestPlan | null>(null)
  const [ciTab, setCiTab] = useState<'gitlab' | 'github' | 'curl' | 'specSync'>('gitlab')
  const [error, setError] = useState('')

  const loadPlans = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const data = await api<{ items: TestPlan[] }>('/plans')
      setPlans(data.items)
      setSelectedId((prev) => (prev && data.items.some((item) => item.id === prev) ? prev : data.items[0]?.id || ''))
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载执行计划失败')
    } finally {
      setLoading(false)
    }
  }, [])

  const loadTriggers = useCallback(async (planId: string) => {
    if (!planId) {
      setTriggers([])
      return
    }
    setLoadingTriggers(true)
    try {
      const data = await api<{ items: PlanTriggerRecord[] }>(`/plans/${planId}/triggers?limit=20`)
      setTriggers(data.items)
    } catch {
      setTriggers([])
    } finally {
      setLoadingTriggers(false)
    }
  }, [])

  useEffect(() => {
    void loadPlans()
    void api<{ items: DataRecipe[] }>('/recipes').then(({ items }) => setRecipes(items)).catch(() => setRecipes([]))
  }, [loadPlans, projectId])

  useEffect(() => {
    void loadTriggers(selectedId)
  }, [loadTriggers, selectedId])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return plans.filter((plan) => {
      if (filter !== '全部' && planCategory(plan) !== filter) return false
      if (!q) return true
      return [plan.name, plan.description, plan.environmentName, plan.cronExpr || ''].join(' ').toLowerCase().includes(q)
    })
  }, [plans, filter, query])

  const selected = filtered.find((item) => item.id === selectedId) || plans.find((item) => item.id === selectedId) || filtered[0]
  const pendingCount = runs.filter((run) => isRunPending(run.status)).length
  const cronCount = plans.filter((plan) => plan.enabled && plan.cronExpr).length

  const savePlan = async () => {
    if (!editing) return
    setSaving(true)
    try {
      const payload = {
        name: editing.name.trim(),
        description: editing.description.trim(),
        environmentId: editing.environmentId,
        targetType: editing.targetType,
        targetIds: editing.targetIds,
        cronExpr: editing.cronExpr.trim() || null,
        timezone: editing.timezone.trim() || 'Asia/Shanghai',
        enabled: editing.enabled,
        concurrencyPolicy: editing.concurrencyPolicy,
        passRateThreshold: editing.passRateThreshold,
        notifyChannel: editing.notifyChannel,
        notifyOn: editing.notifyOn,
        notifyWebhookUrl: editing.notifyWebhookUrl.trim() || undefined,
        clearWebhook: editing.clearWebhook,
        setupRecipeId: editing.setupRecipeId || null,
        teardownRecipeId: editing.teardownRecipeId || null,
      }
      const saved = editing.id
        ? await api<TestPlan>(`/plans/${editing.id}`, { ...jsonBody(payload), method: 'PUT' })
        : await api<TestPlan>('/plans', jsonBody(payload))
      setEditing(null)
      await loadPlans()
      setSelectedId(saved.id)
      notify(editing.id ? '执行计划已更新' : '执行计划已创建')
    } catch (e) {
      notify(e instanceof Error ? e.message : '保存执行计划失败')
    } finally {
      setSaving(false)
    }
  }

  const removePlan = async (planId: string) => {
    if (!window.confirm('确认删除此执行计划及其触发历史？')) return
    setSaving(true)
    try {
      await api(`/plans/${planId}`, { method: 'DELETE' })
      setEditing(null)
      await loadPlans()
      notify('执行计划已删除')
    } catch (e) {
      notify(e instanceof Error ? e.message : '删除失败')
    } finally {
      setSaving(false)
    }
  }

  const toggleEnabled = async (plan: TestPlan) => {
    setBusyPlanId(plan.id)
    try {
      await api<TestPlan>(`/plans/${plan.id}`, {
        ...jsonBody({
          name: plan.name,
          description: plan.description,
          environmentId: plan.environmentId,
          targetType: plan.targetType,
          targetIds: plan.targetIds,
          cronExpr: plan.cronExpr || null,
          timezone: plan.timezone,
          enabled: !plan.enabled,
          concurrencyPolicy: plan.concurrencyPolicy,
          passRateThreshold: plan.passRateThreshold,
          notifyChannel: plan.notifyChannel,
          notifyOn: plan.notifyOn,
          setupRecipeId: plan.setupRecipeId || null,
          teardownRecipeId: plan.teardownRecipeId || null,
        }),
        method: 'PUT',
      })
      await loadPlans()
      notify(!plan.enabled ? '计划已启用' : '计划已暂停')
    } catch (e) {
      notify(e instanceof Error ? e.message : '更新状态失败')
    } finally {
      setBusyPlanId('')
    }
  }

  const triggerPlan = async (plan: TestPlan) => {
    setBusyPlanId(plan.id)
    try {
      const result = await api<{ status: string; runId?: string | null; trigger?: PlanTriggerRecord }>(
        `/plans/${plan.id}/trigger`,
        jsonBody({}),
      )
      await Promise.all([loadPlans(), loadTriggers(plan.id), onDataChanged()])
      if (result.status === 'skipped') {
        notify(result.trigger?.message || '上一次执行仍在运行，已跳过')
      } else if (result.runId) {
        notify(`已触发执行计划「${plan.name}」`)
        onOpenRun(result.runId)
      }
    } catch (e) {
      notify(e instanceof Error ? e.message : '触发计划失败')
    } finally {
      setBusyPlanId('')
    }
  }

  const testNotify = async (plan: TestPlan) => {
    setBusyPlanId(plan.id)
    try {
      await api(`/plans/${plan.id}/test-notify`, jsonBody({}))
      notify('测试告警已发送到配置的 Webhook')
    } catch (e) {
      notify(e instanceof Error ? e.message : '测试通知发送失败')
    } finally {
      setBusyPlanId('')
    }
  }

  const copySnippet = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      notify('CI 集成脚本已复制')
    } catch {
      notify('请手动选中并复制脚本')
    }
  }

  const targetSummary = (plan: TestPlan) => {
    if (plan.targetType === 'suite') return `${plan.targetIds.length} 个测试套件`
    if (plan.targetType === 'flow') return `${plan.targetIds.length} 条业务流`
    return `${plan.targetIds.length} 条测试用例`
  }

  const editableCases = useMemo(() => {
    if (!editing) return []
    return cases.filter((item) => canRunInEnvironment(item, editing.environmentId))
  }, [cases, editing])

  const ciSnippets = ciModalPlan ? buildCiSnippets(ciModalPlan, projectId) : null

  return (
    <Frame
      count={`${plans.length} 个计划 · ${cronCount} 个定时 · ${pendingCount} 个执行中`}
      desc="配置团队共享的定时回归计划（Cron）、CI/CD 质量门禁与飞书/企微/钉钉 Webhook 告警。"
      actions={
        <Primary onClick={() => setEditing(emptyDraft(environments, suites, cases))} disabled={!environments.length}>
          新建执行计划
        </Primary>
      }
    >
      <div className="split split--wide">
        <div className="card">
          <div className="toolbar">
            <SearchBox value={query} set={setQuery} label="搜索执行计划" placeholder="搜索计划名称、环境或 Cron..." />
            <Pills
              labels={['全部', '定时', '手动', '已暂停']}
              values={plans.map(planCategory)}
              value={filter}
              set={setFilter}
            />
            <span className="grow" />
            <button className="btn btn--sm" onClick={() => void loadPlans()} disabled={loading}>
              <Icon name="refresh" />刷新
            </button>
          </div>
          {error && <div className="card__body small" style={{ color: 'var(--danger, #c62828)' }}>{error}</div>}
          <Table
            view="plans"
            empty={
              loading
                ? '正在加载执行计划…'
                : !filtered.length
                  ? '暂无执行计划，点击右上角「新建执行计划」创建定时回归或 CI 门禁计划'
                  : undefined
            }
          >
            {filtered.map((plan) => {
              const isBusy = busyPlanId === plan.id
              return (
                <tr
                  key={plan.id}
                  className={selected?.id === plan.id ? 'clickable is-active' : 'clickable'}
                  onClick={() => setSelectedId(plan.id)}
                >
                  <td>
                    <span className="strong">{plan.name}</span>
                    <span className="sub">
                      {targetSummary(plan)} · 门禁 ≥ {plan.passRateThreshold}%
                    </span>
                  </td>
                  <td>
                    {plan.cronExpr ? (
                      <>
                        <span className="mono small">{plan.cronExpr}</span>
                        <span className="sub">{plan.nextRunAt ? `下次 ${formatDate(plan.nextRunAt)}` : plan.timezone}</span>
                      </>
                    ) : (
                      <span className="muted">手动 / CI</span>
                    )}
                  </td>
                  <td>{plan.environmentName || plan.environmentId}</td>
                  <td>
                    <Tag value={!plan.enabled ? '已暂停' : plan.cronExpr ? '定时中' : '就绪'} />
                  </td>
                  <td>{runResultLabel(plan)}</td>
                  <td className="actions" onClick={(e) => e.stopPropagation()}>
                    <button className="btn--link small" disabled={isBusy} onClick={() => void triggerPlan(plan)}>
                      执行
                    </button>
                    <button className="btn--link small" onClick={() => { setCiModalPlan(plan); setCiTab('gitlab') }}>
                      CI
                    </button>
                    <button className="btn--link small" onClick={() => setEditing(draftFromPlan(plan))}>
                      编辑
                    </button>
                  </td>
                </tr>
              )
            })}
          </Table>
        </div>

        <div className="stack-4">
          <div className="card">
            {selected ? (
              <>
                <div className="card__head">
                  <div className="card__title">{selected.name}</div>
                  <Tag value={selected.enabled ? '已启用' : '已暂停'} />
                </div>
                <div className="card__body">
                  {selected.description && <p className="small muted" style={{ marginTop: 0 }}>{selected.description}</p>}
                  <dl className="kv">
                    <dt>计划 ID</dt>
                    <dd className="mono">{selected.id}</dd>
                    <dt>运行环境</dt>
                    <dd>{selected.environmentName || selected.environmentId}</dd>
                    <dt>执行范围</dt>
                    <dd>{targetSummary(selected)}</dd>
                    <dt>定时表达式</dt>
                    <dd className="mono">{selected.cronExpr ? `${selected.cronExpr} (${selected.timezone})` : '仅手动 / CI 触发'}</dd>
                    <dt>下次触发</dt>
                    <dd>{selected.nextRunAt ? formatDate(selected.nextRunAt) : '—'}</dd>
                    <dt>质量门禁</dt>
                    <dd>通过率 ≥ {selected.passRateThreshold}% · 并发策略：{selected.concurrencyPolicy === 'skip' ? '跳过重叠' : '排队'}</dd>
                    <dt>告警通知</dt>
                    <dd>
                      {CHANNEL_LABELS[selected.notifyChannel]}
                      {selected.notifyChannel !== 'none' &&
                        `（${selected.notifyOn === 'always' ? '每次均通知' : '仅失败/未过门禁'} · ${selected.hasWebhook ? 'Webhook 已加密保存' : '未配置 Webhook'}）`}
                    </dd>
                  </dl>
                  <div className="row" style={{ flexWrap: 'wrap', gap: 8, marginTop: 12 }}>
                    <button
                      className="btn btn--primary btn--sm"
                      disabled={busyPlanId === selected.id}
                      onClick={() => void triggerPlan(selected)}
                    >
                      <Icon name="play" />立即执行
                    </button>
                    <button
                      className="btn btn--sm"
                      onClick={() => { setCiModalPlan(selected); setCiTab('gitlab') }}
                    >
                      CI 集成代码
                    </button>
                    <button
                      className="btn btn--sm"
                      disabled={busyPlanId === selected.id}
                      onClick={() => void toggleEnabled(selected)}
                    >
                      {selected.enabled ? '暂停' : '启用'}
                    </button>
                    {selected.notifyChannel !== 'none' && selected.hasWebhook && (
                      <button
                        className="btn btn--sm"
                        disabled={busyPlanId === selected.id}
                        onClick={() => void testNotify(selected)}
                      >
                        测试通知
                      </button>
                    )}
                  </div>
                </div>
              </>
            ) : (
              <Empty>选择或新建一个执行计划查看配置与门禁历史</Empty>
            )}
          </div>

          <div className="card">
            <div className="card__head">
              <div className="card__title">触发与门禁历史</div>
              {selected && (
                <button className="btn--link small" onClick={() => void loadTriggers(selected.id)} disabled={loadingTriggers}>
                  刷新
                </button>
              )}
            </div>
            {triggers.length ? (
              <ul className="list">
                {triggers.map((item) => {
                  const run = item.run
                  const badge =
                    item.status === 'skipped'
                      ? '跳过'
                      : item.status === 'error'
                        ? '异常'
                        : !run || isRunPending(run.status)
                          ? '执行中'
                          : run.gatePassed
                            ? `通过 ${run.passRate}%`
                            : `未过门禁 ${run.passRate}%`
                  const metaBits = [
                    TRIGGER_LABELS[item.triggerType] || item.triggerType,
                    formatDate(item.createdAt),
                    item.metadata?.gitBranch ? `分支 ${item.metadata.gitBranch}` : '',
                    item.metadata?.commitSha ? item.metadata.commitSha.slice(0, 7) : '',
                    item.notifiedAt ? '已告警' : item.notifyError ? `告警失败` : '',
                  ].filter(Boolean)
                  return (
                    <li key={item.id}>
                      {item.runId ? (
                        <button className="t link-name" style={{ textAlign: 'left' }} onClick={() => onOpenRun(item.runId!)}>
                          {run ? `${run.passCount}/${run.caseTotal} 通过 · #${item.runId}` : `执行 #${item.runId}`}
                          <span>{metaBits.join(' · ')}</span>
                        </button>
                      ) : (
                        <span className="t">
                          {item.message || item.status}
                          <span>{metaBits.join(' · ')}</span>
                        </span>
                      )}
                      <Tag value={badge} />
                    </li>
                  )
                })}
              </ul>
            ) : (
              <Empty>{loadingTriggers ? '正在读取触发历史…' : '暂无触发记录'}</Empty>
            )}
          </div>
        </div>
      </div>

      {editing && (
        <Modal
          title={editing.id ? '编辑执行计划' : '新建执行计划'}
          subtitle="计划保存在服务端，支持团队共享、Cron 定时调度、CI/CD 门禁与 Webhook 告警。"
          onClose={() => setEditing(null)}
        >
          <div className="stack-4">
            <label className="form-field">
              计划名称
              <input
                value={editing.name}
                onChange={(e) => setEditing({ ...editing, name: e.target.value })}
                placeholder="例如：核心链路每日回归"
              />
            </label>
            <label className="form-field">
              说明（可选）
              <input
                value={editing.description}
                onChange={(e) => setEditing({ ...editing, description: e.target.value })}
                placeholder="例如：发版前 CI 门禁与每天早 9 点巡检"
              />
            </label>

            <div className="row" style={{ gap: 12 }}>
              <label className="form-field" style={{ flex: 1 }}>
                运行环境
                <select
                  value={editing.environmentId}
                  onChange={(e) => setEditing({ ...editing, environmentId: e.target.value })}
                >
                  {environments.map((env) => (
                    <option key={env.id} value={env.id}>
                      {env.name} {env.baseUrl ? `(${env.baseUrl})` : '（未设 Base URL）'}
                    </option>
                  ))}
                </select>
              </label>
              <label className="form-field" style={{ flex: 1 }}>
                执行对象类型
                <select
                  value={editing.targetType}
                  onChange={(e) =>
                    setEditing({
                      ...editing,
                      targetType: e.target.value as PlanDraft['targetType'],
                      targetIds: [],
                    })
                  }
                >
                  <option value="suite">测试套件</option>
                  <option value="flow">业务流</option>
                  <option value="cases">指定用例</option>
                </select>
              </label>
            </div>

            <div className="form-field">
              <span>选择执行对象（已选 {editing.targetIds.length} 项）</span>
              <ul className="list" style={{ maxHeight: 160, overflowY: 'auto', border: '1px solid var(--border, #e5e7eb)', borderRadius: 8 }}>
                {editing.targetType === 'suite' &&
                  suites.map((suite) => (
                    <li key={suite.id}>
                      <label>
                        <input
                          type="checkbox"
                          checked={editing.targetIds.includes(suite.id)}
                          onChange={(e) =>
                            setEditing({
                              ...editing,
                              targetIds: e.target.checked
                                ? [...editing.targetIds, suite.id]
                                : editing.targetIds.filter((id) => id !== suite.id),
                            })
                          }
                        />{' '}
                        {suite.name}（{suite.caseIds.length} 条用例）
                      </label>
                    </li>
                  ))}
                {editing.targetType === 'flow' &&
                  flows.map((flow) => (
                    <li key={flow.id}>
                      <label>
                        <input
                          type="checkbox"
                          checked={editing.targetIds.includes(flow.id)}
                          onChange={(e) =>
                            setEditing({
                              ...editing,
                              targetIds: e.target.checked
                                ? [...editing.targetIds, flow.id]
                                : editing.targetIds.filter((id) => id !== flow.id),
                            })
                          }
                        />{' '}
                        {flow.name}（{flow.stepCount} 步）
                      </label>
                    </li>
                  ))}
                {editing.targetType === 'cases' &&
                  editableCases.map((item) => (
                    <li key={item.id}>
                      <label>
                        <input
                          type="checkbox"
                          checked={editing.targetIds.includes(item.id)}
                          onChange={(e) =>
                            setEditing({
                              ...editing,
                              targetIds: e.target.checked
                                ? [...editing.targetIds, item.id]
                                : editing.targetIds.filter((id) => id !== item.id),
                            })
                          }
                        />{' '}
                        {item.name}
                      </label>
                    </li>
                  ))}
              </ul>
            </div>

            <div className="row" style={{ gap: 12 }}>
              <label className="form-field" style={{ flex: 1 }}>
                Cron 表达式（5 段：分 时 日 月 周，留空表示仅手动/CI）
                <input
                  className="mono"
                  value={editing.cronExpr}
                  onChange={(e) => setEditing({ ...editing, cronExpr: e.target.value })}
                  placeholder="例如 0 9 * * 1-5"
                />
              </label>
              <label className="form-field" style={{ width: 180 }}>
                时区
                <select value={editing.timezone} onChange={(e) => setEditing({ ...editing, timezone: e.target.value })}>
                  <option value="Asia/Shanghai">Asia/Shanghai (UTC+8)</option>
                  <option value="UTC">UTC</option>
                  <option value="America/Los_Angeles">America/Los_Angeles</option>
                  <option value="Europe/London">Europe/London</option>
                </select>
              </label>
            </div>

            <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
              {CRON_PRESETS.map((preset) => (
                <button
                  key={preset.label}
                  type="button"
                  className="btn btn--sm"
                  onClick={() => setEditing({ ...editing, cronExpr: preset.value })}
                >
                  {preset.label}
                </button>
              ))}
            </div>

            <div className="row" style={{ gap: 12 }}>
              <label className="form-field" style={{ flex: 1 }}>
                质量门禁通过率阈值（%）
                <input
                  type="number"
                  min={0}
                  max={100}
                  value={editing.passRateThreshold}
                  onChange={(e) =>
                    setEditing({
                      ...editing,
                      passRateThreshold: Math.max(0, Math.min(100, Number(e.target.value) || 0)),
                    })
                  }
                />
              </label>
              <label className="form-field" style={{ flex: 1 }}>
                并发保护策略
                <select
                  value={editing.concurrencyPolicy}
                  onChange={(e) =>
                    setEditing({ ...editing, concurrencyPolicy: e.target.value as 'skip' | 'queue' })
                  }
                >
                  <option value="skip">上次未完成时跳过本次触发</option>
                  <option value="queue">允许排队依次执行</option>
                </select>
              </label>
            </div>

            <div className="row" style={{ gap: 12 }}>
              <label className="form-field" style={{ flex: 1 }}>
                前置造数配方 (Setup，可选)
                <select
                  value={editing.setupRecipeId}
                  onChange={(e) => setEditing({ ...editing, setupRecipeId: e.target.value })}
                >
                  <option value="">不启用前置造数</option>
                  {recipes.filter((r) => r.kind === 'setup').map((r) => (
                    <option key={r.id} value={r.id}>{r.name}</option>
                  ))}
                </select>
              </label>
              <label className="form-field" style={{ flex: 1 }}>
                后置清理钩子 (Teardown，可选)
                <select
                  value={editing.teardownRecipeId}
                  onChange={(e) => setEditing({ ...editing, teardownRecipeId: e.target.value })}
                >
                  <option value="">不启用后置清理</option>
                  {recipes.filter((r) => r.kind === 'teardown').map((r) => (
                    <option key={r.id} value={r.id}>{r.name}</option>
                  ))}
                </select>
              </label>
            </div>

            <div className="row" style={{ gap: 12 }}>
              <label className="form-field" style={{ flex: 1 }}>
                告警通知渠道
                <select
                  value={editing.notifyChannel}
                  onChange={(e) =>
                    setEditing({ ...editing, notifyChannel: e.target.value as PlanDraft['notifyChannel'] })
                  }
                >
                  <option value="none">不发送通知</option>
                  <option value="feishu">飞书机器人 Webhook</option>
                  <option value="wecom">企业微信机器人 Webhook</option>
                  <option value="dingtalk">钉钉机器人 Webhook</option>
                  <option value="webhook">通用 HTTP JSON Webhook</option>
                </select>
              </label>
              <label className="form-field" style={{ flex: 1 }}>
                通知时机
                <select
                  value={editing.notifyOn}
                  disabled={editing.notifyChannel === 'none'}
                  onChange={(e) => setEditing({ ...editing, notifyOn: e.target.value as 'failure' | 'always' })}
                >
                  <option value="failure">仅失败或未过门禁时告警</option>
                  <option value="always">每次执行完成均通知</option>
                </select>
              </label>
            </div>

            {editing.notifyChannel !== 'none' && (
              <div className="stack-2">
                <label className="form-field">
                  Webhook URL（服务端加密托管，保存后不再回显明文）
                  <input
                    type="password"
                    value={editing.notifyWebhookUrl}
                    onChange={(e) => setEditing({ ...editing, notifyWebhookUrl: e.target.value, clearWebhook: false })}
                    placeholder={editing.hasWebhook ? '已加密保存，留空保持不变' : 'https://open.feishu.cn/open-apis/bot/v2/hook/...'}
                  />
                </label>
                {editing.hasWebhook && (
                  <label className="small muted">
                    <input
                      type="checkbox"
                      checked={editing.clearWebhook}
                      onChange={(e) => setEditing({ ...editing, clearWebhook: e.target.checked })}
                    />{' '}
                    清除已保存的 Webhook 地址
                  </label>
                )}
              </div>
            )}

            <label className="small">
              <input
                type="checkbox"
                checked={editing.enabled}
                onChange={(e) => setEditing({ ...editing, enabled: e.target.checked })}
              />{' '}
              启用此执行计划（取消勾选后 Cron 调度器将暂停触发）
            </label>
          </div>

          <div className="modal-actions">
            {editing.id && (
              <button className="btn btn--danger" disabled={saving} onClick={() => void removePlan(editing.id!)}>
                删除
              </button>
            )}
            <button className="btn" onClick={() => setEditing(null)}>
              取消
            </button>
            <button
              className="btn btn--primary"
              disabled={saving || !editing.name.trim() || !editing.environmentId || !editing.targetIds.length}
              onClick={() => void savePlan()}
            >
              {saving ? '保存中…' : '保存计划'}
            </button>
          </div>
        </Modal>
      )}

      {ciModalPlan && ciSnippets && (
        <Modal
          title={`CI/CD 集成 · ${ciModalPlan.name}`}
          subtitle="先在「团队与项目」生成带 run / read 权限的 CI API 令牌，再将下方脚本复制到流水线。"
          onClose={() => setCiModalPlan(null)}
        >
          <div className="stack-4">
            <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
              {(
                [
                  ['gitlab', 'GitLab CI'],
                  ['github', 'GitHub Actions'],
                  ['curl', 'Shell / curl'],
                  ['specSync', 'OpenAPI 同步'],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  className={ciTab === key ? 'btn btn--primary btn--sm' : 'btn btn--sm'}
                  onClick={() => setCiTab(key)}
                >
                  {label}
                </button>
              ))}
              <span className="grow" />
              <a className="btn--link small" href="#/team" onClick={() => setCiModalPlan(null)}>
                去管理 CI 令牌 →
              </a>
            </div>
            <pre
              className="mono small"
              style={{
                maxHeight: 360,
                overflow: 'auto',
                padding: 12,
                borderRadius: 8,
                background: 'var(--bg-muted, #f6f7f9)',
                border: '1px solid var(--border, #e5e7eb)',
                whiteSpace: 'pre',
              }}
            >
              {ciSnippets[ciTab]}
            </pre>
          </div>
          <div className="modal-actions">
            <button className="btn" onClick={() => setCiModalPlan(null)}>
              关闭
            </button>
            <button className="btn btn--primary" onClick={() => void copySnippet(ciSnippets[ciTab])}>
              复制脚本
            </button>
          </div>
        </Modal>
      )}
    </Frame>
  )
}
