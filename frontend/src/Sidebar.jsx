import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import {
  Boxes, ChevronDown, ChevronLeft, ChevronRight, CircleHelp, Folder, FolderInput, FolderOpen, FolderPlus, GitBranch, Layers, ListFilter, LoaderCircle, Moon,
  MoreHorizontal, PanelLeft, Pencil, Pin, PinOff, Plus, Power, Search, Settings, SquarePen, Sun, Download, ShieldAlert, Trash2, Upload, X,
} from 'lucide-react'
import { useApp } from './store'
import { api, fmtBytes } from './api'
import { LogoMark, Modal, Field, Popover, ProviderIcon, ResizeHandle, Seg, Switch, uiZoom, useStoredSize } from './ui'
import { unloadModel } from './ModelPicker'
import BranchDialog from './BranchDialog'
import { ChatExportDialog, ChatImportDialog } from './ChatArchiveDialogs'
import FolderPermissions from './FolderPermissions'
import { forgetComposerDraft } from './composerDrafts'
import { AREAS, areaOf, lastPageOf } from './areas'
import { engineLabel } from './localModels'

export const NAV = AREAS.flatMap((area) => area.pages)

const TURN_STATUS = {
  running: { label: 'Turno in corso', icon: LoaderCircle },
  approval: { label: 'Approvazione richiesta', icon: ShieldAlert },
  input: { label: 'Risposta richiesta', icon: CircleHelp },
}

export function MobileSidebarToggle() {
  const { sidebarOpen, setSidebarOpen, chatActivity } = useApp()
  const needsAttention = Object.values(chatActivity).some(({ status }) => status !== 'running')
  return <button className="icon-btn mobile-sidebar-toggle" aria-label={sidebarOpen ? 'Chiudi barra laterale' : 'Apri barra laterale'}
    aria-description={needsAttention ? 'Una chat richiede il tuo intervento' : undefined}
    aria-controls="app-sidebar" aria-expanded={sidebarOpen} onClick={() => setSidebarOpen(!sidebarOpen)}>
    <PanelLeft size={17} />
    {needsAttention && <span className="chat-attention-dot" aria-hidden="true" />}
  </button>
}

