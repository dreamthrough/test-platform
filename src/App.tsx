import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2 } from 'lucide-react'
import { Platform, Frame, Sidebar } from './reference/Layout'
import { navPages } from './reference/pages'
import { OverviewPage, CoveragePage, DependenciesPage, SpecPage } from './reference/Insights'
import { ReportsPage, ReportDetail } from './reference/Execution'
import { AiConnectionPage } from './AiConnectionPage'
import { AgentWorkbench } from './AgentWorkbench'
import { AuthGate } from './AuthGate'
import { CaseEditor, CasesPage } from './CasesPage'
import { WorkbenchHeader } from './CaseWorkbench'
import { DatasetsPage } from './DatasetsPage'
import { EnvironmentPage } from './EnvironmentPage'
import { FlowEditor, FlowsPage } from './FlowsPage'
import { InterfacesPage, type SpecSummary } from './InterfacesPage'
import { PlansPage } from './PlansPage'
import { ProjectFormModal, ProjectsHubPage } from './ProjectsHubPage'
import { RunReportDialog } from './RunReportDialog'
import { SuiteModal, SuitesPage } from './SuitesPage'
import { TeamProjectsPage } from './TeamProjectsPage'
import { UiAutomationPage } from './UiAutomationPage'
import { Modal, PreflightIssueList } from './WorkbenchUI'
import { DatasetModal, GenerateModal, ImportModal, SingleGenerateModal, type DatasetSummary } from './WorkspaceModals'
import { readAgentConversation, saveAgentConversation } from './lib/agentConversation'
import { api, ApiError, getActiveProjectId, jsonBody, setActiveProjectId } from './lib/api'
import { cacheEnvironmentToken, canRunInEnvironment, readEnvironmentSession } from './lib/environment'
import { firstRunFailure, isRunPending, toRunSummary } from './lib/reports'
import './interface-catalog.css'
import type {
  AgentTurn, AuthStatusResponse, CaseDraft, Endpoint, FlowDraftSeed, PageKey, PlatformUser,
  PreflightIssue, ProjectSummary, RunRecord, RunSource, RunSummary, TestCase,
  TestEnvironment, TestFlow, TestSuite,
} from './types'

type Overview = { endpointCount: number; caseCount: number; runCount: number; failCount: number; specCount: number }
type EditorRoute = { origin: 'cases' | 'flows'; kind: 'case' | 'flow'; id: string }

function readWorkspaceLocation() {
  const [path, query] = location.hash.slice(1).split('?')
  const [, page, kind, id] = path.split('/')
  const modulePage = page === 'report-detail' ? 'report-detail' : navPages.find((item) => item.key === page)?.key || 'cases'
  const params = new URLSearchParams(query)
  const highlighted = modulePage === 'cases' ? params.get('selected') : null
  const report = modulePage === 'agent' ? params.get('report') : null
  const linkedReportId = report && /^[0-9a-f]{12}$/i.test(report) ? report.toLowerCase() : null
  const analyze = modulePage === 'agent' ? params.get('analyze') : null
  const analyzeReportId = analyze && /^[0-9a-f]{12}$/i.test(analyze) ? analyze.toLowerCase() : null
  const editor: EditorRoute | null = (page === 'cases' || page === 'flows') && (kind === 'case' || kind === 'flow') && /^[\w-]+$/.test(id || '')
    ? { origin: page, kind, id } : null
  const requestedProject = params.get('project') || params.get('projectId')
  return { page: modulePage as PageKey, editor, highlighted, linkedReportId, analyzeReportId, detailId: kind, endpoint: params.get('endpoint'), requestedProject }
}

