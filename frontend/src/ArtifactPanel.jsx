import { useEffect, useRef, useState } from 'react'
import { AppWindow, Code, Copy, ExternalLink, Maximize2, Minimize2, RefreshCw, X } from 'lucide-react'
import { api } from './api'
import Markdown from './Markdown'
import { useApp } from './store'
import OfficePreview, { OFFICE_FILE, OfficeActions } from './OfficePreview'

export const PREVIEWABLE = /\.(html?|svg|md|markdown|docx|xlsx|xlsm|pptx|eml|ics)$/i

/** File visualizzabili (HTML, SVG, Markdown, Word, Excel, PowerPoint) creati o modificati dal modello in questa chat, dal più recente. */
/** Restituisce null finché la prima lettura non è arrivata. */
export function useArtifacts(chatId, tick) {
  const [state, setState] = useState({ chatId: null, items: null })
  useEffect(() => {
    let active = true
    if (!chatId) return undefined
    api.get(`/api/chats/${chatId}/changes`).then((changes) => {
      if (!active) return
      setState({ chatId, items: changes.filter((c) => c.kind !== 'deleted' && (!c.binary || OFFICE_FILE.test(c.path)) && PREVIEWABLE.test(c.path))
        .sort((a, b) => (b.updated || 0) - (a.updated || 0)).map((c) => ({ path: c.path, updated: c.updated })) })
    }).catch(() => { if (active) setState({ chatId, items: [] }) })
    return () => { active = false }
  }, [chatId, tick])
  return chatId && state.chatId === chatId ? state.items : null
}

function Frame({ path, text }) {
  if (/\.svg$/i.test(path)) {
    return <div className="artifact-svg"><img alt={path} src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(text)}`} /></div>
  }
  if (/\.(md|markdown)$/i.test(path)) return <div className="artifact-md"><Markdown text={text} /></div>
  // Senza allow-same-origin la pagina non può leggere Lumen né i suoi dati.
  return <iframe title={path} className="artifact-frame" sandbox="allow-scripts allow-forms allow-modals allow-popups" srcDoc={text} />
}

export default function ArtifactPanel({ chatId, items, selected, onSelect, tick, onClose }) {
  const { toast } = useApp()
  const [file, setFile] = useState(null)
  const [mode, setMode] = useState('preview')
  const [wide, setWide] = useState(false)
  const [reload, setReload] = useState(0)
  const path = selected || items[0]?.path
  const stamp = items.find((i) => i.path === path)?.updated
  const isOffice = Boolean(path) && OFFICE_FILE.test(path)
  const last = useRef('')
  useEffect(() => {
    if (!path || OFFICE_FILE.test(path)) return undefined
    let active = true
    api.get(`/api/chats/${chatId}/workspace/file?path=${encodeURIComponent(path)}`)
      .then((f) => { const key = `${path}\0${f.text ?? f.kind}`; if (active && key !== last.current) { last.current = key; setFile({ path, ...f }) } })
      .catch((e) => { if (active) setFile({ path, error: e.message }) })
    return () => { active = false }
  }, [chatId, path, stamp, tick, reload])
  const text = file?.path === path ? file.text : null
  const openOutside = () => {
    const type = /\.svg$/i.test(path) ? 'image/svg+xml' : /\.html?$/i.test(path) ? 'text/html' : 'text/plain'
    window.open(URL.createObjectURL(new Blob([text], { type })), '_blank', 'noopener')
  }
  return (
    <div className={`side-panel artifact-panel ${wide ? 'wide' : ''}`}>
      <div className="sp-head">
        <AppWindow size={15} className="muted" />
        <select className="input sm grow artifact-select" value={path || ''} aria-label="File da visualizzare" onChange={(e) => onSelect(e.target.value)}>
          {items.map((i) => <option key={i.path} value={i.path}>{i.path}</option>)}
        </select>
        {isOffice ? <OfficeActions chatId={chatId} path={path} compact /> : <><div className="seg sm">
          <button type="button" className={mode === 'preview' ? 'on' : ''} onClick={() => setMode('preview')} title="Anteprima"><AppWindow size={13} /></button>
          <button type="button" className={mode === 'code' ? 'on' : ''} onClick={() => setMode('code')} title="Codice"><Code size={13} /></button>
        </div>
        <button className="icon-btn sm" title="Ricarica" aria-label="Ricarica" onClick={() => { last.current = ''; setReload((n) => n + 1) }}><RefreshCw size={13} /></button>
        <button className="icon-btn sm" title="Copia il codice" aria-label="Copia il codice" disabled={text == null}
          onClick={() => navigator.clipboard.writeText(text).then(() => toast('Codice copiato'))}><Copy size={13} /></button>
        <button className="icon-btn sm" title="Apri in una nuova finestra" aria-label="Apri in una nuova finestra" disabled={text == null} onClick={openOutside}><ExternalLink size={13} /></button></>}
        <button className="icon-btn sm" title={wide ? 'Riduci' : 'Allarga'} aria-label={wide ? 'Riduci' : 'Allarga'} onClick={() => setWide((v) => !v)}>
          {wide ? <Minimize2 size={13} /> : <Maximize2 size={13} />}</button>
        <button className="icon-btn sm" aria-label="Chiudi anteprima" onClick={onClose}><X size={15} /></button>
      </div>
      <div className="artifact-body">
        {!path && <div className="act-empty"><AppWindow size={26} /><div>Quando il modello crea una pagina HTML, un SVG, un Markdown o un file Word, Excel o PowerPoint, lo vedi qui.</div></div>}
        {isOffice && <OfficePreview key={path} chatId={chatId} path={path} stamp={`${stamp}-${tick}-${reload}`} />}
        {path && !isOffice && file?.error && <div className="small" role="alert" style={{ color: 'var(--danger)', padding: 12 }}>{file.error}</div>}
        {path && !isOffice && text == null && !file?.error && <div className="tiny muted" style={{ padding: 12 }}>Caricamento…</div>}
        {!isOffice && text != null && (mode === 'code' ? <pre className="preview-code artifact-code">{text}</pre> : <Frame path={path} text={text} />)}
      </div>
    </div>
  )
}