export function ProjectModal({ project, onClose }) {
  const { refreshProjects, toast, nav } = useApp()
  const [form, setForm] = useState({ name: project?.name || '', instructions: project?.instructions || '',
    folder: project?.folder || '', color: project?.color || '#17b88b', skill_slugs: project?.skill_slugs ?? null,
    folder_policy: project?.folder_policy ?? null, mcp_servers: project?.mcp_servers ?? null,
    instructions_file: project?.instructions_file ?? null })
  const [skillCatalog, setSkillCatalog] = useState([])
  const [mcpCatalog, setMcpCatalog] = useState(null)
  const [mcpError, setMcpError] = useState(false)
  useEffect(() => {
    api.get('/api/skills').then((r) => setSkillCatalog(r.skills || [])).catch((e) => toast(e.message, 'error'))
    api.get('/api/mcp/servers').then(setMcpCatalog).catch(() => setMcpError(true))
  }, [toast])
  const listedMcp = new Set((mcpCatalog || []).map((server) => server.name))
  const mcpChoices = [...(mcpCatalog || []), ...(form.mcp_servers || [])
    .filter((name) => !listedMcp.has(name)).map((name) => ({ name, status: 'missing' }))]
  const save = async () => {
    try {
      if (project) await api.put(`/api/projects/${project.id}`, form)
      else { const p = await api.post('/api/projects', form); nav(`/p/${p.id}`) }
      refreshProjects(); onClose()
    } catch (e) { toast(e.message, 'error') }
  }
  return (
    <Modal title={project ? 'Modifica progetto' : 'Nuovo progetto'} className="modal-fixed-actions" onClose={onClose}
      footer={<><button className="btn" onClick={onClose}>Annulla</button>
        <button className="btn primary" disabled={!form.name.trim() || form.folder_policy?.rules.some((r) => !r.path.trim())}
          onClick={save}>Salva</button></>}>
      <Field label="Nome">
        <input className="input" autoFocus aria-label="Nome del progetto" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })}
          placeholder="Es. Tesi di laurea" />
      </Field>
      <Field label="Istruzioni del progetto" hint="Valgono per tutte le chat del progetto, con qualsiasi modello.">
        <textarea className="textarea" rows={5} value={form.instructions}
          onChange={(e) => setForm({ ...form, instructions: e.target.value })}
          placeholder="Contesto, tono, formato delle risposte…" />
      </Field>
      <Field label="Cartella di lavoro (facoltativa)" hint="Se lasci il campo vuoto, Lumen crea una cartella per il progetto.">
        <input className="input mono" aria-label="Cartella di lavoro" value={form.folder} onChange={(e) => setForm({ ...form, folder: e.target.value })}
          placeholder="C:\Users\…\Documenti\Progetto" />
      </Field>
      <label className="col">File di istruzioni
        <select className="input" value={form.instructions_file ?? ''}
          onChange={(e) => setForm({ ...form, instructions_file: e.target.value || null })}>
          <option value="">Nessun file</option>
          <option value="AGENTS.md">AGENTS.md</option>
          <option value="CLAUDE.md">CLAUDE.md</option>
        </select>
      </label>
      {form.instructions_file && <p className="small muted">A ogni turno il modello riceve il file dalla radice della cartella, se leggibile e in UTF-8 (fino a 16 KiB).</p>}
      <FolderPermissions policy={form.folder_policy} onChange={(policy) => setForm({ ...form, folder_policy: policy })} />
      <label className="col">Skill del progetto
        <select className="input" value={form.skill_slugs === null ? 'all' : 'custom'}
          onChange={(e) => setForm({ ...form, skill_slugs: e.target.value === 'all' ? null : [] })}>
          <option value="all">Tutte le skill abilitate</option>
          <option value="custom">Solo le skill selezionate</option>
        </select>
      </label>
      {form.skill_slugs !== null && <div className="col" style={{ maxHeight: 160, overflowY: 'auto' }}>
        {!skillCatalog.length && <div className="tiny muted">Nessuna skill nel catalogo.</div>}
        {skillCatalog.map((skill) => (
          <label className="row" key={skill.slug}>
            <input type="checkbox" checked={form.skill_slugs.includes(skill.slug)}
              onChange={(e) => setForm({ ...form, skill_slugs: e.target.checked
                ? [...form.skill_slugs, skill.slug] : form.skill_slugs.filter((slug) => slug !== skill.slug) })} />
            {skill.name}{!skill.enabled && <span className="tiny muted">Disattivata nel catalogo</span>}
          </label>
        ))}
      </div>}
      <label className="col">Server MCP del progetto
        <select className="input" disabled={Boolean(form.folder_policy)} value={form.mcp_servers === null ? 'all' : 'custom'}
          onChange={(e) => setForm({ ...form, mcp_servers: e.target.value === 'all' ? null : [] })}>
          <option value="all">Tutti i server abilitati</option>
          <option value="custom">Solo i server selezionati</option>
        </select>
      </label>
      {form.folder_policy && <div className="tiny muted">I permessi cartella sospendono l’accesso ai server MCP.</div>}
      {!form.folder_policy && form.mcp_servers !== null && <div className="col" style={{ maxHeight: 160, overflowY: 'auto' }}>
        {mcpError && <div className="tiny muted" role="status">Elenco dei server non disponibile.</div>}
        {!mcpError && !mcpChoices.length && <div className="tiny muted">
          {mcpCatalog === null ? 'Caricamento dei server…' : 'Nessun server configurato.'}
        </div>}
        {mcpChoices.map(({ name, status }) => (
          <label className="row" key={name} style={{ overflowWrap: 'anywhere' }}>
            <input type="checkbox" checked={form.mcp_servers.includes(name)}
              onChange={(e) => setForm({ ...form, mcp_servers: e.target.checked
                ? [...form.mcp_servers, name] : form.mcp_servers.filter((server) => server !== name) })} />
            <span style={{ minWidth: 0 }}>{name}</span>
            {status === 'disabled' && <span className="tiny muted">Disattivato</span>}
            {status === 'missing' && <span className="tiny muted">Server non in elenco</span>}
          </label>
        ))}
        {mcpChoices.length > 0 && !form.mcp_servers.length && <span className="tiny muted">Nessun server autorizzato.</span>}
      </div>}
      <Field label="Colore">
        <div className="row">
          {['#17b88b', '#60a5fa', '#a78bfa', '#f472b6', '#fbbf24', '#f97316', '#ef5b52'].map((c) => (
            <button key={c} className="icon-btn sm" style={{ background: c, outline: form.color === c ? '2px solid var(--fg)' : 'none', outlineOffset: 2 }}
              onClick={() => setForm({ ...form, color: c })} />
          ))}
        </div>
      </Field>
    </Modal>
  )
}

const DAY = 86400
function dateGroup(t) {
  const now = new Date()
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000
  if (t >= today) return 'Oggi'
  if (t >= today - DAY) return 'Ieri'
  if (t >= today - 7 * DAY) return 'Ultimi 7 giorni'
  if (t >= today - 30 * DAY) return 'Ultimi 30 giorni'
  return 'Più vecchie'
}

const norm = (text) => (text || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '')

function readJson(key, fallback) {
  try { const v = localStorage.getItem(key); return v ? { ...fallback, ...JSON.parse(v) } : fallback } catch { return fallback }
}
function writeJson(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)) } catch { /* archivio del browser non disponibile */ }
}

