import { useEffect, useState } from 'react'
import { ChevronDown, Code, FolderOpen, SquareTerminal } from 'lucide-react'
import { api } from './api'
import { useApp } from './store'
import { Popover } from './ui'

let cached = null
const ICONS = { explorer: FolderOpen, terminal: SquareTerminal }

/** Apre la cartella di lavoro della chat in Esplora file, in un editor o in un terminale. */
export default function OpenInMenu({ chatId, compact = false }) {
  const { toast } = useApp()
  const [open, setOpen] = useState(false)
  const [apps, setApps] = useState(cached)
  useEffect(() => {
    if (!open || cached) return
    api.get('/api/open-apps').then((items) => { cached = items; setApps(items) }).catch(() => setApps([{ id: 'explorer', name: 'Esplora file' }]))
  }, [open])
  const launch = async (app) => {
    setOpen(false)
    try { await api.post(`/api/chats/${chatId}/workspace/open`, { app }) } catch (e) { toast(e.message, 'error') }
  }
  if (!chatId) return null
  return (
    <div className="picker-anchor">
      {compact
        ? <button className={`icon-btn ${open ? 'on' : ''}`} title="Apri la cartella di lavoro in…" aria-label="Apri la cartella di lavoro in…"
            aria-expanded={open} onClick={() => setOpen(!open)}><Code size={17} /></button>
        : <button className="btn sm ghost" aria-expanded={open} onClick={() => setOpen(!open)}>Apri in <ChevronDown size={13} /></button>}
      <Popover open={open} onClose={() => setOpen(false)} className="open-in-menu">
        <div className="menu-head">Apri la cartella di lavoro</div>
        {!apps && <div className="tiny muted" style={{ padding: '6px 10px' }}>Cerco le applicazioni…</div>}
        {(apps || []).map((app) => {
          const Icon = ICONS[app.id] || Code
          return <button key={app.id} type="button" className="menu-item" onClick={() => launch(app.id)}><Icon size={15} className="muted" /> {app.name}</button>
        })}
      </Popover>
    </div>
  )
}
