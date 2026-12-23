import { useRef, useState, type ClipboardEvent, type DragEvent } from 'react'
import { FileText, ImagePlus, LoaderCircle, Paperclip, X } from 'lucide-react'
import { api } from './lib/api'
import { readAiConnection } from './lib/ai'

const files = '.txt,.md,.csv,.json,.yaml,.yml,.xml,.log'
const images = '.png,.jpg,.jpeg,.webp'
const maxText = 32 * 1024
const maxImage = 5 * 1024 * 1024
const imageHint = 'PNG、JPEG、WebP，最大 5 MB'
const textHint = 'TXT、MD、CSV、JSON、YAML、XML、LOG，最大 32 KB'
type Attachment = { name: string; text: string; preview?: string; mode?: 'ocr' | 'vision' }

async function readImage(file: File) {
  if (!file.size || file.size > maxImage) throw Error(imageHint)
  const bytes = new Uint8Array(await file.slice(0,12).arrayBuffer())
  const signature = String.fromCharCode(...bytes)
  const mime = signature.startsWith('\x89PNG\r\n\x1a\n') ? 'image/png' : signature.startsWith('\xff\xd8\xff') ? 'image/jpeg'
    : signature.startsWith('RIFF') && signature.endsWith('WEBP') ? 'image/webp' : ''
  if (!mime) throw Error(imageHint)
  const blob = file.slice(0, file.size, mime)
  const preview = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(Error('图片读取失败'))
    reader.readAsDataURL(blob)
  })
  const check = new Image()
  check.src = preview
  try { await check.decode() } catch { throw Error('图片无法解码，请重新选择') }
  if (check.naturalWidth * check.naturalHeight > 24000000) throw Error('图片分辨率过大，请裁剪后再试')
  return preview
}

export function useAgentAttachment(pending: boolean, resetError: () => void) {
  const [item, setItem] = useState<Attachment>()
  const [reading, setReading] = useState(false)
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  const locked = pending || reading
  function clear() {
    request.current?.abort()
    request.current = null
    setReading(false); setItem(undefined); setError(''); resetError()
  }
  async function recognize(image: Attachment) {
    if (!image.preview || pending) return
    const controller = new AbortController()
    request.current?.abort(); request.current = controller
    setItem({...image, mode:'ocr'}); setReading(true); setError(''); resetError()
    try {
      const result = await api<{text:string}>('/ai/image-text', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({image:image.preview}), signal:controller.signal,
      })
      if (!controller.signal.aborted) setItem({...image, mode:'ocr', text:result.text})
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : '未能识别文字')
    } finally {
      if (request.current === controller) { request.current = null; setReading(false) }
    }
  }
  async function attach(list: FileList | null) {
    if (!list?.length || locked) return
    resetError(); setError('')
    if (list.length !== 1) { setError('每条消息支持一个文件或一张图片'); return }
    const file = list[0]
    const name = file.name
    const ext = name.slice(name.lastIndexOf('.')).toLowerCase()
    setReading(true)
    try {
      if (name.length > 255) throw Error('文件名太长，请缩短后重试')
      if (images.split(',').includes(ext) || file.type.startsWith('image/')) {
        const preview = await readImage(file)
        const connection = readAiConnection()
        const image: Attachment = {name, preview, text:'', mode:'vision'}
        if (connection?.mode !== 'api' || connection.provider === 'deepseek' || /deepseek/i.test(connection.model)) {
          await recognize(image)
        } else setItem(image)
      } else {
        if (!files.split(',').includes(ext) || file.size > maxText) throw Error(textHint)
        const text = new TextDecoder('utf-8', {fatal:true}).decode(await file.arrayBuffer())
        if (!text.trim() || text.includes('\0')) throw Error('请选择非空 UTF-8 文本文件')
        setItem({name,text})
      }
    } catch (e) {
      setError(e instanceof TypeError ? '请使用 UTF-8 编码的文本文件' : e instanceof Error ? e.message : '读取失败')
    } finally { if (!request.current) setReading(false) }
  }
  const handlers = {
    onPaste(event: ClipboardEvent) {
      if (event.clipboardData.files.length) {event.preventDefault(); void attach(event.clipboardData.files)}
    },
    onDragOver(event: DragEvent) {if (event.dataTransfer.types.includes('Files')) event.preventDefault()},
    onDrop(event: DragEvent) {
      if (event.dataTransfer.files.length) {event.preventDefault(); void attach(event.dataTransfer.files)}
    },
  }
  const invalid = item?.mode === 'ocr' && (!item.text.trim() || new TextEncoder().encode(item.text).length > maxText)
  const payload = item && (item.mode === 'vision' ? {name:item.name, image:item.preview} : {name:item.name, text:item.text})
  return {item, payload, reading, locked, pending, invalid, error, clear, handlers, attach, recognize, setItem,
    editText(text: string) { if (item) {setItem({...item,text}); setError(''); resetError()} },
    useImage() { if (item) {setError(''); resetError(); setItem({...item,mode:'vision'})} },
  }
}

type Upload = ReturnType<typeof useAgentAttachment>
export function AttachmentButtons({upload}: {upload:Upload}) {
  const file = useRef<HTMLInputElement>(null)
  const image = useRef<HTMLInputElement>(null)
  return <div className="agent-pickers">
    {([[file,files,'上传文件',textHint,Paperclip],[image,images,'上传图片',imageHint,ImagePlus]] as const).map(([ref,accept,label,hint,Icon]) =>
      <button key={label} type="button" disabled={upload.locked} title={hint} aria-label={label} onClick={()=>ref.current?.click()}>
        <Icon size={16}/><span>{label}</span>
        <input hidden type="file" ref={ref} accept={accept} onClick={e=>e.stopPropagation()} onChange={e=>{
          void upload.attach(e.currentTarget.files)
          e.currentTarget.value=''
        }}/>
      </button>)}
  </div>
}

export function AttachmentPreview({upload}: {upload:Upload}) {
  const {item,reading,error,invalid,pending} = upload
  return <>
    {item && <div className="agent-file-preview">
      <div className="agent-file-summary">
        {item.preview ? <img src={item.preview} alt="待发送图片预览" /> : <FileText size={19}/>}
        <div><strong title={item.name}>{item.name}</strong><small>{item.mode==='ocr' ? '仅发送识别文字，可在下方修改' : item.preview ? '将发送原图，请使用支持图片的模型' : '文件内容将随消息发送给模型'}</small></div>
        <button type="button" className="icon-btn" disabled={pending} aria-label="移除附件" onClick={upload.clear}><X size={16}/></button>
      </div>
      {item.preview && !reading && <div className="agent-image-options">
        {item.mode==='ocr' && <textarea rows={3} aria-label="识别文字" placeholder="可手动补充截图文字" value={item.text} readOnly={pending} onChange={e=>upload.editText(e.target.value)}/>}
        <button type="button" disabled={pending} onClick={()=>item.mode==='ocr' ? upload.useImage() : item.text ? upload.setItem({...item,mode:'ocr'}) : void upload.recognize(item)}>{item.mode==='ocr' ? '改为发送原图' : '仅发送图片文字'}</button>
      </div>}
    </div>}
    {reading && <p className="agent-file-status" role="status"><LoaderCircle className="spin" size={14}/>正在读取附件…</p>}
    {!reading && (error || invalid) && <p className="agent-file-error" role="alert">{error || '请填写非空识别文字，最多 32 KB。'}</p>}
  </>
}