/* ------------------------------------------------------------------ sezioni della barra laterale */
// Le sezioni (e le chat che contengono) stanno nelle impostazioni del backend: valgono in Chrome e nella shell desktop.
const SectionsCtx = createContext(null)
const useSections = () => useContext(SectionsCtx)

function useSidebarSections() {
  const { toast } = useApp()
  const [sections, setSections] = useState([])
  useEffect(() => {
    api.get('/api/settings').then((s) => setSections(Array.isArray(s.sidebar?.sections) ? s.sidebar.sections : [])).catch(() => {})
  }, [])
  const save = useCallback((update) => setSections((previous) => {
    const next = update(previous)
    api.put('/api/settings', { sidebar: { sections: next } }).catch((e) => toast(e.message, 'error'))
    return next
  }), [toast])
  const create = useCallback((name, chatId) => {
    const id = crypto.randomUUID().slice(0, 8)
    save((list) => [...list.map((sec) => ({ ...sec, chats: sec.chats.filter((c) => c !== chatId) })),
      { id, name: name.trim(), chats: chatId ? [chatId] : [] }])
    return id
  }, [save])
  const rename = useCallback((id, name) => save((list) => list.map((sec) => sec.id === id ? { ...sec, name: name.trim() } : sec)), [save])
  const remove = useCallback((id) => save((list) => list.filter((sec) => sec.id !== id)), [save])
  const move = useCallback((chatId, sectionId) => save((list) => list.map((sec) => {
    const chats = sec.chats.filter((c) => c !== chatId)
    return { ...sec, chats: sec.id === sectionId ? [chatId, ...chats] : chats }
  })), [save])
  const sectionOf = useCallback((chatId) => sections.find((sec) => sec.chats.includes(chatId))?.id || null, [sections])
  return useMemo(() => ({ sections, create, rename, remove, move, sectionOf }), [sections, create, rename, remove, move, sectionOf])
}

/** Gruppi aperti o chiusi, ricordati tra le sessioni. */
function useCollapsed() {
  const [closed, setClosed] = useState(() => readJson('lumen-sb-collapsed', {}))
  const toggle = useCallback((key) => setClosed((c) => {
    const next = { ...c, [key]: !c[key] }
    writeJson('lumen-sb-collapsed', next)
    return next
  }), [])
  return [closed, toggle]
}

function SectionPrompt({ title, initial = '', onSave, onClose }) {
  const [name, setName] = useState(initial)
  const ok = () => { if (name.trim()) { onSave(name); onClose() } }
  return (
    <Modal title={title} onClose={onClose} footer={<>
      <button className="btn" onClick={onClose}>Annulla</button>
      <button className="btn primary" disabled={!name.trim()} onClick={ok}>Salva</button></>}>
      <input className="input" autoFocus value={name} placeholder="Es. Lavoro, Università, Idee" aria-label="Nome della sezione"
        onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') ok() }} />
    </Modal>
  )
}

