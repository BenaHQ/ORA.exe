import { useEffect, useRef, useState } from 'react'
import {
  BookOpen, Check, Copy, FileText, Folder, LoaderCircle, MemoryStick, MessageSquare, Pencil, Plug, Plus, RefreshCw,
  Settings, Shield, ShieldAlert, ShieldCheck, ShieldQuestion, Sparkles, Trash2, Upload, Download, Terminal,
} from 'lucide-react'
import { useApp } from './store'
import { api, fmtBytes, timeAgo, submitChatTurn } from './api'
import { Field, Loading, Modal, ProviderIcon, Seg, Switch } from './ui'
import Composer from './Composer'
import { forgetComposerDraft } from './composerDrafts'
import { ProjectModal } from './Sidebar'
import GuardPanel from './GuardPanel'
import BrowserSettings from './BrowserSettings'
import EndpointSettings from './EndpointSettings'
import SearchSettings from './SearchSettings'
import OfficeSettings from './OfficeSettings'
import { isChatModel, localValue } from './localModels'
import { originalDocumentUrl } from './chatSources'
import KnowledgeSearch from './KnowledgeSearch'
import { notificationsEnabled, notificationsSupported, setNotificationsEnabled } from './notifications'

/* ------------------------------------------------------------------ documenti (RAG) */
export function DocUploader({ projectId, onDone }) {
  const { toast } = useApp()
  const [over, setOver] = useState(false)
  const [busy, setBusy] = useState(0)
  const input = useRef(null)
  const upload = async (files) => {
    for (const f of files) {
      setBusy((b) => b + 1)
      const fd = new FormData()
      fd.append('file', f)
      if (projectId) fd.append('project_id', projectId)
      try { const d = await api.form('/api/documents', fd); toast(`${d.name}: ${d.chunks} frammenti indicizzati`) } catch (e) { toast(`${f.name}: ${e.message}`, 'error') }
      setBusy((b) => b - 1)
    }
    onDone?.()
  }
  return (
    <div className={`drop ${over ? 'over' : ''}`} onClick={() => input.current?.click()}
      onDragOver={(e) => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); upload(e.dataTransfer.files) }}>
      <input ref={input} type="file" multiple hidden onChange={(e) => { upload(e.target.files); e.target.value = '' }} />
      {busy > 0 ? <LoaderCircle size={22} className="spin" /> : <Upload size={22} />}
      <div style={{ fontWeight: 500, marginTop: 6, color: 'var(--fg)' }}>{busy > 0 ? `Indicizzazione di ${busy} file…` : 'Trascina qui i documenti o clicca per sceglierli'}</div>
      <div className="tiny">Documenti, immagini, audio WAV, MP3, FLAC, M4A, Ogg e video MP4, WebM</div>
    </div>
  )
}

function DocList({ docs, onDelete, onUpdated }) {
  const { toast } = useApp()
  const [reindexing, setReindexing] = useState(null)
  const reindex = async (doc) => {
    setReindexing(doc.id)
    try {
      await api.post(`/api/documents/${doc.id}/reindex`)
      onUpdated()
      toast('Indice del documento aggiornato')
    } catch (e) { toast(e.message, 'error') }
    finally { setReindexing(null) }
  }
  if (!docs) return <Loading />
  if (!docs.length) return <div className="small muted" style={{ padding: 12 }}>Nessun documento.</div>
  return (
    <div className="card" style={{ overflow: 'hidden' }}>
      {docs.map((d) => (
        <div key={d.id} className="list-row">
          <FileText size={17} className="muted" />
          <div className="grow"><div className="ellipsis" style={{ fontWeight: 500 }}>{d.name}</div>
            <div className="tiny muted">
              {fmtBytes(d.size)} · {d.chunks} frammenti · {timeAgo(d.created)}{d.project_name && ` · ${d.project_name}`}
              {d.ocr_pages > 0 && ` · Pagine OCR: ${d.ocr_pages}`}
              {d.ocr_pending > 0 && ` · OCR da riprovare: ${d.ocr_pending}`}
            </div></div>
          {d.sha256 && <a className="icon-btn sm" href={originalDocumentUrl(d.id)} target="_blank" rel="noopener noreferrer"
            title="Apri originale" aria-label={`Apri originale ${d.name}`}><Download size={14} /></a>}
          {(!d.sha256 || d.media_type || /\.pdf$/i.test(d.name)) &&
            <button className="icon-btn sm" title="Aggiorna indice" aria-label={`Aggiorna indice ${d.name}`}
              disabled={Boolean(reindexing)} onClick={() => reindex(d)}>
              {reindexing === d.id ? <LoaderCircle size={14} className="spin" /> : <RefreshCw size={14} />}
            </button>}
          <button className="icon-btn sm" title="Elimina" onClick={() => onDelete(d.id)}><Trash2 size={14} /></button>
        </div>
      ))}
    </div>
  )
}

