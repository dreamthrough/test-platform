export type PageKey = 'projects' | 'overview' | 'coverage' | 'interfaces' | 'dependencies' | 'spec' | 'cases' | 'flows' | 'datasets' | 'environment' | 'suites' | 'plans' | 'reports' | 'agent' | 'ai' | 'team' | 'report-detail'

export type PlatformUser = {
  id: string
  username: string
  email?: string | null
  displayName: string
  role: 'admin' | 'member'
  isActive: boolean
  createdAt?: string
  updatedAt?: string
}

export type ProjectRole = 'owner' | 'qa' | 'dev' | 'viewer'

export type ProjectSummary = {
  id: string
  slug: string
  name: string
  description: string
  businessLine?: string
  color?: string
  archivedAt?: string | null
  role: ProjectRole
  createdAt?: string
  updatedAt?: string
}

export type ProjectPortfolioItem = ProjectSummary & {
  stats: {
    endpointCount: number
    caseCount: number
    planCount: number
    envCount: number
    memberCount: number
    runCount7d: number
    passRate7d: number | null
    failCount7d: number
  }
  lastRun?: {
    id: string
    name: string
    status: string
    environmentName: string
    passRate: number | null
    startedAt: string
  } | null
}

export type ProjectMember = {
  userId: string
  username: string
  displayName: string
  email?: string | null
  platformRole: 'admin' | 'member'
  isActive: boolean
  role: ProjectRole
  createdAt: string
}

export type ApiTokenItem = {
  id: string
  projectId: string
  name: string
  tokenPrefix: string
  scopes: string[]
  expiresAt?: string | null
  lastUsedAt?: string | null
  revokedAt?: string | null
  createdAt: string
}

export type AuthStatusResponse = {
  authRequired: boolean
  needsSetup: boolean
  authenticated: boolean
  user: PlatformUser | null
  projects: ProjectSummary[]
}

export type Endpoint = {
  id: string
  method: string
  path: string
  summary: string
  operationId?: string
  tags: string[]
  specId: number
  specIds?: number[]
  updatedAt?: string | null
  security: string[]
  authSchemes?: EndpointAuthScheme[]
  params: EndpointParameter[]
  body: RequestBody | null
  responses: Record<string, EndpointResponse>
}

export type EndpointAuthScheme = {
  name: string
  type?: string
  scheme?: string
  in?: string
  paramName?: string
  bearerFormat?: string
  description?: string
}

export type Schema = {
  type?: string
  title?: string
  description?: string
  format?: string
  example?: unknown
  examples?: unknown[]
  default?: unknown
  enum?: unknown[]
  const?: unknown
  required?: string[]
  properties?: Record<string, Schema>
  items?: Schema
  minimum?: number
  maximum?: number
  exclusiveMinimum?: boolean | number
  exclusiveMaximum?: boolean | number
  multipleOf?: number
  minLength?: number
  maxLength?: number
  pattern?: string
  minItems?: number
  maxItems?: number
  uniqueItems?: boolean
  nullable?: boolean
  readOnly?: boolean
  writeOnly?: boolean
  anyOf?: Schema[]
  oneOf?: Schema[]
  allOf?: Schema[]
  [key: string]: unknown
}

export type EndpointParameter = {
  name: string
  in: 'path' | 'query' | 'header' | 'cookie' | string
  required?: boolean
  description?: string
  schema: Schema
  example?: unknown
  examples?: Record<string, { value?: unknown; summary?: string }>
}

export type RequestBody = {
  required?: boolean
  description?: string
  mediaType?: string
  schema: Schema
}

export type EndpointResponse = {
  description?: string
  content?: Record<string, {
    schema?: Schema
    example?: unknown
    examples?: Record<string, { value?: unknown; summary?: string }>
  }>
  headers?: Record<string, { description?: string; schema?: Schema }>
  [key: string]: unknown
}

export type CasePriority = 'important' | 'high' | 'medium' | 'low'

export type CaseAssertionType = 'jsonpath' | 'header' | 'latency_ms' | 'schema'

export type CaseAssertion = {
  type: CaseAssertionType
  target: string
  operator: string
  expected: unknown
  description?: string
}

export type AssertionResult = CaseAssertion & {
  actual?: unknown
  passed: boolean
  message: string
}

export type TestCase = {
  verified?: boolean
  id: string
  name: string
  category: string
  priority: CasePriority
  method: string
  path: string
  expectedStatus: number
  enabled: boolean
  endpointId: string
  environmentId: string | null
  updatedAt: string | null
  query?: Record<string, unknown>
  pathValues?: Record<string, unknown>
  headers?: Record<string, unknown>
  body?: unknown
  authOverride?: string | null
  steps?: Array<Record<string, unknown>> | null
  assertions?: CaseAssertion[]
}