function ChatMenu({ chat, pos, onClose, onRename, onBranch, onArchive, onNewSection, busy }) {
  const { projects, refreshChats, refreshProjects, route, nav, toast } = useApp()
  const sec = useSections()
  const [sub, setSub] = useState(null)
  const current = sec.sectionOf(chat.id)
  const put = async (body, msg) => {
    onClose()
    try { await api.put(`/api/chats/${chat.id}`, body); refreshChats(); refreshProjects(); if (msg) toast(msg) } catch (e) { toast(e.message, 'error') }
  }
  const del = async () => {
    onClose()
    if (!confirm(`Eliminare "${chat.title || 'Nuova chat'}"? Verranno rimossi i messaggi e la bozza di questa chat.`)) return
    try { await api.del(`/api/chats/${chat.id}`) }
    catch (e) { toast(e.message, 'error'); return }
    refreshChats(); refreshProjects()
    if (route.id === chat.id) nav('/')
    forgetComposerDraft(chat.id).catch(() => toast('Rimozione della bozza dal browser non riuscita.', 'error'))
    toast('Chat eliminata')
  }
  return (
    <Popover open onClose={onClose} className="chat-menu" style={{ position: 'fixed', top: pos.y, left: pos.x, width: 220 }}>
      {!sub ? <>
        <button className="menu-item" onClick={() => put({ pinned: !chat.pinned }, chat.pinned ? 'Chat rimossa dalle fissate' : 'Chat fissata')}>
          {chat.pinned ? <PinOff size={15} /> : <Pin size={15} />} {chat.pinned ? 'Rimuovi dalle fissate' : 'Fissa in alto'}</button>
        <button className="menu-item" onClick={() => { onClose(); onRename() }}><Pencil size={15} /> Rinomina</button>
        <button className="menu-item" disabled={busy} onClick={() => { onClose(); onBranch() }}><GitBranch size={15} /> Crea ramo</button>
        <button className="menu-item" onClick={() => { onClose(); onArchive() }}><Download size={15} /> Esporta chat</button>
        <button className="menu-item" onClick={() => setSub('section')}><Layers size={15} /> Sposta in una sezione <ChevronRight size={14} className="faint" style={{ marginLeft: 'auto' }} /></button>
        <button className="menu-item" onClick={() => setSub('project')}><FolderInput size={15} /> Sposta in un progetto <ChevronRight size={14} className="faint" style={{ marginLeft: 'auto' }} /></button>
        <div className="menu-sep" />
        <button className="menu-item danger" onClick={del}><Trash2 size={15} /> Elimina</button>
      </> : sub === 'section' ? <>
        <button className="menu-item muted" onClick={() => setSub(null)}><ChevronLeft size={15} /> Indietro</button>
        <div className="menu-sep" />
        {current && <button className="menu-item" onClick={() => { onClose(); sec.move(chat.id, null) }}><X size={15} /> Nessuna sezione</button>}
        {sec.sections.filter((s) => s.id !== current).map((s) => (
          <button key={s.id} className="menu-item" onClick={() => { onClose(); sec.move(chat.id, s.id); toast(`Spostata in ${s.name}`) }}>
            <Layers size={15} /> <span className="ellipsis">{s.name}</span></button>
        ))}
        <button className="menu-item" onClick={() => { onClose(); onNewSection(chat.id) }}><FolderPlus size={15} /> Nuova sezione…</button>
      </> : <>
        <button className="menu-item muted" onClick={() => setSub(null)}><ChevronLeft size={15} /> Indietro</button>
        <div className="menu-sep" />
        {chat.project_id && <button className="menu-item" onClick={() => put({ project_id: null }, 'Chat tolta dal progetto')}><X size={15} /> Nessun progetto</button>}
        {projects.filter((p) => p.id !== chat.project_id).map((p) => (
          <button key={p.id} className="menu-item" onClick={() => put({ project_id: p.id }, `Spostata in ${p.name}`)}>
            <Folder size={15} style={{ color: p.color }} /> <span className="ellipsis">{p.name}</span></button>
        ))}
        {projects.length === 0 && <div className="tiny muted" style={{ padding: '4px 10px 8px' }}>Nessun progetto. Creane uno con + nella barra.</div>}
      </>}
    </Popover>
  )
}

function ChatRow({ c, indent }) {
  const { route, nav, chatActivity, refreshChats, toast } = useApp()
  const sec = useSections()
  const [menu, setMenu] = useState(null)
  const [editing, setEditing] = useState(false)
  const [branching, setBranching] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [title, setTitle] = useState('')
  const status = chatActivity[c.id]?.status
  const busy = Boolean(status)
  const save = async () => {
    setEditing(false)
    const t = title.trim()
    if (!t || t === c.title) return
    try { await api.put(`/api/chats/${c.id}`, { title: t }); refreshChats() } catch (e) { toast(e.message, 'error') }
  }
  const openMenu = (e) => {
    e.preventDefault(); e.stopPropagation()
    const z = uiZoom(), r = e.currentTarget.getBoundingClientRect()
    setMenu({ x: Math.min(r.left / z, window.innerWidth / z - 230), y: Math.min(r.bottom / z + 4, window.innerHeight / z - 290) })
  }
  return (
    <>
      <div role="button" tabIndex={0} draggable={!editing}
        className={`nav-item chat-item ${indent ? 'indent' : ''} ${route.page === 'c' && route.id === c.id ? 'active' : ''} ${menu ? 'menu-open' : ''}`}
        onClick={() => !editing && nav(`/c/${c.id}`)} onContextMenu={openMenu} title={c.title}
        onDragStart={(e) => { e.dataTransfer.setData('text/lumen-chat', c.id); e.dataTransfer.effectAllowed = 'move' }}
        onKeyDown={(e) => {
          if (!editing && e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) {
            e.preventDefault()
            nav(`/c/${c.id}`)
          }
        }}>
        {busy && <TurnStatusIcon status={status} />}
        {editing
          ? <input className="chat-rename" autoFocus value={title} onChange={(e) => setTitle(e.target.value)} onClick={(e) => e.stopPropagation()}
              onBlur={save} onKeyDown={(e) => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEditing(false) }} />
          : <span className="grow">{c.title || 'Nuova chat'}</span>}
        {!editing && <span className="row-actions">
          <span className="icon-btn sm" role="button" aria-label="Altre azioni" onClick={openMenu}><MoreHorizontal size={14} /></span>
        </span>}
      </div>
      {menu && <ChatMenu chat={c} pos={menu} onClose={() => setMenu(null)} busy={busy} onBranch={() => setBranching(true)}
        onArchive={() => setExporting(true)} onNewSection={sec.ask}
        onRename={() => { setTitle(c.title || ''); setEditing(true) }} />}
      {branching && <BranchDialog chat={c} onClose={() => setBranching(false)} />}
      {exporting && <ChatExportDialog chatId={c.id} onClose={() => setExporting(false)} />}
    </>
  )
}