export default function App() {
  const [workspaceLocation, setWorkspaceLocation] = useState(readWorkspaceLocation)
  const { page, editor, highlighted, linkedReportId } = workspaceLocation
  const [overview, setOverview] = useState<Overview>({ endpointCount: 0, caseCount: 0, runCount: 0, failCount: 0, specCount: 0 })
  const [specs, setSpecs] = useState<SpecSummary[]>([])
  const [endpoints, setEndpoints] = useState<Endpoint[]>([])
  const [cases, setCases] = useState<TestCase[]>([])
  const [caseDrafts, setCaseDrafts] = useState<CaseDraft[]>([])
  const [flows, setFlows] = useState<TestFlow[]>([])
  const [suites, setSuites] = useState<TestSuite[]>([])
  const [datasets, setDatasets] = useState<DatasetSummary[]>([])
  const [environments, setEnvironments] = useState<TestEnvironment[]>([])
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [busy, setBusy] = useState(false)
  const [modal, setModal] = useState<'import' | 'generate' | 'generate-single' | 'suite' | 'dataset' | 'new-project' | null>(null)
  const [editingSuite, setEditingSuite] = useState<TestSuite>()
  const [flowDraft, setFlowDraft] = useState<FlowDraftSeed | null>(null)
  const [singleGenerateEndpoint, setSingleGenerateEndpoint] = useState<Endpoint | null>(null)
  const [toast, setToast] = useState('')
  const [selectedRun, setSelectedRun] = useState<RunSummary | RunRecord | Pick<RunSummary, 'id'> | null>(null)
  const openReport = linkedReportId ? runs.find(({ id }) => id === linkedReportId) ?? { id: linkedReportId } : selectedRun
  const [preflightIssues, setPreflightIssues] = useState<PreflightIssue[]>([])
  const [activeRunId, setActiveRunId] = useState('')
  const [agentEntry, setAgentEntry] = useState<HTMLDivElement | null>(null)
  const [agentGoal, setAgentGoal] = useState('')
  const [agentTurns, setAgentTurns] = useState<AgentTurn[]>(readAgentConversation)
  const conversationLoadedRef = useRef(false)
  const [collapsed, setCollapsed] = useState(false)
  const [mobileNavOpen, setMobileNavOpen] = useState(false)
  const main = useRef<HTMLElement>(null)
  const [apiReady, setApiReady] = useState(false)
  const [apiLoaded, setApiLoaded] = useState(false)

  useEffect(() => {
    saveAgentConversation(agentTurns)
    if (!conversationLoadedRef.current || !apiReady) return
    void api('/agent/conversation', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ turns: agentTurns }),
    }).catch(() => undefined)
  }, [agentTurns, apiReady])

  const [authLoaded, setAuthLoaded] = useState(false)
  const [authRequired, setAuthRequired] = useState(false)
  const [needsSetup, setNeedsSetup] = useState(false)
  const [authenticated, setAuthenticated] = useState(false)
  const [currentUser, setCurrentUser] = useState<PlatformUser | null>(null)
  const [projects, setProjects] = useState<ProjectSummary[]>([])
  const [activeProjectId, setActiveProjectIdState] = useState<string>(getActiveProjectId)

  const syncProjects = useCallback((items: ProjectSummary[]) => {
    setProjects(items)
    if (!items.length) return
    const urlReq = readWorkspaceLocation().requestedProject
    const matchedUrl = urlReq ? items.find((item) => item.id === urlReq || item.slug === urlReq) : undefined
    const current = getActiveProjectId()
    const activeItems = items.filter((item) => !item.archivedAt)
    const fallback = activeItems[0]?.id || items[0].id
    const valid = matchedUrl?.id || (items.some((item) => item.id === current) ? current : fallback)
    setActiveProjectId(valid)
    setActiveProjectIdState(valid)
  }, [])

  const loadAuthStatus = useCallback(async () => {
    try {
      const status = await api<AuthStatusResponse>('/auth/status')
      setAuthRequired(status.authRequired)
      setNeedsSetup(status.needsSetup)
      setAuthenticated(status.authenticated)
      setCurrentUser(status.user)
      syncProjects(status.projects)
      setApiReady(true)
    } catch {
      setApiReady(false)
    } finally {
      setAuthLoaded(true)
    }
  }, [syncProjects])

  useEffect(() => { void loadAuthStatus() }, [loadAuthStatus])
  useEffect(() => {
    const onUnauthorized = () => {
      setAuthenticated(false)
      setCurrentUser(null)
    }
    window.addEventListener('api:unauthorized', onUnauthorized)
    return () => window.removeEventListener('api:unauthorized', onUnauthorized)
  }, [])

  const activeProject = projects.find((item) => item.id === activeProjectId) || projects[0]

  const withProjectHash = useCallback((path: string, projectOverride?: ProjectSummary) => {
    const clean = path.replace(/^#?\/?/, '')
    if (clean === 'projects' || clean.startsWith('projects?')) return `#/${clean}`
    const proj = projectOverride || activeProject
    if (!proj) return `#/${clean}`
    const [base, existingQuery] = clean.split('?')
    const params = new URLSearchParams(existingQuery || '')
    params.set('project', proj.slug || proj.id)
    return `#/${base}?${params.toString()}`
  }, [activeProject])

  const navigate = (path: string, replace = false, projectOverride?: ProjectSummary) => {
    const hash = withProjectHash(path, projectOverride)
    if (location.hash !== hash) {
      if (replace) history.replaceState(null, '', hash)
      else history.pushState(null, '', hash)
    }
    setWorkspaceLocation(readWorkspaceLocation())
    window.scrollTo(0, 0)
  }
  const setPage = (nextPage: PageKey) => navigate(nextPage)
  const closeReport = () => {
    setSelectedRun(null)
    if (linkedReportId) {
      history.replaceState(null, '', '#/agent')
      setWorkspaceLocation(readWorkspaceLocation())
    }
  }

  useEffect(() => {
    const sync = () => { setWorkspaceLocation(readWorkspaceLocation()); setMobileNavOpen(false) }
    window.addEventListener('hashchange', sync)
    return () => window.removeEventListener('hashchange', sync)
  }, [])

  const notify = useCallback((message: string) => {
    setToast(message)
    window.setTimeout(() => setToast(''), 3200)
  }, [])

  const reload = useCallback(async () => {
    try {
      const [summary, specList, endpointList, caseList, caseDraftList, flowList, suiteList, datasetList, envList, runList] = await Promise.all([
        api<Overview>('/overview'), api<{ items: SpecSummary[] }>('/specs'), api<{ items: Endpoint[] }>('/endpoints'),
        api<{ items: TestCase[] }>('/cases?verification=true'), api<{ items: CaseDraft[] }>('/case-drafts'),
        api<{ items: TestFlow[] }>('/flows'), api<{ items: TestSuite[] }>('/suites'), api<{ items: DatasetSummary[] }>('/datasets'),
        api<{ items: TestEnvironment[] }>('/environments'), api<{ items: RunSummary[] }>('/runs?summary=true'),
      ])
      setOverview(summary)
      setSpecs(specList.items)
      setEndpoints(endpointList.items)
      setCases(caseList.items)
      setCaseDrafts(caseDraftList.items)
      setFlows(flowList.items)
      setSuites(suiteList.items)
      setDatasets(datasetList.items)
      setEnvironments(envList.items)
      setRuns(runList.items)
      setApiReady(true)
    } catch {
      setApiReady(false)
    } finally {
      setApiLoaded(true)
    }
  }, [])

  useEffect(() => {
    if (authLoaded && (!authRequired || authenticated)) {
      void reload()
      conversationLoadedRef.current = false
      void api<{ turns: AgentTurn[] }>('/agent/conversation').then(({ turns }) => {
        if (Array.isArray(turns)) setAgentTurns(turns)
      }).catch(() => undefined).finally(() => {
        conversationLoadedRef.current = true
      })
    }
  }, [reload, authLoaded, authRequired, authenticated, activeProjectId])

  useEffect(() => {
    const req = workspaceLocation.requestedProject
    if (!req || !projects.length) return
    const match = projects.find((item) => item.id === req || item.slug === req)
    if (match && match.id !== activeProjectId) {
      setActiveProjectId(match.id)
      setActiveProjectIdState(match.id)
      setSelectedRun(null)
      setActiveRunId('')
    }
  }, [workspaceLocation.requestedProject, projects, activeProjectId])

  const selectProject = (projectId: string, navigateToOverview = false) => {
    const target = projects.find((item) => item.id === projectId)
    setActiveProjectId(projectId)
    setActiveProjectIdState(projectId)
    setSelectedRun(null)
    setActiveRunId('')
    if (navigateToOverview) {
      navigate('overview', false, target)
    } else if (page !== 'projects') {
      const currentPath = location.hash.slice(2) || page
      navigate(currentPath, true, target)
    }
  }

  const handleLogout = async () => {
    try { await api('/auth/logout', { method: 'POST' }) } catch { /* ignore */ }
    setAuthenticated(false)
    setCurrentUser(null)
    setProjects([])
  }

  useEffect(() => {
    main.current?.scrollTo(0, 0)
    window.scrollTo(0, 0)
    setMobileNavOpen(false)
  }, [page, editor?.id, workspaceLocation.detailId])

  useEffect(() => {
    if (!activeRunId) return
    const timer = window.setInterval(() => {
      void api<RunRecord>(`/runs/${activeRunId}`).then((run) => {
        setSelectedRun((current) => current?.id === run.id ? run : current)
        if (run.status !== 'queued' && run.status !== 'running') {
          setActiveRunId('')
          void reload()
          if (run.results.some((item) => item.preflightBlocked || item.steps?.some((step) => step.preflightBlocked))) {
            setSelectedRun(run)
            notify('有请求因缺少必填字段未发送')
          } else if (run.status === 'passed') notify(`执行完成，${run.passCount} 条用例全部通过`)
          else notify(`执行完成，${run.failCount} 条用例需要查看`)
        } else {
          setRuns((current) => [toRunSummary(run), ...current.filter((item) => item.id !== run.id)])
        }
      }).catch(() => setActiveRunId(''))
    }, 1100)
    return () => window.clearInterval(timer)
  }, [activeRunId, reload, notify])

  const activeEnvironment = environments.find((env) => env.isActive)
  const missingEnvironmentVariables = preflightIssues.some((issue) => !!issue.missingVariables?.length)

  const updateRunSummary = useCallback((summary: RunSummary) => {
    setRuns((current) => current.some(({ id }) => id === summary.id)
      ? current.map((run) => run.id === summary.id ? summary : run)
      : [summary, ...current])
  }, [])

  const updateAgentRun = useCallback((turnId: string, run: RunRecord) => {
    const summary = toRunSummary(run)
    setAgentTurns((current) => current.map((turn) => {
      if (turn.id !== turnId) return turn
      const caseCreation = turn.caseCreation?.run ? {
        ...turn.caseCreation,
        status: isRunPending(summary.status) ? 'running' : summary.status,
        run: summary,
      } : turn.caseCreation
      return {
        ...turn,
        caseCreation,
        execution: { state: 'submitted', summary, failure: firstRunFailure(run) },
      }
    }))
    updateRunSummary(summary)
    setSelectedRun((current) => current?.id === run.id ? run : current)
    if (!isRunPending(summary.status)) void reload()
  }, [reload, updateRunSummary])

  const setAgentRunLoadFailed = useCallback((turnId: string, loadFailed: boolean) => {
    setAgentTurns((current) => current.map((turn) => turn.id === turnId && turn.execution?.state === 'submitted'
      ? { ...turn, execution: { ...turn.execution, loadFailed } } : turn))
  }, [])

  const runTests = async (caseIds?: string[], source?: RunSource) => {
    const block = (message: string, issues?: PreflightIssue[]) => {
      if (issues?.length) setPreflightIssues(issues)
      else notify(message)
    }
    if (!activeEnvironment?.baseUrl) {
      setPage('environment')
      block('请先为激活的环境配置 Base URL。')
      return
    }
    const requested = cases.filter((item) => item.enabled && (!caseIds || caseIds.includes(item.id)))
    const runnable = requested.filter((item) => canRunInEnvironment(item, activeEnvironment.id))
    if (!source && !runnable.length) {
      block(requested.length ? '所选用例不适用于当前环境「' + activeEnvironment.name + '」' : '没有已启用的用例可运行')
      return
    }
    setBusy(true)
    setPreflightIssues([])
    try {
      const { auth, secretVariables, timeoutSec, tokenBaseUrl } = readEnvironmentSession(activeEnvironment.id)
      const runtimeSecrets = { ...secretVariables }
      if (tokenBaseUrl && tokenBaseUrl !== activeEnvironment.baseUrl) delete runtimeSecrets.access_token
      const { environmentVariableUpdate, ...run } = await api<RunRecord & { environmentVariableUpdate?: { environmentId: string; accessToken: string } }>('/runs', jsonBody({
        environmentId: activeEnvironment.id,
        ...(source || { caseIds: requested.map((item) => item.id) }),
        auth,
        secretVariables: runtimeSecrets,
        settings: { timeoutSec },
      }))
      if (environmentVariableUpdate?.environmentId === activeEnvironment.id) {
        cacheEnvironmentToken(activeEnvironment.id, activeEnvironment.baseUrl, environmentVariableUpdate.accessToken)
        void api<{ items: TestEnvironment[] }>('/environments').then(({ items }) => setEnvironments(items)).catch(() => undefined)
      }
      setActiveRunId(run.id)
      updateRunSummary(toRunSummary(run))
      setPage('reports')
      notify(run.skippedCount > 0 ? '已启动执行，跳过 ' + run.skippedCount + ' 条停用或不适用于当前环境的用例' : '执行已启动')
    } catch (error) {
      const detail = error instanceof ApiError ? error.detail as { code?: string; issues?: PreflightIssue[] } | null : null
      if (detail?.code === 'missing_required_fields' && detail.issues?.length) {
        block('补齐以下项目后重新执行。本次没有发送请求。', detail.issues)
      } else {
        block(error instanceof Error ? error.message : '启动执行失败')
      }
    } finally {
      setBusy(false)
    }
  }

  const toggleCase = async (item: TestCase) => {
    try {
      const updated = await api<TestCase>(`/cases/${item.id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: !item.enabled }) })
      setCases((current) => current.map((row) => row.id === updated.id ? updated : row))
      if (updated.method === 'FLOW') await reload()
    } catch (error) { notify(error instanceof Error ? error.message : '更新用例失败') }
  }

  const deleteCases = async (ids: string[]) => {
    if (!ids.length) return
    const selectedNames = cases.filter((item) => ids.includes(item.id)).map((item) => item.name)
    const prompt = ids.length === 1
      ? `确定删除测试用例「${selectedNames[0] || ids[0]}」吗？删除后无法在用例库中恢复。`
      : `确定删除选中的 ${ids.length} 条测试用例吗？删除后无法在用例库中恢复。`
    if (!window.confirm(prompt)) return
    setBusy(true)
    try {
      const result = await api<{ count: number }>('/cases', { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids }) })
      await reload()
      notify(`已删除 ${result.count} 条测试用例`)
    } catch (error) { notify(error instanceof Error ? error.message : '删除用例失败') }
    finally { setBusy(false) }
  }

  const openFlow = (flow?: TestFlow) => {
    setFlowDraft(null)
    navigate(`flows/flow/${flow?.id || 'new'}`)
  }
  const openFlowWithDraft = (draft: FlowDraftSeed) => {
    setFlowDraft(draft)
    navigate('flows/flow/new')
  }
  const openSuite = (suite?: TestSuite) => { setEditingSuite(suite); setModal('suite') }
  const editCase = (item: TestCase) => {
    const flow = flows.find((row) => row.caseId === item.id)
    navigate(flow ? `cases/flow/${flow.id}` : `cases/case/${item.id}`)
  }

  const deleteSuite = async (suite: TestSuite) => {
    if (!window.confirm('删除测试套件「' + suite.name + '」？套件中的用例会保留在用例库。')) return
    setBusy(true)
    try {
      await api('/suites/' + suite.id, { method: 'DELETE' })
      setSuites((current) => current.filter((item) => item.id !== suite.id))
      notify('已删除套件「' + suite.name + '」')
    } catch (error) {
      notify(error instanceof Error ? error.message : '删除套件失败')
    } finally {
      setBusy(false)
    }
  }

  const editingFlow = editor?.kind === 'flow' ? flows.find((flow) => flow.id === editor.id) : undefined
  const editingCase = editor?.kind === 'case' ? cases.find((item) => item.id === editor.id) : undefined
  const openLinkedCase = (id: string) => navigate(`cases?${new URLSearchParams({ selected: id })}`)
  const editorHash = editor ? `#/${editor.origin}/${editor.kind}/${editor.id}` : null
  const editorBackLabel = editor?.origin === 'flows' ? '返回业务流列表' : '返回测试用例列表'
  const showRun = (id: string) => setSelectedRun(runs.find((run) => run.id === id) ?? { id })
  const generate = () => setModal('generate')
  const generateSingle = (endpoint: Endpoint) => { setSingleGenerateEndpoint(endpoint); setModal('generate-single') }

  if (authLoaded && authRequired && !authenticated) {
    return (
      <AuthGate
        needsSetup={needsSetup}
        onAuthenticated={({ user, projects: nextProjects }) => {
          setCurrentUser(user)
          setNeedsSetup(false)
          setAuthenticated(true)
          syncProjects(nextProjects)
        }}
      />
    )
  }

  return <Platform.Provider value={{ page, setAgentEntry, mobile: mobileNavOpen, setMobile: setMobileNavOpen, refresh: reload, notify, cases, runs, showRun, activeProject }}>
    <div className={'shell' + (collapsed ? ' compact' : '') + (editor ? ' editor-open' : '')} data-view={page} onKeyDown={(event) => {
      if (event.key === 'Escape') { setMobileNavOpen(false); setPreflightIssues([]) }
    }}>
      <Sidebar
        collapsed={collapsed}
        toggle={() => setCollapsed(!collapsed)}
        user={currentUser}
        authRequired={authRequired}
        projects={projects}
        activeProjectId={activeProjectId}
        onSelectProject={(id) => selectProject(id, false)}
        onCreateProject={() => setModal('new-project')}
        onOpenProjectsHub={() => setPage('projects')}
        onLogout={() => void handleLogout()}
      />
      <main className={page === 'overview' ? 'main main--canvas' : 'main'} ref={main}>
        {apiLoaded && !apiReady && <div className="engine-notice"><AlertTriangle size={15} />本地测试引擎未连接，请启动 FastAPI 服务后刷新。</div>}
        {editor ? <Frame editor>{editor.kind === 'flow' && (editingFlow || editor.id === 'new') ? <FlowEditor key={editor.id + (flowDraft ? ':draft:' + flowDraft.name : '')} flow={editingFlow} initialDraft={editor.id === 'new' ? flowDraft : null}
          endpoints={endpoints} environments={environments} activeEnvironment={activeEnvironment} runBusy={busy}
          backLabel={editorBackLabel} onClose={() => { setFlowDraft(null); setPage(editor.origin) }} onOpenCase={openLinkedCase} onRun={(id) => void runTests(undefined, { flowId: id })}
          onSaved={async (message, result, showCase) => {
            setFlowDraft(null)
            await reload()
            notify(message)
            if (location.hash.split('?')[0] !== editorHash) return
            if (showCase) openLinkedCase(result.caseId)
            else navigate(editor.origin, true)
          }} /> : editingCase ? <CaseEditor key={editingCase.id} item={editingCase} endpoint={endpoints.find((endpoint) => endpoint.id === editingCase.endpointId)}
          environments={environments} activeEnvironment={activeEnvironment} runBusy={busy} onClose={() => setPage(editor.origin)}
          onRun={() => void runTests([editingCase.id])} onDone={async (message) => { await reload(); notify(message) }} /> :
          <div className="case-workbench"><WorkbenchHeader title={apiLoaded ? (apiReady ? '找不到编辑对象' : '无法连接测试引擎') : '正在加载'} subtitle="测试用例编辑"
            backLabel={editorBackLabel} onBack={() => setPage(editor.origin)} /></div>}</Frame> : <>
          {page === 'projects' && <ProjectsHubPage activeProjectId={activeProjectId} isAdmin={currentUser?.role === 'admin'} onEnterProject={(id, go) => selectProject(id, go)} onProjectsChanged={loadAuthStatus} />}
          {page === 'overview' && <OverviewPage overview={overview} environments={environments} onImport={() => setModal('import')} onGenerate={generate} />}
          {page === 'coverage' && <CoveragePage endpoints={endpoints} onGenerate={generate} onSingle={generateSingle} />}
          {page === 'dependencies' && <DependenciesPage flows={flows} endpoints={endpoints} onCreate={() => openFlow()} onCreateDraft={openFlowWithDraft} onEdit={openFlow} />}
          {page === 'spec' && <SpecPage />}
          {page === 'ui_pages' && <UiAutomationPage environments={environments} activeEnvironment={activeEnvironment} initialTab="page_list" />}
          {page === 'ui_automation' && <UiAutomationPage environments={environments} activeEnvironment={activeEnvironment} initialTab="pages" />}
          {page === 'ui_cases' && <UiAutomationPage environments={environments} activeEnvironment={activeEnvironment} initialTab="cases" />}
          {page === 'ui_reports' && <UiAutomationPage environments={environments} activeEnvironment={activeEnvironment} initialTab="runs" />}
          {page === 'interfaces' && <InterfacesPage endpoints={endpoints} specs={specs} initialEndpointId={workspaceLocation.endpoint} activeEnvironment={activeEnvironment} loaded={apiLoaded} ready={apiReady} environments={environments} busy={busy} onRun={runTests} onRefresh={reload} onImport={() => setModal('import')} onGenerateSingle={generateSingle} onPage={setPage} />}
          {page === 'cases' && <CasesPage key={workspaceLocation.endpoint || highlighted} endpoint={workspaceLocation.endpoint} cases={cases} drafts={caseDrafts} environments={environments} activeEnvironment={activeEnvironment} highlighted={highlighted} onToggle={toggleCase} onGenerate={() => setModal('generate')} onEdit={editCase} onDelete={deleteCases} onRun={runTests} onRefresh={reload} onOpenRun={(id) => setSelectedRun(runs.find((run) => run.id === id) ?? { id })} busy={busy} />}
          {page === 'flows' && <FlowsPage flows={flows} environments={environments} environment={activeEnvironment} busy={busy} onCreate={() => openFlow()} onCreateDraft={openFlowWithDraft} onEdit={openFlow} onRun={(flow) => void runTests(undefined, { flowId: flow.id })} onRefresh={reload} onConfigureAi={() => setPage('ai')} />}
          {page === 'suites' && <SuitesPage suites={suites} cases={cases} environment={activeEnvironment} busy={busy} onCreate={() => openSuite()} onEdit={openSuite} onRun={(suite) => void runTests(undefined, { suiteId: suite.id })} onRemove={(suite) => void deleteSuite(suite)} />}
          {page === 'datasets' && <DatasetsPage projectId={activeProjectId} datasets={datasets} endpoints={endpoints} environments={environments} onImport={() => setModal('dataset')} onRefresh={reload} />}
          {page === 'environment' && <EnvironmentPage environments={environments} onChange={(items, message) => { setEnvironments(items); notify(message) }} />}
          {page === 'plans' && <PlansPage projectId={activeProjectId} cases={cases} suites={suites} flows={flows} environments={environments} runs={runs} onDataChanged={reload} onOpenRun={(id) => setSelectedRun(runs.find((run) => run.id === id) ?? { id })} />}
          {page === 'reports' && <ReportsPage />}
          {page === 'report-detail' && <ReportDetail key={workspaceLocation.detailId} id={workspaceLocation.detailId} onRun={runTests} busy={busy} environment={activeEnvironment} />}
          {page === 'ai' && <Frame><AiConnectionPage /></Frame>}
          {page === 'team' && <TeamProjectsPage user={currentUser} projects={projects} activeProjectId={activeProjectId} onSelectProject={selectProject} onProjectsChanged={loadAuthStatus} />}
        </>}
        <AgentWorkbench entry={agentEntry} fullPage={page === 'agent'} location={workspaceLocation}
          analyzeReportId={workspaceLocation.analyzeReportId}
          onConsumeAnalyzeReport={() => {
            history.replaceState(null, '', withProjectHash('agent'))
            setWorkspaceLocation(readWorkspaceLocation())
          }}
          runs={runs}
          goal={agentGoal} onGoal={setAgentGoal} cases={cases} suites={suites} environments={environments} ready={apiReady} running={busy}
          turns={agentTurns} onTurn={(turn) => setAgentTurns((current) => [...current, turn])} onClear={() => setAgentTurns([])}
          onConfigure={() => setPage('ai')} onManageEnvironments={() => setPage('environment')}
          onDataChanged={reload}
          onRetryStatus={(turnId) => setAgentRunLoadFailed(turnId, false)} />
      </main>

      {modal === 'import' && <ImportModal projectName={activeProject?.name || '默认项目'} onClose={() => setModal(null)} onDone={async (message) => { setModal(null); await reload(); setPage('interfaces'); notify(message) }} />}
      {modal === 'generate' && <GenerateModal endpoints={endpoints} specs={specs} datasets={datasets} onConfigureAi={() => { setModal(null); setPage('ai') }} onClose={() => setModal(null)} onDone={async (message) => { setModal(null); await reload(); setPage('cases'); notify(message) }} />}
      {modal === 'generate-single' && singleGenerateEndpoint && <SingleGenerateModal endpoint={singleGenerateEndpoint} datasets={datasets} onConfigureAi={() => { setModal(null); setSingleGenerateEndpoint(null); setPage('ai') }} onClose={() => setModal(null)} onDone={async (message) => { setModal(null); setSingleGenerateEndpoint(null); await reload(); setPage('cases'); notify(message) }} />}
      {modal === 'suite' && <SuiteModal suite={editingSuite} cases={cases} environments={environments} onClose={() => setModal(null)} onSaved={(suite) => {
        setModal(null); setSuites((items) => [suite, ...items.filter((item) => item.id !== suite.id)]); notify('测试套件已保存')
      }} />}
      {modal === 'dataset' && <DatasetModal onClose={() => setModal(null)} onDone={async (message) => { setModal(null); await reload(); notify(message) }} />}
      {modal === 'new-project' && <ProjectFormModal onClose={() => setModal(null)} onSaved={async (saved) => {
        setModal(null)
        await loadAuthStatus()
        selectProject(saved.id, true)
        notify(`已创建并进入项目「${saved.name}」`)
      }} />}
      {agentTurns.map(({ id, execution }) => execution?.state === 'submitted' && !execution.loadFailed && isRunPending(execution.summary.status)
        ? <AgentRunTracker key={execution.summary.id} runId={execution.summary.id} turnId={id}
          onUpdate={updateAgentRun} onLoadFailed={setAgentRunLoadFailed} /> : null)}
      {openReport && <RunReportDialog key={openReport.id} run={openReport} onClose={closeReport} />}
      {!!preflightIssues.length && <Modal title={missingEnvironmentVariables ? '缺少运行配置' : '缺少必填字段'} subtitle="补齐以下项目后重新执行。本次没有发送请求。" onClose={() => setPreflightIssues([])}>
        <PreflightIssueList issues={preflightIssues} />
        <div className="modal-actions">
          <button className={missingEnvironmentVariables ? 'button-quiet' : 'button-primary'} autoFocus={!missingEnvironmentVariables} onClick={() => setPreflightIssues([])}>返回修改</button>
          {missingEnvironmentVariables && <button className="button-primary" autoFocus onClick={() => { setPreflightIssues([]); setPage('environment') }}>去环境管理</button>}
        </div>
      </Modal>}
      {toast && <div className="toast"><CheckCircle2 size={16} />{toast}</div>}
    </div>
  </Platform.Provider>
}

function AgentRunTracker({ runId, turnId, onUpdate, onLoadFailed }: {
  runId: string
  turnId: string
  onUpdate: (turnId: string, run: RunRecord) => void
  onLoadFailed: (turnId: string, loadFailed: boolean) => void
}) {
  useEffect(() => {
    const controller = new AbortController()
    let timer = 0
    let failures = 0
    let lastStatus: RunSummary['status'] | undefined
    const poll = async () => {
      try {
        const run = await api<RunRecord>(`/runs/${runId}`, { signal: controller.signal })
        if (controller.signal.aborted) return
        failures = 0
        if (run.status !== lastStatus) onUpdate(turnId, run)
        lastStatus = run.status
        if (!isRunPending(run.status)) return
      } catch {
        if (controller.signal.aborted) return
        if (++failures >= 3) {
          onLoadFailed(turnId, true)
          return
        }
      }
      timer = window.setTimeout(() => void poll(), 1100)
    }
    timer = window.setTimeout(() => void poll(), 1100)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [runId, turnId, onUpdate, onLoadFailed])
  return null
}
