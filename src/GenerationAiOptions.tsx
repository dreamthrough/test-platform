import { useRef, useState } from 'react'
import { FileText, LoaderCircle, Paperclip, Sparkles, X } from 'lucide-react'
import { connectionLabel, readAiConnection } from './lib/ai'
import './generation-ai.css'

const MAX_CONDITIONS = 2000
const MAX_FILE_BYTES = 32 * 1024
const FILE_TYPES = ['.md', '.txt', '.csv', '.json', '.yaml', '.yml', '.xml', '.log']
const FILE_HINT = '支持 UTF-8 文本（MD、TXT、CSV、JSON、YAML、XML、LOG），最多 32 KB。'

type Attachment = { name: string; text: string }

export function useGenerationAi() {
  const [connection] = useState(readAiConnection)
  const [enabled, setEnabled] = useState(false)
  const [supervisorGuard, setSupervisorGuard] = useState(true)
  const [conditions, setConditions] = useState('')
  const [attachment, setAttachment] = useState<Attachment>()
  const [fileError, setFileError] = useState('')
  const [readingFile, setReadingFile] = useState(false)

  function clearAttachment() {
    setAttachment(undefined)
    setFileError('')
  }

  async function readAttachment(file?: File) {
    if (!file || readingFile) return
    clearAttachment()
    if (file.size > MAX_FILE_BYTES || file.name.length > 255 || !FILE_TYPES.some((type) => file.name.toLowerCase().endsWith(type))) {
      setFileError(`无法添加此文件。${FILE_HINT}`)
      return
    }
    setReadingFile(true)
    try {
      const text = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
      if (!text.trim() || text.includes('\0')) {
        setFileError('请选择包含内容的 UTF-8 文本文件。')
        return
      }
      setAttachment({ name: file.name, text })
    } catch {
      setFileError('无法读取文件，请检查文件是否为 UTF-8 编码。')
    } finally {
      setReadingFile(false)
    }
  }

  const extraConditions = conditions.trim()
  return {
    connection, enabled, setEnabled, supervisorGuard, setSupervisorGuard, conditions, setConditions, attachment, readingFile, fileError, readAttachment, clearAttachment,
    blocked: enabled && (readingFile || !!fileError),
    hasContext: Boolean(extraConditions || attachment),
    requestFields: enabled && connection ? { llm: connection, extraConditions, attachment, supervisorGuard } : { supervisorGuard },
  }
}

export function GenerationAiOptions({ ai, busy, onConfigure, allowAutoSelect = false }: {
  ai: ReturnType<typeof useGenerationAi>; busy: boolean; onConfigure: () => void; allowAutoSelect?: boolean
}) {
  const fileInput = useRef<HTMLInputElement>(null)
  if (!ai.connection) return <div className="generation-ai-config"><span>未配置 AI，可使用本地 Schema 生成。</span><button type="button" className="button-quiet" onClick={onConfigure}><Sparkles size={14} />接入 AI</button></div>

  return <div className="generation-ai">
    <label className="checkbox-line model-toggle"><input type="checkbox" checked={ai.enabled} disabled={busy || ai.readingFile} onChange={(event) => ai.setEnabled(event.target.checked)} /><span>本次使用 AI 生成 · {connectionLabel(ai.connection)}</span></label>
    {ai.enabled && <div className="generation-ai-context">
      <label className="checkbox-line" style={{ fontSize: 12.5, color: 'var(--primary)' }}>
        <input type="checkbox" checked={ai.supervisorGuard} disabled={busy} onChange={(event) => ai.setSupervisorGuard(event.target.checked)} />
        <span>Supervisor 路由安全护栏（默认开启：拦截危险/生产指令，模糊需求先反问，不编造接口）</span>
      </label>
      <label className="form-field">
        <span>本轮补充条件{!allowAutoSelect && <em> 可选</em>}</span>
        <textarea value={ai.conditions} disabled={busy} maxLength={MAX_CONDITIONS} rows={3}
          onChange={(event) => ai.setConditions(event.target.value)} placeholder={allowAutoSelect ? '例如：为提交订单和取消订单生成用例，覆盖正常下单和重复取消。' : '例如：覆盖数量为 1 和上限值的场景，账号使用 ${测试账号}。'} />
      </label>
      <div className="generation-ai-attachments">
        <input ref={fileInput} type="file" hidden accept={FILE_TYPES.join(',')} onChange={(event) => {
          const file = event.currentTarget.files?.[0]
          event.currentTarget.value = ''
          void ai.readAttachment(file)
        }} />
        <button type="button" className="button-secondary" disabled={busy || ai.readingFile} onClick={() => fileInput.current?.click()}>
          {ai.readingFile ? <LoaderCircle size={14} className="spin" aria-hidden="true" /> : <Paperclip size={14} aria-hidden="true" />}
          {ai.readingFile ? '正在读取' : ai.attachment ? '更换文件' : '上传参考文件'}
        </button>
        {ai.attachment && <div className="generation-ai-file">
          <FileText size={14} aria-hidden="true" /><span title={ai.attachment.name}>{ai.attachment.name}</span>
          <button type="button" className="icon-button small" aria-label="移除参考文件" disabled={busy} onClick={ai.clearAttachment}><X size={13} aria-hidden="true" /></button>
        </div>}
      </div>
      {ai.fileError ? <div className="generation-ai-attachments"><span className="form-error" role="alert">{ai.fileError}</span><button className="button-quiet" type="button" onClick={ai.clearAttachment}>不使用附件</button></div>
        : <p>{FILE_HINT}</p>}
      <p>{allowAutoSelect ? '补充条件和附件会发送给当前模型。自动匹配时会发送接口目录，随后仅发送匹配接口的完整定义。' : '所选接口定义、补充条件和附件内容会发送给当前模型。'}</p>
    </div>}
  </div>
}