function ProjectRow({ p, chats, onEdit }) {
  const { route, nav } = useApp()
  const activeInside = chats.some((c) => c.id === route.id)
  const [open, setOpen] = useState(activeInside)
  const isOpen = open || activeInside
  const here = route.page === 'p' && route.id === p.id
  return (
    <>
      <div role="button" tabIndex={0} className={`nav-item ${here ? 'active' : ''}`} onClick={() => nav(`/p/${p.id}`)}>
        <span className="tree-toggle" onClick={(e) => { e.stopPropagation(); setOpen(!isOpen) }}>
          {isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}</span>
        {isOpen ? <FolderOpen size={16} style={{ color: p.color }} /> : <Folder size={16} style={{ color: p.color }} />}
        <span className="grow">{p.name}</span>
        <span className="count">{chats.length || ''}</span>
        <span className="row-actions"><span className="icon-btn sm" role="button" aria-label="Modifica progetto" data-tip="Modifica progetto"
          onClick={(e) => { e.stopPropagation(); onEdit(p) }}><Pencil size={13} /></span></span>
      </div>
      {isOpen && chats.slice(0, 6).map((c) => <ChatRow key={c.id} c={c} indent />)}
      {isOpen && chats.length > 6 && <button className="nav-item chat-item indent tiny muted" onClick={() => nav(`/p/${p.id}`)}>Mostra tutte ({chats.length})</button>}
      {isOpen && chats.length === 0 && <div className="tiny faint" style={{ padding: '2px 10px 4px 32px' }}>Nessuna chat</div>}
    </>
  )
}

function TurnStatusIcon({ status, decorative = false }) {
  const { label, icon: Icon } = TURN_STATUS[status]
  return <span className={`turn-status-icon ${status === 'running' ? 'is-running' : 'needs-attention'}`}
    role={decorative ? undefined : 'img'} aria-label={decorative ? undefined : label} aria-hidden={decorative || undefined} title={decorative ? undefined : label}>
    <Icon size={15} className={status === 'running' ? 'spin' : undefined} aria-hidden="true" />
  </span>
}

/** Intestazione di un gruppo della barra laterale: un clic lo apre o lo chiude; può ricevere chat trascinate. */
function GroupHead({ label, count, closed, onToggle, actions, onDropChat }) {
  const [over, setOver] = useState(false)
  const drop = onDropChat ? {
    onDragOver: (e) => { if (e.dataTransfer.types.includes('text/lumen-chat')) { e.preventDefault(); setOver(true) } },
    onDragLeave: () => setOver(false),
    onDrop: (e) => { e.preventDefault(); setOver(false); const id = e.dataTransfer.getData('text/lumen-chat'); if (id) onDropChat(id) },
  } : {}
  return (
    <div className={`sb-group-head ${over ? 'drop' : ''}`} {...drop}>
      <button className="sb-group-toggle" aria-expanded={!closed} onClick={onToggle}>
        <ChevronRight size={12} className={`sb-chevron ${closed ? '' : 'open'}`} />
        <span className="ellipsis">{label}</span>
        {count > 0 && closed && <span className="sb-group-count">{count}</span>}
      </button>
      {actions && <span className="sb-group-actions">{actions}</span>}
    </div>
  )
}

const VIEW_DEFAULT = { group: 'date', query: '', running: false, projects: false }

function ChatViewMenu({ view, setView, pos, onClose, onNewSection, onImport }) {
  return (
    <Popover open onClose={onClose} className="sb-view-menu" style={{ position: 'fixed', top: pos.y, left: pos.x, width: 252, padding: 8 }}>
      <div className="sb-filter-field">
        <Search size={13} className="faint" />
        <input autoFocus value={view.query} placeholder="Filtra per titolo" aria-label="Filtra le chat per titolo"
          onChange={(e) => setView({ query: e.target.value })} />
        {view.query && <button className="icon-btn sm" aria-label="Cancella filtro" onClick={() => setView({ query: '' })}><X size={12} /></button>}
      </div>
      <div className="menu-head">Raggruppa per</div>
      <div style={{ padding: '2px 4px 6px' }}>
        <Seg value={view.group} onChange={(group) => setView({ group })}
          options={[{ value: 'date', label: 'Data' }, { value: 'sections', label: 'Sezioni' }]} />
      </div>
      <div className="menu-head">Mostra</div>
      <div className="menu-item" role="presentation">
        <span className="grow">Solo chat in corso</span>
        <Switch on={view.running} onChange={(running) => setView({ running })} />
      </div>
      <div className="menu-item" role="presentation">
        <span className="grow">Anche le chat dei progetti</span>
        <Switch on={view.projects} onChange={(projects) => setView({ projects })} />
      </div>
      <div className="menu-sep" />
      <button className="menu-item" onClick={() => { onClose(); onNewSection() }}><FolderPlus size={15} /> Nuova sezione</button>
      <button className="menu-item" onClick={() => { onClose(); onImport() }}><Upload size={15} /> Importa chat</button>
      {(view.query || view.running || view.projects) && <>
        <div className="menu-sep" />
        <button className="menu-item muted" onClick={() => setView({ query: '', running: false, projects: false })}><X size={15} /> Rimuovi i filtri</button>
      </>}
    </Popover>
  )
}

