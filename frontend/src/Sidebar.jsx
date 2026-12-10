import { useEffect, useRef, useState } from 'react'
import {
  Activity, Boxes, ChevronDown, ChevronLeft, ChevronRight, CircleHelp, Folder, FolderInput, FolderOpen, GitBranch, LoaderCircle, Moon, MoreHorizontal, PanelLeft, Pencil, Pin, PinOff, Plus, Search, Settings, SquarePen, Sun, Download, ShieldAlert, Trash2, Upload, X,
} from 'lucide-react'
import { useApp } from './store'
import { api, fmtBytes } from './api'
import { LogoMark, Meter, Modal, Field, Popover, ProviderIcon } from './ui'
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

function ChatMenu({ chat, pos, onClose, onRename, onBranch, onArchive, busy }) {
  const { projects, refreshChats, refreshProjects, route, nav, toast } = useApp()
  const [move, setMove] = useState(false)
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
    <Popover open onClose={onClose} className="chat-menu" style={{ position: 'fixed', top: pos.y, left: pos.x, width: 210 }}>
      {!move ? <>
        <button className="menu-item" onClick={() => put({ pinned: !chat.pinned }, chat.pinned ? 'Chat rimossa dalle fissate' : 'Chat fissata')}>
          {chat.pinned ? <PinOff size={15} /> : <Pin size={15} />} {chat.pinned ? 'Rimuovi dalle fissate' : 'Fissa in alto'}</button>
        <button className="menu-item" onClick={() => { onClose(); onRename() }}><Pencil size={15} /> Rinomina</button>
        <button className="menu-item" disabled={busy} onClick={() => { onClose(); onBranch() }}><GitBranch size={15} /> Crea ramo</button>
        <button className="menu-item" onClick={() => { onClose(); onArchive() }}><Download size={15} /> Esporta chat</button>
        <button className="menu-item" onClick={() => setMove(true)}><FolderInput size={15} /> Sposta in un progetto <ChevronRight size={14} className="faint" style={{ marginLeft: 'auto' }} /></button>
        <div className="menu-sep" />
        <button className="menu-item danger" onClick={del}><Trash2 size={15} /> Elimina</button>
      </> : <>
        <button className="menu-item muted" onClick={() => setMove(false)}><ChevronLeft size={15} /> Indietro</button>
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
    const r = e.currentTarget.getBoundingClientRect()
    setMenu({ x: Math.min(r.left, window.innerWidth - 220), y: Math.min(r.bottom + 4, window.innerHeight - 250) })
  }
  return (
    <>
      <div role="button" tabIndex={0} className={`nav-item chat-item ${route.page === 'c' && route.id === c.id ? 'active' : ''} ${menu ? 'menu-open' : ''}`}
        style={indent ? { paddingLeft: 30 } : undefined} onClick={() => !editing && nav(`/c/${c.id}`)} onContextMenu={openMenu} title={c.title}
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
          <span className="icon-btn sm" title="Altro" onClick={openMenu}><MoreHorizontal size={14} /></span>
        </span>}
      </div>
      {menu && <ChatMenu chat={c} pos={menu} onClose={() => setMenu(null)} busy={busy} onBranch={() => setBranching(true)}
        onArchive={() => setExporting(true)}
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
        <span className="row-actions"><span className="icon-btn sm" title="Modifica progetto" onClick={(e) => { e.stopPropagation(); onEdit(p) }}><Pencil size={13} /></span></span>
      </div>
      {isOpen && chats.slice(0, 6).map((c) => <ChatRow key={c.id} c={c} indent />)}
      {isOpen && chats.length > 6 && <button className="nav-item tiny muted" style={{ paddingLeft: 30 }} onClick={() => nav(`/p/${p.id}`)}>Mostra tutte ({chats.length})</button>}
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

function ChatActivityButton({ collapsed }) {
  const { chatActivity, nav } = useApp()
  const [open, setOpen] = useState(false)
  const trigger = useRef(null)
  const items = Object.values(chatActivity).sort((a, b) => Number(a.status === 'running') - Number(b.status === 'running'))
  const needsAttention = items.some(({ status }) => status !== 'running')
  const close = () => { setOpen(false); trigger.current?.focus() }

  return <>
    <button ref={trigger} className="nav-item chat-activity-toggle" title="Attività delle chat" aria-label="Attività delle chat"
      aria-description={needsAttention ? 'Una chat richiede il tuo intervento' : undefined}
      aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(true)}>
      <Activity size={17} />
      {!collapsed && <span className="grow">Attività delle chat</span>}
      {!collapsed && items.length > 0 && <span className={`chat-activity-count ${needsAttention ? 'needs-attention' : ''}`} aria-hidden="true">{items.length}</span>}
      {collapsed && needsAttention && <span className="chat-attention-dot" aria-hidden="true" />}
    </button>
    {open && <Modal title="Attività delle chat" onClose={close}>
      <div className="chat-activity-list" aria-live="polite">
        {items.length === 0 && <p className="small muted">Nessun turno in corso.</p>}
        {items.map(({ id, title, project, status, queued }, index) => (
          <button key={id} autoFocus={index === 0} className="chat-activity-item" onClick={() => { setOpen(false); nav(`/c/${id}`) }}>
            <TurnStatusIcon status={status} decorative />
            <span className="chat-activity-details">
              <span>{title || 'Nuova chat'}</span>
              <span className="tiny muted">{[project, TURN_STATUS[status].label,
                queued > 0 && (queued === 1 ? '1 messaggio in coda' : `${queued} messaggi in coda`)].filter(Boolean).join(' · ')}</span>
            </span>
            <ChevronRight size={15} aria-hidden="true" />
          </button>
        ))}
      </div>
    </Modal>}
  </>
}

const STATUS = {
  ready: { label: 'Pronto', cls: 'green' },
  starting: { label: 'Avvio…', cls: 'yellow' },
  error: { label: 'Errore', cls: 'red' },
}

function EngineCard({ collapsed, gpu }) {
  const { engine, system, nav } = useApp()
  const active = engine.status && engine.status !== 'idle'
  const st = STATUS[engine.status] || { label: 'Nessun modello', cls: 'gray' }
  const open = () => nav(active && engine.model_id ? `/engine/${engine.model_id}` : '/engine')
  if (collapsed) {
    return <button className="nav-item sb-engine-mini" title={active ? `${engine.model_name} · ${st.label}` : 'Nessun modello caricato'} onClick={open}>
      <span className={`dot ${st.cls}`} />
    </button>
  }
  return (
    <button className="sb-engine" onClick={open} title="Apri Engine e tuning">
      <div className="row" style={{ gap: 9 }}>
        {active ? <ProviderIcon id={engine.engine} size={24} /> : <span className="sb-engine-empty"><Boxes size={14} /></span>}
        <div className="grow" style={{ minWidth: 0, textAlign: 'left' }}>
          <div className="ellipsis sb-engine-name">{active ? engine.model_name : 'Nessun modello caricato'}</div>
          <div className="tiny muted ellipsis">{active ? [engineLabel(engine.engine), engine.n_ctx && `ctx ${Math.round(engine.n_ctx / 1024)}k`].filter(Boolean).join(' · ') : 'Scegline uno dalla chat'}</div>
        </div>
        {active && <span className={`sb-engine-status ${st.cls}`}><span className={`dot ${st.cls}`} />{st.label}</span>}
      </div>
      {gpu && <>
        <Meter value={gpu.vram_used} max={gpu.vram_total} />
        <div className="hw-row"><span>VRAM {fmtBytes(gpu.vram_used)} / {fmtBytes(gpu.vram_total)}</span>
          {system?.ram_total ? <span>RAM {fmtBytes(system.ram_used)} / {fmtBytes(system.ram_total)}</span> : null}</div>
      </>}
    </button>
  )
}

export default function Sidebar() {
  const { route, nav, chats, projects, system, engine, theme, setTheme, sidebarOpen, setSidebarOpen, loaded, setPalette } = useApp()
  const [projModal, setProjModal] = useState(null)
  const [importing, setImporting] = useState(false)
  const collapsed = !sidebarOpen
  const currentArea = areaOf(route.page)
  const gpu = system?.gpus?.[0]
  const pinned = chats.filter((c) => c.pinned)
  const loose = chats.filter((c) => !c.project_id && !c.pinned)
  const groups = []
  for (const c of loose) {
    const g = dateGroup(c.updated)
    if (groups.at(-1)?.label !== g) groups.push({ label: g, items: [] })
    groups.at(-1).items.push(c)
  }

  return (
    <aside id="app-sidebar" className={`sidebar ${collapsed ? 'collapsed' : ''}`}>
      <div className="sb-head">
        {!collapsed && <div className="logo grow" onClick={() => nav('/')} style={{ cursor: 'pointer' }}>
          <LogoMark /> Lumen <small>Studio</small></div>}
        <button className="icon-btn" title={collapsed ? 'Espandi barra laterale' : 'Comprimi barra laterale'}
          onClick={() => setSidebarOpen(!sidebarOpen)}><PanelLeft size={18} /></button>
      </div>

      <div className="sb-section">
        {collapsed
          ? <>
            <button className="nav-item" title="Nuova chat" onClick={() => nav('/')}><SquarePen size={17} /></button>
            <button className="nav-item" title="Importa chat" onClick={() => setImporting(true)}><Upload size={17} /></button>
            <button className="nav-item" title="Cerca (Ctrl K)" onClick={() => setPalette(true)}><Search size={17} /></button>
          </>
          : <>
            <div className="row">
              <button className="new-chat grow" onClick={() => nav('/')}><SquarePen size={16} /> Nuova chat</button>
              <button className="icon-btn" title="Importa chat" aria-label="Importa chat" onClick={() => setImporting(true)}><Upload size={17} /></button>
            </div>
            <button className="sb-search" onClick={() => setPalette(true)}>
              <Search size={14} /><span className="grow" style={{ textAlign: 'left' }}>Cerca…</span><kbd>Ctrl K</kbd>
            </button>
          </>}
      </div>

      <div className="sb-section" style={{ paddingTop: 2 }}>
        <ChatActivityButton collapsed={collapsed} />
      </div>

      <div className="sb-scroll hide-collapsed">
        {pinned.length > 0 && <div className="sb-section">
          <div className="sb-label">Fissate</div>
          {pinned.map((c) => <ChatRow key={c.id} c={c} />)}
        </div>}
        <div className="sb-section">
          <div className="sb-label">Progetti
            <button className="icon-btn sm" title="Nuovo progetto" onClick={() => setProjModal('new')}><Plus size={14} /></button>
          </div>
          {loaded.projects && projects.length === 0 && <button className="nav-item muted small" onClick={() => setProjModal('new')}>
            <Folder size={15} /> Crea il primo progetto</button>}
          {projects.map((p) => <ProjectRow key={p.id} p={p} chats={chats.filter((c) => c.project_id === p.id && !c.pinned)} onEdit={setProjModal} />)}
        </div>
        {!loaded.chats && <div className="sb-section"><div className="sb-label">Recenti</div>
          {[70, 55, 80, 62].map((w, i) => <div key={i} className="skeleton" style={{ width: `${w}%`, height: 12, margin: '9px 10px' }} />)}</div>}
        {loaded.chats && loose.length === 0 && pinned.length === 0 && <div className="sb-section"><div className="sb-label">Recenti</div>
          <div className="tiny faint" style={{ padding: '2px 10px' }}>Nessuna chat</div></div>}
        {groups.map((g) => (
          <div key={g.label} className="sb-section">
            <div className="sb-label">{g.label}</div>
            {g.items.map((c) => <ChatRow key={c.id} c={c} />)}
          </div>
        ))}
      </div>
      {collapsed && <div style={{ flex: 1 }} />}

      <nav className="sb-section sb-studio" aria-label="Studio">
        {AREAS.map((area) => (
          <button key={area.id} title={area.label} aria-current={currentArea?.id === area.id ? 'page' : undefined}
            className={`nav-item ${currentArea?.id === area.id ? 'active' : ''}`} onClick={() => nav(`/${lastPageOf(area)}`)}>
            <area.icon size={17} /><span className="grow hide-collapsed">{area.label}</span>
          </button>
        ))}
        <div className={collapsed ? 'col' : 'row'} style={{ gap: 2 }}>
          <button className={`nav-item ${route.page === 'settings' ? 'active' : ''}`} style={{ flex: collapsed ? undefined : 1 }}
            title="Impostazioni" onClick={() => nav('/settings')}>
            <Settings size={17} /><span className="grow hide-collapsed">Impostazioni</span>
          </button>
          <button className="icon-btn" title={theme === 'dark' ? 'Tema chiaro' : 'Tema scuro'} aria-label="Cambia tema"
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
            {theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}
          </button>
        </div>
      </nav>

      <EngineCard collapsed={collapsed} gpu={gpu} />
      {projModal && <ProjectModal project={projModal === 'new' ? null : projModal} onClose={() => setProjModal(null)} />}
      {importing && <ChatImportDialog onClose={() => setImporting(false)} />}
    </aside>
  )
}
