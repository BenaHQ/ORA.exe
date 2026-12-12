import { useEffect, useMemo, useState } from 'react'
import { ExternalLink, Eye, File, FileText, FolderOpen, Image as ImageIcon, Mail, MessageSquare, Presentation, RefreshCw, Search, Sheet, AppWindow } from 'lucide-react'
import { api, fmtBytes, timeAgo } from './api'
import { useApp } from './store'
import { Loading } from './ui'
import { WorkspaceFileDialog } from './ActivityPanel'

const KINDS = [
  { id: '', label: 'Tutti', icon: File },
  { id: 'word', label: 'Word', icon: FileText },
  { id: 'excel', label: 'Excel', icon: Sheet },
  { id: 'powerpoint', label: 'PowerPoint', icon: Presentation },
  { id: 'pdf', label: 'PDF', icon: FileText },
  { id: 'email', label: 'Email', icon: Mail },
  { id: 'page', label: 'Pagine', icon: AppWindow },
  { id: 'image', label: 'Immagini', icon: ImageIcon },
]
const ICON = Object.fromEntries(KINDS.filter((k) => k.id).map((k) => [k.id, k.icon]))

/** Tutti i documenti creati o modificati nelle chat, come la libreria di ChatGPT e gli output di Cowork. */
export default function LibraryPage() {
  const { nav, toast } = useApp()
  const [kind, setKind] = useState('')
  const [query, setQuery] = useState('')
  const [items, setItems] = useState(null)
  const [reload, setReload] = useState(0)
  const [preview, setPreview] = useState(null)
  useEffect(() => {
    let active = true
    const params = new URLSearchParams()
    if (kind) params.set('kind', kind)
    api.get(`/api/library?${params}`).then((r) => { if (active) setItems(r) }).catch((e) => { if (active) { setItems([]); toast(e.message, 'error') } })
    return () => { active = false }
  }, [kind, reload, toast])
  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return (items || []).filter((i) => !needle || i.name.toLowerCase().includes(needle) || i.chat_title.toLowerCase().includes(needle)
      || (i.project_name || '').toLowerCase().includes(needle))
  }, [items, query])
  const open = (item) => api.post(`/api/chats/${item.chat_id}/workspace/open-file`, { path: item.path }).catch((e) => toast(e.message, 'error'))
  const reveal = (item) => api.post(`/api/chats/${item.chat_id}/workspace/reveal`, { path: item.path }).catch((e) => toast(e.message, 'error'))
  return (
    <div className="page"><div className="page-inner" style={{ maxWidth: 1000 }}>
      <div className="page-h1">Documenti creati</div>
      <p className="page-sub">Tutto quello che il modello ha prodotto nelle chat: documenti, fogli di calcolo, presentazioni, PDF e pagine.</p>
      <div className="row library-bar">
        <div className="task-tabs" style={{ justifyContent: 'flex-start', margin: 0 }}>
          {KINDS.map((k) => <button key={k.id} type="button" className={`task-tab ${kind === k.id ? 'on' : ''}`} onClick={() => setKind(k.id)}>
            <k.icon size={14} /> {k.label}</button>)}
        </div>
        <div className="grow" />
        <div className="library-search"><Search size={14} />
          <input className="input sm" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Cerca per nome o chat" aria-label="Cerca nei documenti" /></div>
        <button className="icon-btn" title="Aggiorna" aria-label="Aggiorna" onClick={() => setReload((n) => n + 1)}><RefreshCw size={15} /></button>
      </div>
      {items == null && <Loading />}
      {items && shown.length === 0 && <div className="card pad act-empty" style={{ marginTop: 12 }}>
        <File size={26} />
        <div>{items.length ? 'Nessun documento corrisponde alla ricerca.' : 'Quando chiedi al modello un documento, un foglio Excel o una presentazione, lo trovi qui.'}</div>
        {!items.length && <button className="btn sm primary" onClick={() => nav('/')}>Inizia un’attività</button>}
      </div>}
      {shown.length > 0 && <div className="library-grid">
        {shown.map((item) => {
          const Icon = ICON[item.kind] || File
          return (
            <div key={`${item.chat_id}:${item.path}`} className={`library-card kind-${item.kind}`}>
              <button type="button" className="library-main" onClick={() => setPreview(item)} title={`Anteprima di ${item.path}`}>
                <span className="library-icon"><Icon size={18} /></span>
                <span className="library-text">
                  <span className="library-name ellipsis">{item.name}</span>
                  <span className="tiny muted ellipsis">{item.project_name ? `${item.project_name} · ` : ''}{item.chat_title}</span>
                  <span className="tiny faint">{fmtBytes(item.size)} · {timeAgo(item.updated)}</span>
                </span>
              </button>
              <div className="library-actions">
                <button className="icon-btn sm" title="Anteprima" aria-label="Anteprima" onClick={() => setPreview(item)}><Eye size={14} /></button>
                <button className="icon-btn sm" title="Apri con l’app predefinita" aria-label="Apri con l’app predefinita" onClick={() => open(item)}><ExternalLink size={14} /></button>
                <button className="icon-btn sm" title="Mostra nella cartella" aria-label="Mostra nella cartella" onClick={() => reveal(item)}><FolderOpen size={14} /></button>
                <button className="icon-btn sm" title="Vai alla chat" aria-label="Vai alla chat" onClick={() => nav(`/c/${item.chat_id}`)}><MessageSquare size={14} /></button>
              </div>
            </div>
          )
        })}
      </div>}
      {preview && <WorkspaceFileDialog chatId={preview.chat_id} file={{ path: preview.path, name: preview.name }} onClose={() => setPreview(null)} />}
    </div></div>
  )
}