const STATUS = {
  ready: { label: 'Pronto', cls: 'green' },
  starting: { label: 'In caricamento', cls: 'yellow' },
  error: { label: 'Errore', cls: 'red' },
}

/** Barra d'uso della memoria con la scritta dentro. */
function HwBar({ label, used, total }) {
  const pct = total ? Math.min(100, (used / total) * 100) : 0
  return <span className={`hw-bar ${pct > 90 ? 'danger' : pct > 75 ? 'warn' : ''}`}>
    <i style={{ width: `${pct}%` }} />
    <span className="hw-bar-text"><b>{label}</b><span>{fmtBytes(used)} / {fmtBytes(total)}</span></span>
  </span>
}

function EngineCard({ collapsed, gpu }) {
  const app = useApp()
  const { engine, system, nav } = app
  const active = Boolean(engine.status && engine.status !== 'idle')
  const st = STATUS[engine.status] || { label: 'Nessun modello', cls: 'gray' }
  const open = () => nav(active && engine.model_id ? `/engine/${engine.model_id}` : '/engine')
  const unload = (e) => { e.stopPropagation(); if (active) unloadModel(app) }
  if (collapsed) {
    return <button className="nav-item sb-engine-mini" data-tip={active ? engine.model_name : 'Nessun modello caricato'} data-tip-side="right"
      aria-label="Modelli ed engine" onClick={open}>
      <span className={`dot ${st.cls}`} />
    </button>
  }
  return (
    <div className="sb-engine">
      <button className="sb-engine-open" onClick={open} data-tip="Libreria modelli, engine e tuning">
        {active ? <ProviderIcon id={engine.engine} size={24} /> : <span className="sb-engine-empty"><Boxes size={14} /></span>}
        <span className="grow sb-engine-text">
          <span className="ellipsis sb-engine-name">{active ? engine.model_name : 'Nessun modello caricato'}</span>
          <span className="tiny muted ellipsis">{active ? [engineLabel(engine.engine), engine.n_ctx && `ctx ${Math.round(engine.n_ctx / 1024)}k`].filter(Boolean).join(' · ') : 'Modelli ed engine'}</span>
        </span>
      </button>
      <button className={`sb-engine-dot ${st.cls}`} disabled={!active} onClick={unload}
        aria-label={active ? `${st.label}. Scarica il modello` : 'Nessun modello caricato'}
        data-tip={active ? (engine.status === 'starting' ? 'Annulla il caricamento' : 'Scarica il modello') : 'Nessun modello caricato'}>
        <span className={`dot ${st.cls}`} /><Power size={13} className="sb-engine-unload" />
      </button>
      {(gpu || system?.ram_total) ? <button className="sb-engine-hw" tabIndex={-1} onClick={open}>
        {gpu && <HwBar label="VRAM" used={gpu.vram_used} total={gpu.vram_total} />}
        {system?.ram_total ? <HwBar label="RAM" used={system.ram_used} total={system.ram_total} /> : null}
      </button> : null}
    </div>
  )
}