export function KnowledgePage() {
  const [docs, setDocs] = useState(null)
  const load = () => api.get('/api/documents').then(setDocs)
  useEffect(() => { load().catch(() => setDocs([])) }, [])
  return (
    <div className="page"><div className="page-inner">
      <div className="page-h1">Conoscenza</div>
      <p className="page-sub">Cerca nei documenti, nelle immagini e nei contenuti multimediali sul PC. Lo strumento “Documenti” consente alla chat di consultare la raccolta rispettando l’ambito del progetto.</p>
      <DocUploader onDone={load} />
      <KnowledgeSearch />
      <div className="section-title"><BookOpen size={15} /> Documenti {docs ? `(${docs.length})` : ""}</div>
      <DocList docs={docs} onUpdated={load} onDelete={async (id) => { await api.del(`/api/documents/${id}`); load() }} />
    </div></div>
  )
}

/* ------------------------------------------------------------------ skill */
function SkillEditor({ skill, onClose, onSaved }) {
  const [f, setF] = useState({ name: skill?.name || '', description: skill?.description || '', body: skill?.body || '' })
  const [preview, setPreview] = useState(null)
  const previewNode = useRef(null)
  const previewRequest = useRef(0)
  const { toast } = useApp()
  useEffect(() => {
    if (preview) previewNode.current?.scrollIntoView({ block: 'nearest' })
  }, [preview])
  const save = async () => {
    try { await api.post('/api/skills', { ...f, slug: skill?.slug }); onSaved(); onClose() }
    catch (e) { toast(e.message, 'error') }
  }
  const show = async (path) => {
    const request = ++previewRequest.current
    try {
      const data = await api.get(`/api/skills/${encodeURIComponent(skill.slug)}/resource?path=${encodeURIComponent(path)}`)
      if (request === previewRequest.current) setPreview({ ...data, path })
    } catch (e) {
      if (request === previewRequest.current) toast(e.message, 'error')
    }
  }
  return (
    <Modal title={skill ? `Modifica ${skill.name}` : 'Nuova skill'} onClose={onClose} width={720} className="modal-fixed-actions"
      footer={<><button className="btn" onClick={onClose}>Annulla</button><button className="btn primary" disabled={!f.name.trim()} onClick={save}>Salva</button></>}>
      <Field label="Nome"><input className="input" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="es. relazione-tecnica" /></Field>
      <Field label="Quando usarla" hint="Il modello vede solo questa descrizione finché non decide di caricare la skill.">
        <input className="input" value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} placeholder="Usala quando l'utente chiede di…" /></Field>
      <Field label="Istruzioni (Markdown)"><textarea className="textarea mono" rows={14} value={f.body} onChange={(e) => setF({ ...f, body: e.target.value })} /></Field>
      {skill?.resources?.length > 0 && <details>
        <summary>Risorse incluse ({skill.resources.length})</summary>
        <div className="col" style={{ maxHeight: 140, overflowY: 'auto', marginTop: 8 }}>
          {skill.resources.map((path) => <button key={path} className="menu-item mono" onClick={() => show(path)}><FileText size={14} />{path}</button>)}
        </div>
        {preview && <div className="card pad" ref={previewNode}>
          <div className="small">{preview.path}</div>
          {preview.kind === 'image' ? <img src={preview.data} alt={preview.path} style={{ maxWidth: '100%', maxHeight: 250 }} />
            : preview.text !== undefined ? <pre className="mono small" style={{ overflow: 'auto', maxHeight: 180 }}>{preview.text}</pre>
              : <div className="tiny muted">Anteprima non disponibile per questo file.</div>}
        </div>}
      </details>}
    </Modal>
  )
}

