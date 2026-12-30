import { AttachmentButtons, AttachmentPreview, type useAgentAttachment } from './AgentAttachments'
import { useLayoutEffect, useRef, type ReactNode } from 'react'
import { ArrowUp, ArrowUpRight, ChevronsRight, ChevronRight, CircleHelp, FileSearch, ListChecks, LoaderCircle, PanelRightOpen, Sparkles, X } from 'lucide-react'

const drawerId = 'test-agent-drawer'

export function AgentEntry({
  goal, onGoal, locked, maxLength, upload, onSubmit,
  supervisorMode = true, onToggleSupervisor,
}: {
  goal: string; onGoal: (text: string) => void; locked: boolean; maxLength: number
  upload: ReturnType<typeof useAgentAttachment>; onSubmit: () => void
  supervisorMode?: boolean; onToggleSupervisor?: () => void
}) {
  const send = (!!goal.trim() || !!upload.item) && !locked && !upload.invalid && goal.length <= maxLength
  return <form className="agent-entry" {...upload.handlers} onSubmit={event => {event.preventDefault(); onSubmit()}}>
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
      <label htmlFor="agent-entry-goal" style={{ margin: 0 }}><Sparkles size={18} aria-hidden="true" /><span>测试 Agent</span></label>
      {onToggleSupervisor && (
        <button
          type="button"
          className="btn btn--sm"
          aria-pressed={supervisorMode}
          onClick={onToggleSupervisor}
          title="Supervisor 路由：自动拆解任务给子 Agent；不明确指令先反问，危险操作先拦截，防死循环"
          style={{
            fontSize: 12,
            height: 26,
            padding: '0 9px',
            borderRadius: 999,
            borderColor: supervisorMode ? 'var(--primary)' : 'var(--line-strong)',
            background: supervisorMode ? 'var(--primary-weak)' : 'var(--bg)',
            color: supervisorMode ? 'var(--primary)' : 'var(--muted)',
          }}
        >
          Supervisor 路由：{supervisorMode ? '已开启' : '已关闭'}
        </button>
      )}
    </div>
    <textarea id="agent-entry-goal" rows={4} aria-label="向测试 Agent 提问" value={goal} readOnly={locked}
      placeholder={supervisorMode
        ? '输入明确测试目标（如：分析报告 xxx 失败原因、做一次发版前门禁评估、探索页面 URL），模糊或危险指令会先向您确认…'
        : '描述测试目标，或粘贴截图让 Agent 帮你分析…'}
      maxLength={maxLength}
      onChange={event => onGoal(event.target.value)}
      onKeyDown={event => {
        if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return
        event.preventDefault()
        if (!event.repeat) onSubmit()
      }} />
    <AttachmentPreview upload={upload} />
    <div className="agent-entry-tools">
      <AttachmentButtons upload={upload} />
      <span className="agent-key-hint">
        {supervisorMode ? '默认走 Supervisor 路由 · ' : ''}Enter 发送 · Shift + Enter 换行
      </span>
    <button aria-controls={drawerId} aria-haspopup="dialog" className="agent-entry-action" type="submit"
      aria-label={send ? '发送给测试 Agent' : '展开测试 Agent 对话'} title={send ? '发送 · Enter' : '展开对话'}>
      {locked ? <LoaderCircle className="spin" size={17} /> : send ? <ArrowUp size={18} /> : <PanelRightOpen size={17} />}
    </button>
    </div>
  </form>
}

const examples = [
  { icon: FileSearch, text: '分析最近一次测试失败的原因' },
  { icon: ListChecks, text: '帮我生成订单查询接口的测试用例' },
  { icon: CircleHelp, text: '哪些接口还没有测试用例？' },
]

export function AgentWelcome({hasDraft, onChoose}: {hasDraft: boolean; onChoose: (text: string) => void}) {
  return <div className="agent-welcome">
    <h3>这次想测什么？</h3>
    <p>可以描述测试目标，也可以提供用例名称或报告编号。</p>
    {!hasDraft && examples.map(({icon: Icon, text}) => <button type="button" key={text} onClick={() => onChoose(text)}>
      <Icon size={16} aria-hidden="true" />{text}<ChevronRight size={14} aria-hidden="true" />
    </button>)}
  </div>
}

export function AgentDrawer({open, onOpen, onClose, pending, children}: {
  open: boolean; onOpen: () => void; onClose: () => void; pending: boolean; children: ReactNode
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const panel = dialog.current!
    if (open) {
      panel.showModal()
      panel.querySelector('textarea.agent-goal')?.scrollIntoView({block:'nearest'})
      panel.querySelector<HTMLTextAreaElement>('textarea.agent-goal')?.focus({preventScroll:true})
    }
    return () => panel.close()
  }, [open])

  return <>
    <button type="button" className="agent-launch" aria-label="打开测试 Agent" aria-controls={drawerId}
      aria-haspopup="dialog" aria-expanded={open} onClick={onOpen}>
      {pending ? <LoaderCircle size={22} className="spin" /> : <Sparkles size={22} />}
      <span aria-hidden="true">{pending ? '处理中' : '测试 Agent'}</span>
    </button>
    <dialog ref={dialog} id={drawerId} className="agent-drawer" aria-labelledby="agent-drawer-title"
      onCancel={event => {event.preventDefault(); onClose()}}
      >
      <button type="button" className="agent-fold-tab" onClick={onClose} title="收起测试 Agent" aria-label="向右收起面板"><ChevronsRight size={18} /></button>
      <header className="agent-drawer-head">
        <Sparkles size={19} aria-hidden="true" /><h2 id="agent-drawer-title">测试 Agent</h2>
        <a href="#/agent" className="icon-btn" title="打开完整工作台" aria-label="打开完整工作台"><ArrowUpRight /></a>
        <button className="icon-btn" type="button" title="收起" aria-label="收起测试 Agent" onClick={onClose}><X /></button>
      </header>
      {children}
    </dialog>
  </>
}