export default function Sidebar() {
  const { route, nav, chats, projects, system, theme, setTheme, sidebarOpen, setSidebarOpen, loaded, setPalette, chatActivity, toast } = useApp()
  const [projModal, setProjModal] = useState(null)
  const [importing, setImporting] = useState(false)
  const [viewMenu, setViewMenu] = useState(null)
  const [naming, setNaming] = useState(null)
  const [view, setViewState] = useState(() => ({ ...readJson('lumen-sb-view', VIEW_DEFAULT), query: '' }))
  const setView = (patch) => setViewState((v) => { const next = { ...v, ...patch }; writeJson('lumen-sb-view', { ...next, query: '' }); return next })
  const [closed, toggle] = useCollapsed()
  const sections = useSidebarSections()
  const sec = useMemo(() => ({ ...sections, ask: (chatId) => setNaming({ chatId }) }), [sections])
  const [width, setWidth] = useStoredSize('lumen-sidebar-w')
  const collapsed = !sidebarOpen
  const currentArea = areaOf(route.page)
  const gpu = system?.gpus?.[0]

  const q = norm(view.query.trim())
  const visible = (c) => (!q || norm(c.title || 'Nuova chat').includes(q)) && (!view.running || chatActivity[c.id])
  const pinned = chats.filter((c) => c.pinned && visible(c))
  const loose = chats.filter((c) => !c.pinned && (view.projects || !c.project_id) && visible(c))
  const filtering = Boolean(q || view.running || view.projects)
  let groups
  if (view.group === 'sections') {
    const assigned = new Set()
    groups = sec.sections.map((s) => {
      const items = loose.filter((c) => s.chats.includes(c.id))
      items.forEach((c) => assigned.add(c.id))
      return { key: `sec:${s.id}`, label: s.name, section: s, items }
    })
    groups.push({ key: 'sec:', label: sec.sections.length ? 'Altre chat' : 'Chat', items: loose.filter((c) => !assigned.has(c.id)) })
  } else {
    groups = []
    for (const c of loose) {
      const g = dateGroup(c.updated)
      if (groups.at(-1)?.label !== g) groups.push({ key: `date:${g}`, label: g, items: [] })
      groups.at(-1).items.push(c)
    }
  }
  const sectionActions = (s) => <>
    <button className="icon-btn sm" data-tip="Rinomina sezione" aria-label="Rinomina sezione" onClick={() => setNaming({ id: s.id, name: s.name })}><Pencil size={12} /></button>
    <button className="icon-btn sm" data-tip="Elimina sezione (le chat restano)" aria-label="Elimina sezione" onClick={() => {
      if (confirm(`Eliminare la sezione "${s.name}"? Le chat non vengono eliminate.`)) sec.remove(s.id)
    }}><Trash2 size={12} /></button>
  </>

  return (
    <SectionsCtx.Provider value={sec}>
    <aside id="app-sidebar" className={`sidebar ${collapsed ? 'collapsed' : ''}`} style={!collapsed && width ? { width } : undefined}>
      <div className="sb-head">
        {!collapsed && <div className="logo grow" onClick={() => nav('/')} style={{ cursor: 'pointer' }}>
          <LogoMark /> Lumen <small>Studio</small></div>}
        <button className="icon-btn" data-tip={collapsed ? 'Espandi barra laterale' : 'Comprimi barra laterale'} data-tip-side={collapsed ? 'right' : 'bottom'}
          aria-label={collapsed ? 'Espandi barra laterale' : 'Comprimi barra laterale'} onClick={() => setSidebarOpen(!sidebarOpen)}><PanelLeft size={18} /></button>
      </div>

      <div className="sb-section">
        {collapsed
          ? <>
            <button className="nav-item" data-tip="Nuova chat" data-tip-side="right" aria-label="Nuova chat" onClick={() => nav('/')}><SquarePen size={17} /></button>
            <button className="nav-item" data-tip="Cerca (Ctrl K)" data-tip-side="right" aria-label="Cerca" onClick={() => setPalette(true)}><Search size={17} /></button>
          </>
          : <div className="row" style={{ gap: 6 }}>
            <button className="new-chat grow" onClick={() => nav('/')}><SquarePen size={16} /> Nuova chat</button>
            <button className="sb-square-btn" data-tip="Cerca nelle chat (Ctrl K)" aria-label="Cerca nelle chat" onClick={() => setPalette(true)}><Search size={17} /></button>
          </div>}
      </div>

      <div className="sb-scroll hide-collapsed">
        {pinned.length > 0 && <div className="sb-section sb-group">
          <GroupHead label="Fissate" count={pinned.length} closed={closed.pinned} onToggle={() => toggle('pinned')} />
          {!closed.pinned && pinned.map((c) => <ChatRow key={c.id} c={c} />)}
        </div>}
        {!filtering && <div className="sb-section sb-group">
          <GroupHead label="Progetti" count={projects.length} closed={closed.projects} onToggle={() => toggle('projects')}
            actions={<button className="icon-btn sm" data-tip="Nuovo progetto" aria-label="Nuovo progetto" onClick={() => setProjModal('new')}><Plus size={14} /></button>} />
          {!closed.projects && <>
            {loaded.projects && projects.length === 0 && <button className="nav-item muted small" onClick={() => setProjModal('new')}>
              <Folder size={15} /> Crea il primo progetto</button>}
            {projects.map((p) => <ProjectRow key={p.id} p={p} chats={chats.filter((c) => c.project_id === p.id && !c.pinned)} onEdit={setProjModal} />)}
          </>}
        </div>}

        <div className="sb-chats-head">
          <span className="sb-chats-title">{view.group === 'sections' ? 'Sezioni' : 'Chat'}</span>
          {filtering && <span className="sb-filter-chip">
            <span className="ellipsis">{[q && `«${view.query.trim()}»`, view.running && 'in corso', view.projects && 'con progetti'].filter(Boolean).join(' · ')}</span>
            <button aria-label="Rimuovi i filtri" data-tip="Rimuovi i filtri" onClick={() => setView({ query: '', running: false, projects: false })}><X size={11} /></button>
          </span>}
          <span className="grow" />
          <button className="icon-btn sm" data-tip="Nuova sezione" aria-label="Nuova sezione" onClick={() => setNaming({})}><FolderPlus size={14} /></button>
          <div style={{ position: 'relative' }}>
            <button className={`icon-btn sm ${filtering || viewMenu ? 'on' : ''}`} data-tip="Filtra e raggruppa" aria-label="Filtra e raggruppa le chat"
              aria-expanded={Boolean(viewMenu)} onClick={(e) => {
                const z = uiZoom(), r = e.currentTarget.getBoundingClientRect()
                setViewMenu(viewMenu ? null : { x: Math.max(8, Math.min(r.right / z - 252, window.innerWidth / z - 260)), y: Math.min(r.bottom / z + 6, window.innerHeight / z - 380) })
              }}><ListFilter size={14} /></button>
            {viewMenu && <ChatViewMenu view={view} setView={setView} pos={viewMenu} onClose={() => setViewMenu(null)}
              onNewSection={() => setNaming({})} onImport={() => setImporting(true)} />}
          </div>
        </div>
        {!loaded.chats && <div className="sb-section">
          {[70, 55, 80, 62].map((w, i) => <div key={i} className="skeleton" style={{ width: `${w}%`, height: 12, margin: '9px 10px' }} />)}</div>}
        {loaded.chats && !loose.length && !(view.group === 'sections' && sec.sections.length) && <div className="tiny faint" style={{ padding: '2px 20px' }}>
          {filtering ? 'Nessuna chat corrisponde ai filtri' : 'Nessuna chat'}</div>}
        {loaded.chats && groups.filter((g) => g.items.length > 0 || g.section).map((g) => (
          <div key={g.key} className="sb-section sb-group">
            <GroupHead label={g.label} count={g.items.length} closed={closed[g.key]} onToggle={() => toggle(g.key)}
              actions={g.section ? sectionActions(g.section) : null}
              onDropChat={view.group === 'sections' ? (id) => sec.move(id, g.section?.id || null) : undefined} />
            {!closed[g.key] && g.items.map((c) => <ChatRow key={c.id} c={c} />)}
            {!closed[g.key] && g.section && !g.items.length && <div className="tiny faint sb-drop-hint">
              {filtering ? 'Nessuna chat corrisponde ai filtri' : 'Trascina qui le chat'}</div>}
          </div>
        ))}
      </div>
      {collapsed && <div style={{ flex: 1 }} />}

      <nav className="sb-section sb-studio" aria-label="Studio">
        {AREAS.filter((area) => !area.hidden).map((area) => (
          <button key={area.id} data-tip={collapsed ? area.label : undefined} data-tip-side="right" aria-label={area.label}
            aria-current={currentArea?.id === area.id ? 'page' : undefined}
            className={`nav-item ${currentArea?.id === area.id ? 'active' : ''}`} onClick={() => nav(`/${lastPageOf(area)}`)}>
            <area.icon size={17} /><span className="grow hide-collapsed">{area.label}</span>
          </button>
        ))}
        <div className={collapsed ? 'col' : 'row'} style={{ gap: 2 }}>
          <button className={`nav-item ${route.page === 'settings' || route.page === 'appearance' ? 'active' : ''}`} style={{ flex: collapsed ? undefined : 1 }}
            data-tip={collapsed ? 'Impostazioni' : undefined} data-tip-side="right" aria-label="Impostazioni" onClick={() => nav('/settings')}>
            <Settings size={17} /><span className="grow hide-collapsed">Impostazioni</span>
          </button>
          <button className="icon-btn" data-tip={theme === 'dark' ? 'Tema chiaro' : 'Tema scuro'} aria-label="Cambia tema"
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
            {theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}
          </button>
        </div>
      </nav>

      <EngineCard collapsed={collapsed} gpu={gpu} />
      {!collapsed && <ResizeHandle edge="right" label="Ridimensiona la barra laterale" min={220} max={460}
        getSize={() => document.getElementById('app-sidebar')?.getBoundingClientRect().width || 268}
        onResize={setWidth} onReset={() => setWidth(null)} />}
      {projModal && <ProjectModal project={projModal === 'new' ? null : projModal} onClose={() => setProjModal(null)} />}
      {importing && <ChatImportDialog onClose={() => setImporting(false)} />}
      {naming && <SectionPrompt title={naming.id ? 'Rinomina sezione' : 'Nuova sezione'} initial={naming.name}
        onClose={() => setNaming(null)} onSave={(name) => {
          if (naming.id) sec.rename(naming.id, name)
          else {
            sec.create(name, naming.chatId)
            setView({ group: 'sections' })
            if (naming.chatId) toast(`Spostata in ${name.trim()}`)
          }
        }} />}
    </aside>
    </SectionsCtx.Provider>
  )
}