export type CaseDraft = {
  id: string
  batchId: string
  name: string
  category: string
  priority: CasePriority
  method: string
  path: string
  expectedStatus: number
  enabled: boolean
  endpointId: string
  environmentId: string | null
  status: 'draft' | 'running' | 'failed' | 'promoted' | string
  runId: string | null
  promotedCaseId: string | null
  failureReason: string | null
  createdAt: string
  updatedAt: string
  query?: Record<string, unknown>
  pathValues?: Record<string, unknown>
  headers?: Record<string, unknown>
  body?: unknown
  authOverride?: string | null
  steps?: FlowStep[] | null
}

export type EnvironmentVariable = {
  name: string
  value?: string
  secret: boolean
  hasSecret?: boolean
}

export type TestEnvironment = {
  id: string
  name: string
  baseUrl: string
  authType: string
  isActive: boolean
  variables: EnvironmentVariable[]
  configuredAuthKeys?: string[]
  timeoutSec?: number | null
  updatedAt: string | null
}

export type AiProvider = {
  id: string
  projectId: string | null
  scope: 'project' | 'global'
  name: string
  baseUrl: string
  model: string
  hasApiKey: boolean
  isDefault: boolean
  createdAt?: string
  updatedAt?: string
}

export type SuiteKind = 'smoke' | 'regression' | 'module' | 'custom'

export type TestSuite = {
  id: string
  name: string
  kind: SuiteKind
  description: string
  caseIds: string[]
  updatedAt: string
}

export type ResponseCapture = { name: string; pointer: string; secret: boolean }

export type FlowStep = {
  endpointId?: string
  name: string
  description?: string
  method: string
  path: string
  expectedStatus: number
  pathValues?: Record<string, unknown>
  query?: Record<string, unknown>
  headers?: Record<string, unknown>
  body?: unknown
  authOverride?: string | null
  captures?: ResponseCapture[]
  shopAction?: { kind: string; slot: number; quantity: number }
  expectedBusinessCodes?: Array<number | string>
}

export type TestFlow = {
  id: string
  caseId: string
  name: string
  description?: string
  environmentId: string | null
  updatedAt: string
  enabled: boolean
  priority: CasePriority
  stepCount: number
  endpointIds: string[]
  endpointNames: string[]
  steps: FlowStep[]
}

export type RunSource = { suiteId: string } | { flowId: string }

export type AgentRunSelection = { environmentId: string; caseIds: string[]; suiteId?: string }
export type AgentCaseCreation = {
  batchId: string
  draftCount: number
  truncated: boolean
  status: 'draft' | 'running' | string
  environmentName: string | null
  run: RunSummary | null
  flow?: { steps: number; description: string }
}
export type PreflightIssue = { caseName: string; stepName?: string; stepIndex?: number; fields: string[]; missingVariables?: string[] }
export type AgentExecution =
  | { state: 'starting' }
  | { state: 'interrupted' }
  | { state: 'blocked'; message: string; issues?: PreflightIssue[] }
  | { state: 'submitted'; summary: RunSummary; failure?: { name: string; detail?: string }; loadFailed?: boolean }
export type AgentTurn = {
  taskId?: string
  id: string
  prompt: string
  attachment?: string
  answer: string
  reportIds?: string[]
  run?: { candidateKeys: string[]; environmentIds: string[] }
  caseCreation?: AgentCaseCreation
  execution?: AgentExecution
}

export type RunSummary = {
  id: string
  status: 'queued' | 'running' | 'passed' | 'failed' | 'error'
  caseTotal: number
  passCount: number
  failCount: number
  environmentName: string
  startedAt: string
  finishedAt?: string
  name: string
  kind: 'cases' | 'suite' | 'flow'
  skippedCount: number
  allureUrl?: string | null
  allureStatus?: 'pending' | 'running' | 'ready' | 'error' | 'unavailable' | string
  allureError?: string | null
}

export type RunRecord = RunSummary & { results: RunResult[] }

export type RecoveryAttempt = { attempt: number; status?: number; businessCode?: number | string; error?: string; skuId?: number }