function SkillPackageImport({ onClose, onImported }) {
  const [file, setFile] = useState(null)
  const [slug, setSlug] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const upload = async (e) => {
    e.preventDefault()
    if (!file || busy) return
    setBusy(true)
    setError('')
    try {
      const form = new FormData()
      form.append('file', file, file.name)
      if (slug.trim()) form.append('slug', slug.trim())
      onImported(await api.form('/api/skills/package', form))
    } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  return (
    <Modal title="Importa pacchetto skill" onClose={() => { if (!busy) onClose() }} className="modal-fixed-actions"
      footer={<>
        <button className="btn" disabled={busy} onClick={onClose}>Annulla</button>
        <button className="btn primary" type="submit" form="skill-package" disabled={!file || busy}>
          {busy && <LoaderCircle size={14} className="spin" />} Importa
        </button>
      </>}>
      <form className="col" id="skill-package" onSubmit={upload}>
        <Field label="File della skill" hint="Un pacchetto ZIP o .skill, oppure un singolo SKILL.md. Massimo 64 MB.">
          <input className="skill-package-file" type="file" aria-label="File della skill" accept=".zip,.skill,.md"
            disabled={busy} onChange={(e) => { setFile(e.target.files[0] || null); setError('') }} />
        </Field>
        <Field label="Identificativo nel catalogo (facoltativo)" hint="Scegline uno diverso per importare una seconda copia.">
          <input className="input mono" aria-label="Identificativo nel catalogo" value={slug}
            placeholder="Automatico" maxLength={64} disabled={busy} onChange={(e) => { setSlug(e.target.value); setError('') }} />
        </Field>
        {error && <div role="alert" className="small">{error}</div>}
      </form>
    </Modal>
  )
}

export function SkillsPage() {
  const { toast } = useApp()
  const [data, setData] = useState(null)
  const [editing, setEditing] = useState(null)
  const [packageOpen, setPackageOpen] = useState(false)
  const load = () => api.get('/api/skills').then(setData)
  useEffect(() => { load() }, [])
  const open = async (slug) => {
    try { setEditing(await api.get(`/api/skills/${encodeURIComponent(slug)}`)) }
    catch (e) { toast(e.message, 'error') }
  }
  const importSkill = async (skill) => {
    try {
      await api.post(`/api/skills/${encodeURIComponent(skill.slug)}/import`, { source: skill.source })
      toast(`${skill.name} importata`); load()
    } catch (e) { toast(e.message, 'error') }
  }
  const sourceNames = { claude: 'Claude Code', agents: 'Agent Skills', codex: 'Codex' }
  return (
    <div className="page"><div className="page-inner">
      <div className="row skill-page-head"><div className="grow"><div className="page-h1">Skill</div></div>
        <button className="btn" onClick={() => setPackageOpen(true)}><Upload size={15} /> Importa pacchetto</button>
        <button className="btn primary" onClick={() => setEditing('new')}><Plus size={15} /> Nuova skill</button></div>
      <p className="page-sub">Istruzioni riutilizzabili nel formato aperto SKILL.md. Il modello vede nome e descrizione, e carica il testo completo solo quando serve (strumento “Skill”).</p>
      {!data && <Loading />}
      {data?.skills.length === 0 && <div className="empty"><Sparkles size={30} /><div>Nessuna skill nel catalogo.</div></div>}
      <div className="grid cols-3">
        {(data?.skills || []).map((s) => (
          <div key={s.slug} className="card pad col" style={{ gap: 10 }}>
            <div className="row"><Sparkles size={16} style={{ color: 'var(--primary)' }} />
              <div className="grow skill-card-name">
                <div className="ellipsis" style={{ fontWeight: 600 }}>{s.name}</div>
                {s.name !== s.slug && <div className="ellipsis tiny mono muted">/{s.slug}</div>}
              </div>
              <Switch on={s.enabled} onChange={async () => { await api.post(`/api/skills/${s.slug}/toggle`); load() }} />
            </div>
            <div className="small muted" style={{ minHeight: 40, display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{s.description || 'Nessuna descrizione'}</div>
            <div className="row">
              <button className="btn sm" onClick={() => open(s.slug)}><Pencil size={13} /> Modifica</button>
              <div className="grow" />
              <a className="icon-btn sm" href={`/api/skills/${encodeURIComponent(s.slug)}/package`} download
                title="Esporta ZIP" aria-label={`Esporta ${s.slug} come ZIP`}><Download size={14} /></a>
              <button className="icon-btn sm" onClick={async () => { if (confirm(`Eliminare ${s.name}?`)) { await api.del(`/api/skills/${s.slug}`); load() } }}><Trash2 size={14} /></button>
            </div>
          </div>
        ))}
      </div>
      {data?.importable?.length > 0 && <>
        <div className="section-title"><Download size={15} /> Importa skill installate</div>
        <div className="card" style={{ overflow: 'hidden' }}>
          {data.importable.map((s) => (
            <div key={`${s.source}-${s.slug}`} className="list-row">
              <div className="grow"><div style={{ fontWeight: 500 }}>{s.name} <span className="tiny muted">· {sourceNames[s.source] || 'Claude Code'}</span></div><div className="tiny muted ellipsis">{s.description}</div></div>
              {s.exists ? <span className="badge green"><Check size={11} /> presente in Lumen</span>
                : <button className="btn sm" title={`Importa ${s.name}`} onClick={() => importSkill(s)}>Importa</button>}
            </div>
          ))}
        </div>
      </>}
      {packageOpen && <SkillPackageImport onClose={() => setPackageOpen(false)} onImported={(skill) => {
        setPackageOpen(false)
        setEditing(skill)
        toast(`${skill.name} importata`)
        load()
      }} />}
      {editing && <SkillEditor skill={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={load} />}
    </div></div>
  )
}

/* ------------------------------------------------------------------ tool, permessi, MCP */
const MODES = [
  { id: 'ask', icon: Shield, title: 'Chiedi', desc: 'Lettura e ricerca automatiche. Chiede conferma prima di scrivere file, cliccare nel browser, eseguire codice o usare tool MCP.' },
  { id: 'smart', icon: ShieldQuestion, title: 'Intelligente', desc: 'Regole fisse, poi il modello locale come giudice. Nei casi incerti, o sotto la soglia di sicurezza, chiede a te.' },
  { id: 'auto', icon: ShieldCheck, title: 'Automatico', desc: 'Esegue scritture e navigazione. Chiede conferma per cancellazioni, codice e MCP.' },
  { id: 'full', icon: ShieldAlert, title: 'Accesso completo', desc: 'Esegue i tool abilitati. La cancellazione integrata richiede conferma.' },
]
const RISK = { read: ['green', 'lettura'], write: ['yellow', 'scrittura'], exec: ['red', 'esecuzione'], delete: ['red', 'cancellazione'] }

const MCP_STATUS = {
  running: ['green', 'Connesso'], starting: ['yellow', 'Connessione in corso'],
  error: ['red', 'Errore'], disabled: ['gray', 'Disattivato'], stopped: ['gray', 'Disconnesso'],
}

function McpServerForm({ busy, onClose, onAdd }) {
  const [name, setName] = useState('')
  const [transport, setTransport] = useState('http')
  const [url, setUrl] = useState('')
  const [command, setCommand] = useState('')
  const [args, setArgs] = useState('')
  const local = transport === 'stdio'
  const save = () => onAdd(name.trim(), local
    ? { command: command.trim(), args: args === '' ? [] : args.split(/\r?\n/) }
    : { url: url.trim() })
  return <Modal title="Aggiungi server MCP" onClose={() => { if (!busy) onClose() }} footer={<>
    <button className="btn" disabled={busy} onClick={onClose}>Annulla</button>
    <button className="btn primary" disabled={busy || !name.trim() || !(local ? command : url).trim()} onClick={save}>
      {busy && <LoaderCircle size={14} className="spin" />} Salva e connetti
    </button>
  </>}>
    <Field label="Nome del server"><input className="input" aria-label="Nome del server" autoFocus
      value={name} onChange={(e) => setName(e.target.value)} /></Field>
    <label className="col">Connessione
      <select className="input" value={transport} onChange={(e) => setTransport(e.target.value)}>
        <option value="http">Streamable HTTP</option><option value="stdio">Comando locale (stdio)</option>
      </select>
    </label>
    {local ? <>
      <Field label="Comando"><input className="input mono" aria-label="Comando" placeholder="npx"
        value={command} onChange={(e) => setCommand(e.target.value)} /></Field>
      <Field label="Argomenti" hint="Inserisci un argomento per riga.">
        <textarea className="textarea mono" aria-label="Argomenti" rows={4} value={args}
          onChange={(e) => setArgs(e.target.value)} />
      </Field>
    </> : <Field label="URL del server"><input className="input mono" type="url" aria-label="URL del server"
      placeholder="https://esempio.it/mcp" value={url} onChange={(e) => setUrl(e.target.value)} /></Field>}
  </Modal>
}

export function ToolsPage() {
  const { toast } = useApp()
  const [cat, setCat] = useState(null)
  const [mcp, setMcp] = useState(null)
  const [json, setJson] = useState('')
  const [busy, setBusy] = useState(false)
  const [adding, setAdding] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [loadError, setLoadError] = useState('')
  const load = async () => {
    setLoadError('')
    try {
      const [catalog, servers] = await Promise.all([api.get('/api/tools'), api.get('/api/mcp')])
      setCat(catalog)
      setMcp(servers)
      setJson(JSON.stringify(servers.config, null, 2))
    } catch (e) { setLoadError(e.message) }
  }
  useEffect(() => { load() }, [])
  const setPerm = async (patch) => {
    try {
      const perms = { ...cat.permissions, ...patch }
      await api.put('/api/settings', { permissions: perms })
      setCat(await api.get('/api/tools'))
    } catch (e) { toast(e.message, 'error') }
  }
  const setTool = (name, v) => setPerm({ tools: { ...cat.permissions.tools, [name]: v } })
  const updateMcp = async (action, success, after) => {
    setBusy(true)
    try {
      await action()
      after?.()
      await load()
      toast(success)
    } catch (e) { toast(e.message, 'error') }
    finally { setBusy(false) }
  }
  if (loadError) return <div className="page"><div className="page-inner col">
    <div role="alert">{loadError}</div><div><button className="btn" onClick={load}>Riprova</button></div>
  </div></div>
  if (!cat || !mcp) return <div className="page"><div className="page-inner"><Loading text="Caricamento strumenti e server MCP…" /></div></div>
  const savedJson = JSON.stringify(mcp.config, null, 2)
  const dirty = json !== savedJson
  return (
    <div className="page"><div className="page-inner">
      <div className="page-h1">Tool e MCP</div>
      <p className="page-sub">Cosa può fare il modello, con quali permessi, e i server MCP collegati (stesso formato JSON di Claude Desktop).</p>

      <div className="section-title"><Shield size={15} /> Autorizzazioni</div>
      <div className="grid cols-3">
        {MODES.map((m) => (
          <div key={m.id} className={`perm-opt ${cat.permissions.mode === m.id ? 'on' : ''}`} onClick={() => setPerm({ mode: m.id })}>
            <div className="radio" />
            <div><div className="row" style={{ fontWeight: 600 }}><m.icon size={15} /> {m.title}</div><div className="small muted" style={{ marginTop: 4 }}>{m.desc}</div></div>
          </div>
        ))}
      </div>

      <div className="section-title"><ShieldQuestion size={15} /> Modalità Intelligente</div>
      <GuardPanel />

      <BrowserSettings />

      <div className="section-title"><Plug size={15} /> Server MCP
        <button className="btn sm" disabled={busy || dirty} onClick={() => setAdding(true)}><Plus size={14} /> Aggiungi server</button>
        <button className="icon-btn sm" title="Riconnetti tutti i server MCP" aria-label="Riconnetti tutti i server MCP"
          disabled={busy || dirty || !mcp.servers.length}
          onClick={() => updateMcp(() => api.post('/api/mcp/reload'), 'Stato delle connessioni aggiornato')}>
          <RefreshCw size={13} />
        </button>
      </div>
      <p className="small muted" style={{ margin: '0 0 10px' }}>Ogni chiamata MCP dalla chat richiede una conferma.</p>
      {adding && <McpServerForm busy={busy} onClose={() => setAdding(false)}
        onAdd={(name, config) => updateMcp(() => api.post('/api/mcp/servers', { name, config }),
          'Server MCP aggiunto', () => setAdding(false))} />}
      {mcp.servers.length === 0 && <div className="small muted" style={{ marginBottom: 10 }}>Nessun server configurato.</div>}
      <div className="grid cols-2" style={{ marginBottom: 14 }}>
        {mcp.servers.map((s) => {
          const [color, label] = MCP_STATUS[s.status] || MCP_STATUS.stopped
          const disabled = s.status === 'disabled'
          return (
            <div key={s.name} className="card pad">
              <div className="row"><span className="grow" style={{ fontWeight: 600, overflowWrap: 'anywhere' }}>{s.name}</span>
                <span className="badge outline">{s.tools.length} tool</span></div>
              <div className="row small muted" style={{ marginTop: 6 }}>
                <span className={`dot ${color}`} />{label} · {s.transport === 'http' ? 'HTTP' : 'stdio'}
              </div>
              {s.error && <div className="tiny" style={{ color: 'var(--danger)', marginTop: 6, overflowWrap: 'anywhere' }}>{s.error}</div>}
              {s.tools.length > 0 && <div className="tiny muted" style={{ marginTop: 6, overflowWrap: 'anywhere' }}>
                {s.tools.map((t) => t.name).join(' · ')}
              </div>}
              <button className="btn sm" style={{ marginTop: 10 }} disabled={busy || dirty}
                aria-label={`${disabled ? 'Attiva' : 'Disattiva'} ${s.name}`}
                onClick={() => updateMcp(() => api.post('/api/mcp/servers', { name: s.name, disabled: !disabled }),
                  disabled ? 'Server MCP riattivato' : 'Server MCP disattivato')}>
                {disabled ? 'Attiva' : 'Disattiva'}
              </button>
            </div>
          )
        })}
      </div>
      <button className="btn" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>Configurazione JSON</button>
      {dirty && !expanded && <span className="small muted" style={{ marginLeft: 8 }}>Modifiche JSON da salvare o annullare</span>}
      {expanded && <div className="col" style={{ marginTop: 10 }}>
        <Field label="Modifica mcp.json" hint="Puoi specificare headers per HTTP ed env per i comandi locali.">
          <textarea className="textarea mono" aria-label="Modifica mcp.json" rows={10} value={json}
            disabled={busy} onChange={(e) => setJson(e.target.value)} spellCheck={false} />
        </Field>
        <div className="row">
          <button className="btn primary" disabled={busy || !dirty}
            onClick={() => updateMcp(() => api.put('/api/mcp', JSON.parse(json)), 'Server MCP aggiornati')}>
            {busy && <LoaderCircle size={14} className="spin" />} Salva e connetti
          </button>
          <button className="btn" disabled={busy || !dirty} onClick={() => setJson(savedJson)}>Annulla modifiche</button>
        </div>
      </div>}

      <div className="section-title"><Terminal size={15} /> Strumenti ({cat.tools.length})</div>
      <div className="card" style={{ overflow: 'hidden' }}>
        {cat.tools.map((t) => (
          <div key={t.name} className="list-row">
            <div className="grow"><div className="row"><span style={{ fontWeight: 500 }}>{t.label}</span><span className="param-flag">{t.name}</span>
              <span className={`badge ${RISK[t.risk][0]}`}>{RISK[t.risk][1]}</span></div>
              <div className="tiny muted ellipsis">{t.description}</div></div>
            <select className="select" aria-label={`Permesso per ${t.label}`} style={{ width: 190, height: 30, flexShrink: 0 }}
              value={t.risk === 'delete' || t.single_approval ? t.decision : cat.permissions.tools?.[t.name] || 'default'}
              onChange={(e) => setTool(t.name, e.target.value)}>
              {t.risk !== 'delete' && !t.single_approval && <>
                <option value="default">Modalità: {{ allow: 'consenti', ask: 'chiedi', deny: 'nega' }[t.decision]}</option>
                <option value="allow">Consenti sempre</option>
              </>}
              <option value="ask">Chiedi sempre</option><option value="deny">Mai</option>
            </select>
          </div>
        ))}
      </div>
    </div></div>
  )
}

/* ------------------------------------------------------------------ impostazioni */
export function SettingsPage() {
  const { providers, setProviders, toast } = useApp()
  const [s, setS] = useState(null)
  const [copied, setCopied] = useState('')
  const [pendingCodex, setPendingCodex] = useState(null)
  useEffect(() => { api.get('/api/settings').then(setS); api.get('/api/providers').then(setProviders) }, [setProviders])
  const save = async (patch) => { setS(await api.put('/api/settings', patch)); toast('Impostazioni salvate') }
  const setCodexApprovals = async (value) => {
    setPendingCodex(value)
    try { await save({ cli: { codex_approvals_in_chat: value } }) }
    catch (e) { toast(e.message, 'error') }
    finally { setPendingCodex(null) }
  }
  const copy = (t) => { navigator.clipboard.writeText(t); setCopied(t); setTimeout(() => setCopied(''), 1200) }
  if (!s) return <div className="page"><div className="page-inner"><Loading /></div></div>
  return (
    <div className="page"><div className="page-inner" style={{ maxWidth: 900 }}>
      <div className="page-h1">Impostazioni</div>
      <p className="page-sub">Connessioni API, abbonamenti cloud e preferenze dell’app.</p>

      <EndpointSettings />
      <SearchSettings initial={s.search} onSave={setS} />
      <OfficeSettings initial={s.office} onSave={setS} />

      <div className="section-title"><ProviderIcon id="claude" size={18} /> Abbonamenti cloud tramite CLI ufficiali</div>
      <div className="small muted" style={{ marginBottom: 10 }}>Lumen avvia la CLI ufficiale con il tuo login: nessun token viene letto o copiato. Installa la CLI, fai il login una volta nel terminale, poi sceglila dal selettore dei modelli.</div>
      <div className="card" style={{ overflow: 'hidden' }}>
        {providers.map((p) => (
          <div key={p.id} className="list-row">
            <ProviderIcon id={p.id} />
            <div className="grow"><div style={{ fontWeight: 600 }}>{p.name} <span className="tiny muted">· {p.vendor}</span></div>
              {p.installed ? <div className="tiny muted mono ellipsis">{p.path}</div>
                : <div className="tiny muted">Installa: <span className="mono">{p.install}</span> · poi login: <span className="mono">{p.login}</span></div>}</div>
            {p.installed ? <span className="badge green"><Check size={11} /> pronta</span>
              : <button className="btn sm" onClick={() => copy(p.install)}>{copied === p.install ? <Check size={13} /> : <Copy size={13} />} Copia comando</button>}
          </div>
        ))}
      </div>
      <button className="btn sm ghost" style={{ marginTop: 8 }} onClick={() => api.get('/api/providers').then(setProviders)}><RefreshCw size={13} /> Ricontrolla</button>
      <div className="card pad col" style={{ marginTop: 8 }}>
        <label className="row">
          <input type="checkbox" checked={pendingCodex ?? Boolean(s.cli?.codex_approvals_in_chat)}
            disabled={pendingCodex != null} onChange={(e) => setCodexApprovals(e.target.checked)} />
          Approvazioni di Codex nella chat
        </label>
        <span className="tiny muted">Vale per Codex in modalità Chiedi. Le richieste di comando, modifica file e rete si confermano una alla volta.</span>
      </div>

      <div className="section-title"><Settings size={15} /> Engine</div>
      <div className="card pad grid" style={{ gap: 14 }}>
        <Field label="llama-server" hint="Vuoto = rilevamento automatico (Unsloth Studio, PATH).">
          <input className="input mono" defaultValue={s.engines.llamacpp.binary} placeholder="rilevato automaticamente"
            onBlur={(e) => save({ engines: { llamacpp: { binary: e.target.value } } })} /></Field>
        <Field label="strata" hint="Vuoto = rilevamento automatico.">
          <input className="input mono" defaultValue={s.engines.strata.binary} placeholder="rilevato automaticamente"
            onBlur={(e) => save({ engines: { strata: { binary: e.target.value } } })} /></Field>
        <Field label="extensa" hint="Vuoto = rilevamento automatico nella cartella extensa-local accanto a Lumen.">
          <input className="input mono" defaultValue={s.engines.extensa?.binary} placeholder="rilevato automaticamente"
            onBlur={(e) => save({ engines: { extensa: { binary: e.target.value } } })} /></Field>
        <Field label="Modelli di Extensa" hint="Cartella con i pesi safetensors (e il drafter DFlash2). Vuoto = models accanto a Extensa.">
          <input className="input mono" defaultValue={s.engines.extensa?.models_dir} placeholder="rilevata automaticamente"
            onBlur={(e) => save({ engines: { extensa: { models_dir: e.target.value } } })} /></Field>
        <div className="row" style={{ gap: 14 }}>
          <Field label="Porta llama.cpp"><input className="input" type="number" defaultValue={s.engines.llamacpp.port} onBlur={(e) => save({ engines: { llamacpp: { port: Number(e.target.value) } } })} /></Field>
          <Field label="Porta Strata"><input className="input" type="number" defaultValue={s.engines.strata.port} onBlur={(e) => save({ engines: { strata: { port: Number(e.target.value) } } })} /></Field>
          <Field label="Porta Extensa"><input className="input" type="number" defaultValue={s.engines.extensa?.port} onBlur={(e) => save({ engines: { extensa: { port: Number(e.target.value) } } })} /></Field>
        </div>
        <Field label="Cartelle dei modelli" hint="Una per riga. Vengono cercati tutti i file .gguf.">
          <textarea className="textarea mono" rows={3} defaultValue={s.model_dirs.join('\n')}
            onBlur={(e) => save({ model_dirs: e.target.value.split('\n').map((x) => x.trim()).filter(Boolean) })} /></Field>
      </div>

      <div className="section-title"><MessageSquare size={15} /> Chat</div>
      <div className="card pad grid" style={{ gap: 14 }}>
        <Field label="Soglia di compattazione automatica" hint="Quando il contesto supera questa quota, i messaggi più vecchi vengono riassunti.">
          <Seg value={String(s.chat.compaction_threshold)} onChange={(v) => save({ chat: { compaction_threshold: Number(v) } })}
            options={[{ value: '0.6', label: '60%' }, { value: '0.75', label: '75%' }, { value: '0.85', label: '85%' }]} /></Field>
        <Field label="Passaggi massimi con i tool per risposta">
          <input className="input" type="number" style={{ width: 120 }} defaultValue={s.chat.max_tool_rounds} onBlur={(e) => save({ chat: { max_tool_rounds: Number(e.target.value) } })} /></Field>
        <TitleSetting chat={s.chat} save={save} />
        <NotificationSetting />
      </div>
    </div></div>
  )
}

/** Titolo automatico delle chat: interruttore e modello per le chat cloud o API. */
function TitleSetting({ chat, save }) {
  const { models, endpoints } = useApp()
  const on = chat.auto_title !== false
  const value = chat.title_model || ''
  const local = models.filter(isChatModel).sort((a, b) => (a.size || 0) - (b.size || 0))
  const smallest = local.find((m) => m.size > 0 && m.size <= 6 * 1024 ** 3)
  const remote = endpoints.flatMap((e) => e.models.map((m) => ({ value: `api:${e.id}:${m}`, label: `${e.name} · ${m}` })))
  const known = !value || local.some((m) => m.id === value) || remote.some((r) => r.value === value)
  return <>
    <div className="row" style={{ gap: 12 }}>
      <div className="grow"><div style={{ fontWeight: 500 }}>Titolo automatico delle chat</div>
        <div className="tiny muted">Con un modello locale lo scrive lui dopo la prima risposta; con cloud o API lo scrive il modello qui sotto, mentre l'altro lavora.</div></div>
      <Switch on={on} onChange={(v) => save({ chat: { auto_title: v } })} />
    </div>
    {on && <Field label="Modello per i titoli (chat cloud e API)"
      hint="Un modello piccolo gira sulla CPU accanto all'altro, si carica in pochi secondi e si spegne da solo dopo due minuti.">
      <select className="select" value={value} onChange={(e) => save({ chat: { title_model: e.target.value } })}>
        <option value="">{smallest ? `Automatico · ${smallest.name} (${fmtBytes(smallest.size)})` : 'Automatico · nessun modello piccolo installato'}</option>
        {local.length > 0 && <optgroup label="Modelli locali (CPU)">
          {local.map((m) => <option key={m.id} value={m.id}>{m.name} · {fmtBytes(m.size)}</option>)}
        </optgroup>}
        {remote.length > 0 && <optgroup label="Connessioni API">
          {remote.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
        </optgroup>}
        {!known && <option value={value}>{value} (non trovato)</option>}
      </select></Field>}
  </>
}

function NotificationSetting() {
  const { toast } = useApp()
  const [on, setOn] = useState(notificationsEnabled)
  const blocked = notificationsSupported() && Notification.permission === 'denied'
  return (
    <Field label="Notifiche di sistema" hint={blocked
      ? 'Le notifiche sono bloccate per Lumen nelle impostazioni del browser.'
      : 'Avvisa quando un turno in background termina o aspetta un’approvazione o una risposta, se non stai guardando quella chat.'}>
      <Switch on={on} disabled={!notificationsSupported() || blocked} onChange={async (v) => {
        const granted = await setNotificationsEnabled(v)
        setOn(v && granted)
        if (v && !granted) toast('Il browser non ha concesso il permesso per le notifiche.', 'error')
      }} />
    </Field>
  )
}

/* ------------------------------------------------------------------ progetto */
function ProjectInstructionsFile({ projectId, name }) {
  const [open, setOpen] = useState(false)
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!open) return
    const request = new AbortController()
    api.get(`/api/projects/${projectId}/instructions-file`, { signal: request.signal })
      .then(setResult)
      .catch((e) => { if (!request.signal.aborted) setError(e.message) })
    return () => request.abort()
  }, [open, projectId])
  const show = () => { setResult(null); setError(''); setOpen(true) }
  return <>
    <button className="btn sm" onClick={show}><FileText size={14} /> Anteprima di {name}</button>
    {open && <Modal title={`Istruzioni da ${result?.name || name}`} width={660} className="modal-fixed-actions" onClose={() => setOpen(false)}>
      {error ? <div className="small muted" role="alert">{error}</div>
        : !result ? <Loading text="Lettura del file…" />
        : result.status === 'ready' ? <pre className="project-instructions-preview">{result.text}</pre>
        : <p className="small muted" role="status">{result.message || 'Il file di istruzioni è disattivato.'}</p>}
    </Modal>}
  </>
}

export function ProjectPage({ projectId }) {
  const { projects, chats, nav, refreshProjects, refreshChats, toast, loaded, options, engine } = useApp()
  const p = projects.find((x) => x.id === projectId)
  const [docs, setDocs] = useState(null)
  const [edit, setEdit] = useState(false)
  const loadDocs = () => api.get(`/api/documents?project_id=${projectId}`).then(setDocs)
  useEffect(() => { loadDocs() }, [projectId]) // eslint-disable-line
  if (!p && !loaded.projects) return <div className="page"><div className="page-inner"><Loading /></div></div>
  if (!p) return <div className="page"><div className="page-inner"><div className="empty">Progetto non trovato</div></div></div>
  const pchats = chats.filter((c) => c.project_id === projectId)
  const start = async (content, images, files) => {
    if (p.folder_policy && options.model?.startsWith('cli:')) {
      toast('Questo progetto usa i permessi cartella. Scegli un modello locale o API.', 'error')
      return false
    }
    try {
      const model = options.model === 'local' ? localValue(engine.engine, engine.model_id) : options.model
      const id = await submitChatTurn({ projectId, content, images, files, options: { ...options, model } })
      refreshChats()
      nav(`/c/${id}`)
      return true
    } catch (e) {
      toast(e.message, 'error')
      return false
    }
  }
  return (
    <div className="page"><div className="page-inner" style={{ maxWidth: 900 }}>
      <div className="row project-page-head">
        <Folder size={26} style={{ color: p.color }} />
        <div className="grow project-page-identity"><div className="page-h1" style={{ margin: 0 }}>{p.name}</div>
          {p.folder_policy && <span className="tiny muted row"><Shield size={13} /> Permessi cartella attivi</span>}
          {p.folder && <div className="tiny muted mono">{p.folder}</div>}</div>
        <button className="btn sm" onClick={() => nav(`/memory/${p.id}`)}><MemoryStick size={13} /> Memoria del progetto</button>
        <button className="btn sm" onClick={() => setEdit(true)}><Pencil size={13} /> Modifica</button>
        <button className="icon-btn" title="Elimina progetto" onClick={async () => {
          if (!confirm(`Eliminare il progetto “${p.name}”? Le chat restano. Verranno rimossi i documenti e la bozza di una nuova chat del progetto.`)) return
          try { await api.del(`/api/projects/${p.id}`) }
          catch (e) { toast(e.message, 'error'); return }
          forgetComposerDraft(null, p.id).catch(() => toast('Rimozione della bozza dal browser non riuscita.', 'error'))
          refreshProjects(); refreshChats(); nav('/'); toast('Progetto eliminato')
        }}><Trash2 size={16} /></button>
      </div>
      <div style={{ margin: '18px 0' }}><Composer key={projectId} onSend={start} projectId={projectId} streaming={false} placeholder={`Nuova chat in ${p.name}…`} /></div>
      <div className="grid project-page-grid">
        <div>
          <div className="section-title"><MessageSquare size={15} /> Chat ({pchats.length})</div>
          <div className="card" style={{ overflow: 'hidden' }}>
            {pchats.length === 0 && <div className="small muted" style={{ padding: 14 }}>Ancora nessuna chat.</div>}
            {pchats.map((c) => <div key={c.id} className="hub-row" onClick={() => nav(`/c/${c.id}`)}>
              <MessageSquare size={15} className="muted" /><div className="grow ellipsis">{c.title}</div><span className="tiny faint">{timeAgo(c.updated)}</span></div>)}
          </div>
        </div>
        <div>
          <div className="section-title">Istruzioni</div>
          <div className="card pad small col">
            {p.instructions && <div className="project-instructions-text">{p.instructions}</div>}
            {p.instructions_file && <div>
              <ProjectInstructionsFile key={`${p.id}:${p.instructions_file}`} projectId={p.id} name={p.instructions_file} />
            </div>}
            {!p.instructions && !p.instructions_file && <span className="faint">Nessuna istruzione. Aggiungile da Modifica.</span>}
          </div>
          <div className="section-title"><BookOpen size={15} /> Documenti del progetto</div>
          <DocUploader projectId={projectId} onDone={() => { loadDocs(); refreshProjects() }} />
          <div style={{ marginTop: 10 }}><DocList docs={docs} onUpdated={loadDocs}
            onDelete={async (id) => { await api.del(`/api/documents/${id}`); loadDocs() }} /></div>
        </div>
      </div>
      {edit && <ProjectModal project={p} onClose={() => setEdit(false)} />}
    </div></div>
  )
}