export type RunResult = {
  id?: string
  name: string
  outcome: string
  method: string
  path: string
  expectedStatus?: number
  actualStatus?: number
  expectedBusinessCodes?: Array<string | number>
  actualBusinessCode?: string | number
  durationMs?: number
  message?: string
  responseMessage?: string
  missingFields?: string[]
  preflightBlocked?: boolean
  fieldErrors?: { field: string; message: string }[]
  responsePreview?: unknown
  steps?: RunResult[]
  evidence?: string[]
  assertionResults?: AssertionResult[]
  recovery?: { policy: string; strategy?: string; outcome: 'passed' | 'failed'; attempts: RecoveryAttempt[]; selectionAttempts?: RecoveryAttempt[] }
}

export type PlanLastRun = {
  id: string
  name: string
  status: RunSummary['status']
  finished: boolean
  caseTotal: number
  passCount: number
  failCount: number
  skippedCount: number
  passRate: number
  gateThreshold: number
  gatePassed: boolean
  startedAt: string
  finishedAt?: string | null
}

export type TestPlan = {
  id: string
  projectId: string
  name: string
  description: string
  environmentId: string
  environmentName: string
  targetType: 'suite' | 'flow' | 'cases'
  targetIds: string[]
  cronExpr?: string | null
  timezone: string
  enabled: boolean
  concurrencyPolicy: 'skip' | 'queue'
  passRateThreshold: number
  notifyChannel: 'none' | 'feishu' | 'wecom' | 'dingtalk' | 'webhook'
  notifyOn: 'failure' | 'always'
  hasWebhook: boolean
  setupRecipeId?: string | null
  teardownRecipeId?: string | null
  lastTriggeredAt?: string | null
  nextRunAt?: string | null
  lastRun?: PlanLastRun | null
  createdBy?: string | null
  createdAt: string
  updatedAt: string
}

export type PlanTriggerRecord = {
  id: string
  planId: string
  triggerType: 'manual' | 'cron' | 'ci' | string
  triggerKey?: string | null
  runId?: string | null
  status: 'triggered' | 'skipped' | 'error' | string
  message?: string | null
  triggeredBy?: string | null
  metadata: Record<string, string>
  notifiedAt?: string | null
  notifyError?: string | null
  createdAt: string
  run?: (PlanLastRun & { environmentName?: string }) | null
}

export type SpecDiffSummary = {
  id: string
  specId: number
  previousSpecId?: number | null
  title: string
  sourceLabel: string
  addedCount: number
  removedCount: number
  changedCount: number
  breakingCount: number
  impactedCaseCount: number
  createdAt: string
}

export type SpecDiffDetail = SpecDiffSummary & {
  diff: {
    added: Array<{ method: string; path: string; summary: string }>
    removed: Array<{ method: string; path: string; summary: string; breaking: boolean }>
    changed: Array<{ method: string; path: string; summary: string; breaking: boolean; changes: string[] }>
  }
  impactedCases: Array<{
    caseId: string
    name: string
    method: string
    path: string
    enabled: boolean
    changeKind: 'removed' | 'changed' | string
    breaking: boolean
    reasons: string[]
  }>
}

export type HealingProposal = {
  id: string
  projectId: string
  runId: string
  caseId: string
  caseName: string
  classification: 'stale_case' | 'service_bug' | 'env_issue' | string
  confidence: 'high' | 'medium' | 'low' | string
  summary: string
  reasoning: string
  patch: Record<string, unknown>
  before: Record<string, unknown>
  after: Record<string, unknown>
  status: 'pending' | 'applied' | 'verified' | 'rejected' | string
  verificationRunId?: string | null
  createdAt: string
  updatedAt: string
}

export type DataRecipe = {
  id: string
  projectId: string
  name: string
  description: string
  kind: 'setup' | 'teardown'
  environmentId?: string | null
  steps: FlowStep[]
  stepCount: number
  enabled: boolean
  createdBy?: string | null
  createdAt: string
  updatedAt: string
}

export type AnalyticsTrends = {
  days: number
  environmentName: string
  summary: {
    totalRuns: number
    totalCasesExecuted: number
    passCount: number
    failCount: number
    avgPassRate: number | null
    flakyCaseCount: number
    p50LatencyMs: number | null
    p95LatencyMs: number | null
  }
  daily: Array<{
    date: string
    runCount: number
    caseTotal: number
    passCount: number
    failCount: number
    passRate: number | null
  }>
  slowestEndpoints: Array<{
    method: string
    path: string
    sampleCount: number
    avgMs: number
    p50Ms: number | null
    p95Ms: number | null
    maxMs: number
  }>
  topFailingCases: Array<{
    caseId: string
    name: string
    method: string
    path: string
    passCount: number
    failCount: number
    total: number
    flaky: boolean
    failRate: number
  }>
}
