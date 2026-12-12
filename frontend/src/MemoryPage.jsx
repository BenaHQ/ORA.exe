import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Brain, Check, ChevronDown, ChevronRight, Eye, EyeOff, FileText, FolderOpen, History, LoaderCircle, Lock, MoreHorizontal, Pencil,
  Plus, RotateCcw, ScrollText, Search, Sparkles, Trash2, Upload, X,
} from 'lucide-react'
import { api, fmtBytes, timeAgo } from './api'
import { useApp } from './store'
import { Loading, Modal, Popover } from './ui'
import Markdown from './Markdown'

const CATEGORY_NAMES = { topics: 'Argomenti', areas: 'Aree', people: 'Persone', projects: 'Progetti' }
const OP_NAMES = { create: 'Nuovo file', write: 'Riscrittura', append: 'Aggiunta', replace: 'Modifica', describe: 'Descrizione', delete: 'Eliminazione' }
const LIMIT = 20000
const enc = encodeURIComponent
const PRIVATE = '__private__'
const loopback = (url) => {
  try { const h = new URL(url).hostname.replace(/^\[|\]$/g, '').toLowerCase(); return h === 'localhost' || h.endsWith('.localhost') || h === '::1' || /^127\./.test(h) }
  catch { return false }
}

/* ------------------------------------------------------------------ istruzioni */
/** Istruzioni sempre presenti nel prompt: globali (tutte le chat) o di un progetto. */
function InstructionsCard({ initialScope, projects, refreshProjects, toast }) {
  const [scope, setScope] = useState(initialScope || '')
  const project = scope ? projects.find((p) => p.id === scope) : null
  const [saved, setSaved] = useState(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (scope && !project) return
    if (project) { setSaved(project.instructions || ''); setText(project.instructions || ''); return }
    api.get('/api/settings').then((s) => { const v = s.chat?.system_prompt || ''; setSaved(v); setText(v) })
      .catch((e) => toast(e.message, 'error'))
  }, [scope, project?.id]) // eslint-disable-line
  const dirty = saved !== null && text !== saved
  const save = async () => {
    setBusy(true)
    try {
      if (project) { await api.put(`/api/projects/${project.id}`, { instructions: text }); refreshProjects() }
      else await api.put('/api/settings', { chat: { system_prompt: text } })
      setSaved(text)
      toast('Istruzioni salvate')
    } catch (e) { toast(e.message, 'error') }
    finally { setBusy(false) }
  }
  return (
    <div className="card pad col instructions-card" style={{ marginBottom: 22 }}>
      <div className="row">
        <ScrollText size={16} className="muted" />
        <strong className="grow">Istruzioni</strong>
        <select className="input mem-scope" value={scope} aria-label="Ambito delle istruzioni"
          onChange={(e) => { if (!dirty || confirm('Scartare le modifiche non salvate?')) setScope(e.target.value) }}>
          <option value="">Globali</option>
          {projects.map((p) => <option key={p.id} value={p.id}>Progetto «{p.name}»</option>)}
        </select>
      </div>
      <div className="tiny muted">{project
        ? `Valgono nelle chat del progetto, insieme alle istruzioni globali.${project.instructions_file ? ` Si aggiunge il file ${project.instructions_file}.` : ''}`
        : 'Valgono in tutte le chat, con ogni modello: locali, API e abbonamenti cloud (Claude, ChatGPT, Gemini).'}</div>
      <textarea className="textarea instructions-text" rows={6} maxLength={LIMIT} value={saved === null ? '' : text}
        disabled={saved === null} placeholder={project ? 'Es. «Il codice è in TypeScript; rispondi con i diff».' : 'Es. «Rispondi in italiano, in modo conciso. Sono uno studente di ingegneria meccanica».'}
        onChange={(e) => setText(e.target.value)} />
      <div className="row">
        <span className="tiny faint grow">{text.length.toLocaleString('it-IT')} / {LIMIT.toLocaleString('it-IT')} caratteri</span>
        {dirty && <button className="btn sm ghost" onClick={() => setText(saved)} disabled={busy}>Annulla</button>}
        <button className="btn sm primary" onClick={save} disabled={!dirty || busy}>
          {busy ? <LoaderCircle size={13} className="spin" /> : <Check size={13} />} Salva istruzioni</button>
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ scelta del modello */
function useModelChoices() {
  const { engine, endpoints, providers } = useApp()
  return useMemo(() => {
    const out = []
    if (engine?.status === 'ready') out.push({ value: 'local', label: `Modello locale · ${engine.model_name || 'caricato'}`, group: 'Locale', trusted: true })
    for (const p of providers || []) {
      if (!p.installed) continue
      for (const m of p.models || []) if (m.id) out.push({ value: `cli:${p.id}:${m.id}`, label: `${p.name} · ${m.label}`, group: 'Abbonamenti cloud', trusted: false })
    }
    for (const e of endpoints || []) {
      const local = loopback(e.base_url)
      for (const m of e.models || []) out.push({ value: `api:${e.id}:${m}`, label: `${e.name} · ${m}`, group: local ? 'Connessioni API su questo PC' : 'Connessioni API', trusted: local })
    }
    return out
  }, [engine?.status, engine?.model_name, endpoints, providers])
}

function AddMemoryModal({ folders, defaultFolder, onClose, onStarted }) {
  const { toast } = useApp()
  const choices = useModelChoices()
  const remembered = localStorage.getItem('lumen-memory-model')
  const [model, setModel] = useState(choices.some((c) => c.value === remembered) ? remembered : choices[0]?.value || '')
  const [folder, setFolder] = useState(defaultFolder || '')
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (!model && choices[0]) setModel(choices[0].value) }, [choices, model])
  const groups = [...new Set(choices.map((c) => c.group))]
  const chosen = choices.find((c) => c.value === model)
  const start = async () => {
    setBusy(true)
    try {
      localStorage.setItem('lumen-memory-model', model)
      await api.post('/api/memory/jobs', { text, model, folder })
      onStarted()
    } catch (e) { toast(e.message, 'error'); setBusy(false) }
  }
  return (
    <Modal title="Aggiungi alla memoria" onClose={() => { if (!busy) onClose() }} width={640}
      footer={<><button className="btn" onClick={onClose} disabled={busy}>Annulla</button>
        <button className="btn primary" onClick={start} disabled={!text.trim() || !model || busy}>
          {busy ? <LoaderCircle size={14} className="spin" /> : <Sparkles size={14} />} Prepara la proposta</button></>}>
      <p className="small muted" style={{ marginTop: 0 }}>
        Il modello legge la memoria senza modificarla e propone dove inserire le informazioni. Rivedi la proposta prima di applicarla.
      </p>
      <label className="col">Cosa vuoi che ricordi?
        <textarea className="textarea" autoFocus rows={7} maxLength={LIMIT} value={text} onChange={(e) => setText(e.target.value)}
          placeholder="Es. «Da gennaio mi alleno 3 volte a settimana: lunedì, mercoledì e venerdì. Ho cambiato portatile: ora uso…»" />
      </label>
      <div className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
        <label className="col grow" style={{ minWidth: 220 }}>Modello
          <select className="input" value={model} onChange={(e) => setModel(e.target.value)}>
            {!choices.length && <option value="">Nessun modello disponibile</option>}
            {groups.map((g) => <optgroup key={g} label={g}>
              {choices.filter((c) => c.group === g).map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
            </optgroup>)}
          </select>
        </label>
        <label className="col grow" style={{ minWidth: 200 }}>Ambito
          <select className="input" value={folder} onChange={(e) => setFolder(e.target.value)}>
            <option value="">Lascia decidere al modello</option>
            {folders.map((f) => <option key={f.folder} value={f.folder}>Progetto · {f.folder}</option>)}
          </select>
        </label>
      </div>
      {chosen && <div className={`tiny mem-trust ${chosen.trusted ? 'ok' : ''}`}><Lock size={12} />
        {chosen.trusted ? 'Modello locale: vede anche il file privato e può proporre modifiche anche lì.'
          : 'Modello cloud: non vede il file privato. Non scrivere qui password o dati riservati: usa un modello locale.'}</div>}
      {!choices.length && <div className="tiny muted">Carica un modello locale, collega un abbonamento cloud o aggiungi una connessione API.</div>}
    </Modal>
  )
}

/* ------------------------------------------------------------------ proposte */
function ChangeDiff({ change }) {
  if (change.op === 'replace') {
    return <>
      <pre className="mem-diff old">{change.old}</pre>
      {change.new ? <pre className="mem-diff new">{change.new}</pre> : <div className="tiny muted">Il testo viene eliminato.</div>}
    </>
  }
  if (change.op === 'describe') return <pre className="mem-diff new">{change.description}</pre>
  return <>
    {change.op === 'create' && change.description && <div className="tiny muted">Descrizione: {change.description}</div>}
    {change.after && <div className="tiny muted">Dopo: «{change.after.length > 120 ? change.after.slice(0, 120) + '…' : change.after}»</div>}
    <pre className="mem-diff new">{change.text}</pre>
  </>
}

function ReviewModal({ jobId, onClose, onDone }) {
  const { toast } = useApp()
  const [job, setJob] = useState(null)
  const [picked, setPicked] = useState(new Set())
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    api.get(`/api/memory/jobs/${jobId}`).then((j) => {
      setJob(j)
      setPicked(new Set((j.changes || []).map((c, i) => (c.ok ? i : -1)).filter((i) => i >= 0)))
    }).catch((e) => { toast(e.message, 'error'); onClose() })
  }, [jobId]) // eslint-disable-line
  const toggle = (i) => setPicked((s) => { const n = new Set(s); n.has(i) ? n.delete(i) : n.add(i); return n })
  const apply = async () => {
    setBusy(true)
    try {
      const r = await api.post(`/api/memory/jobs/${jobId}/apply`, { accepted: [...picked] })
      toast(r.failed.length ? `Applicate ${r.applied.length} modifiche, ${r.failed.length} non riuscite: ${r.failed[0].error}` : `Memoria aggiornata (${r.applied.length} modifiche)`,
        r.failed.length ? 'error' : undefined)
      onDone()
    } catch (e) { toast(e.message, 'error'); setBusy(false) }
  }
  const discard = async () => { await api.del(`/api/memory/jobs/${jobId}`).catch(() => {}); onDone() }
  return (
    <Modal title="Rivedi la proposta" onClose={() => { if (!busy) onClose() }} width={760}
      footer={<><button className="btn" onClick={discard} disabled={busy}>Scarta la proposta</button>
        <button className="btn primary" onClick={apply} disabled={!picked.size || busy}>
          {busy ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />} Applica {picked.size || ''} {picked.size === 1 ? 'modifica' : 'modifiche'}</button></>}>
      {!job ? <Loading /> : <div className="col" style={{ gap: 12 }}>
        <div className="small">{job.summary || 'Il modello non ha aggiunto un riepilogo.'}</div>
        <details className="tiny muted"><summary>Le tue informazioni · {job.label}</summary>
          <div style={{ whiteSpace: 'pre-wrap', marginTop: 6 }}>{job.input}</div></details>
        {!job.changes?.length && <div className="empty"><Brain size={26} />Il modello non ha trovato nulla da cambiare.</div>}
        {job.changes?.map((c, i) => (
          <label key={i} className={`mem-change ${c.ok ? '' : 'bad'}`}>
            <input type="checkbox" checked={picked.has(i)} disabled={!c.ok} onChange={() => toggle(i)} />
            <div className="grow col" style={{ gap: 6, minWidth: 0 }}>
              <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                <span className={`badge ${c.op === 'create' ? 'green' : c.op === 'replace' ? 'yellow' : 'blue'}`}>{OP_NAMES[c.op] || c.op}</span>
                {c.private ? <span className="badge outline"><Lock size={11} /> File privato</span> : <code className="small">{c.path}</code>}
              </div>
              {c.reason && <div className="tiny muted">{c.reason}</div>}
              <ChangeDiff change={c} />
              {!c.ok && <div className="tiny" style={{ color: 'var(--danger)' }}>Non applicabile: {c.error}</div>}
            </div>
          </label>
        ))}
      </div>}
    </Modal>
  )
}

function JobCard({ job, onReview, onChanged }) {
  const discard = async () => { await api.del(`/api/memory/jobs/${job.id}`).catch(() => {}); onChanged() }
  return (
    <div className="card mem-job row">
      {job.status === 'running' ? <LoaderCircle size={16} className="spin muted" />
        : job.status === 'ready' ? <Sparkles size={16} style={{ color: 'var(--primary)' }} />
          : <X size={16} style={{ color: 'var(--danger)' }} />}
      <div className="grow" style={{ minWidth: 0 }}>
        <div className="small" style={{ fontWeight: 500 }}>
          {job.status === 'running' ? 'Il modello sta leggendo la memoria…'
            : job.status === 'ready' ? (job.count ? `${job.count} ${job.count === 1 ? 'modifica proposta' : 'modifiche proposte'}` : 'Nessuna modifica necessaria')
              : 'Proposta non riuscita'}
        </div>
        <div className="tiny muted mem-ellipsis">{job.status === 'failed' ? job.error : job.summary || job.input} · {job.label} · {timeAgo(job.created)}</div>
      </div>
      {job.status === 'ready' && <button className="btn sm primary" onClick={() => onReview(job.id)}>Rivedi</button>}
      <button className="icon-btn sm" title={job.status === 'running' ? 'Annulla' : 'Chiudi'} onClick={discard}><X size={14} /></button>
    </div>
  )
}

/* ------------------------------------------------------------------ file */
function HistoryModal({ path, onClose, onRestored }) {
  const { toast } = useApp()
  const [items, setItems] = useState(null)
  const [shown, setShown] = useState(null)
  const priv = path === PRIVATE
  const list = priv ? '/api/memory/private/history' : `/api/memory/history?path=${enc(path)}`
  useEffect(() => { api.get(list).then(setItems).catch((e) => toast(e.message, 'error')) }, [path]) // eslint-disable-line
  const view = async (v) => {
    try { setShown({ id: v.id, ...(await api.get(`${list}${priv ? '?' : '&'}version=${enc(v.id)}`)) }) }
    catch (e) { toast(e.message, 'error') }
  }
  const restore = async (id) => {
    if (!confirm('Ripristinare questa versione? Quella attuale resta nella cronologia.')) return
    try {
      await (priv ? api.post('/api/memory/private/restore', { version: id }) : api.post('/api/memory/restore', { path, version: id }))
      toast('Versione ripristinata'); onRestored()
    } catch (e) { toast(e.message, 'error') }
  }
  return (
    <Modal title={`Cronologia · ${priv ? 'file privato' : path}`} onClose={onClose} width={760}>
      {!items ? <Loading /> : !items.length ? <div className="empty"><History size={26} />Nessuna versione precedente.</div>
        : <div className="mem-history">
          <div className="col" style={{ gap: 2 }}>
            {items.map((v) => (
              <button key={v.id} className={`mem-item ${shown?.id === v.id ? 'on' : ''}`} onClick={() => view(v)}>
                <span className="small">{new Date(v.mtime * 1000).toLocaleString('it-IT')}</span>
                <span className="tiny muted">{timeAgo(v.mtime)} · {fmtBytes(v.size)}</span>
              </button>
            ))}
          </div>
          <div style={{ minWidth: 0 }}>{shown ? <>
            <div className="row"><span className="tiny muted grow">{shown.description}</span>
              <button className="btn sm" onClick={() => restore(shown.id)}><RotateCcw size={13} /> Ripristina</button></div>
            <div className="mem-body"><Markdown text={shown.body} /></div>
          </> : <div className="tiny muted">Scegli una versione per vederla.</div>}</div>
        </div>}
    </Modal>
  )
}

function FileView({ path, folders, projects, onChanged, onDeleted }) {
  const { toast } = useApp()
  const [file, setFile] = useState(null)
  const [edit, setEdit] = useState(null)
  const [busy, setBusy] = useState(false)
  const [history, setHistory] = useState(false)
  const load = () => api.get(`/api/memory/file?path=${enc(path)}`).then(setFile).catch((e) => { toast(e.message, 'error'); setFile(false) })
  useEffect(() => { setFile(null); setEdit(null); load() }, [path]) // eslint-disable-line
  if (file === null) return <div className="card pad"><Loading /></div>
  if (!file) return <div className="card pad empty"><FileText size={26} />File non disponibile.</div>
  const folder = folders.find((f) => f.folder === file.folder)
  const save = async () => {
    setBusy(true)
    try {
      await api.put('/api/memory/file', { path, name: edit.name, description: edit.description, body: edit.body })
      setEdit(null); await load(); onChanged(); toast('File salvato')
    } catch (e) { toast(e.message, 'error') }
    finally { setBusy(false) }
  }
  const remove = async () => {
    if (!confirm(`Eliminare ${path}? Resta nella cronologia e potrai ricrearlo.`)) return
    try { await api.del(`/api/memory/file?path=${enc(path)}`); toast('File eliminato'); onDeleted() }
    catch (e) { toast(e.message, 'error') }
  }
  const link = async (projectId) => {
    try { await api.put(`/api/memory/folders/${enc(file.folder)}`, { project_id: projectId }); onChanged(); toast('Cartella collegata al progetto') }
    catch (e) { toast(e.message, 'error') }
  }
  return (
    <div className="card pad col mem-view">
      {edit ? <>
        <label className="col">Nome<input className="input" value={edit.name} maxLength={200} onChange={(e) => setEdit({ ...edit, name: e.target.value })} /></label>
        <label className="col">Descrizione <span className="tiny muted">una riga: è quello che i modelli vedono nell'indice</span>
          <input className="input" value={edit.description} maxLength={500} onChange={(e) => setEdit({ ...edit, description: e.target.value })} /></label>
        <label className="col">Contenuto
          <textarea className="textarea mem-editor" rows={18} value={edit.body} onChange={(e) => setEdit({ ...edit, body: e.target.value })} /></label>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button className="btn" onClick={() => setEdit(null)} disabled={busy}>Annulla</button>
          <button className="btn primary" onClick={save} disabled={busy}>{busy ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />} Salva</button>
        </div>
      </> : <>
        <div className="row" style={{ alignItems: 'flex-start' }}>
          <div className="grow" style={{ minWidth: 0 }}>
            <h2 className="mem-title">{file.name}</h2>
            <div className="tiny muted"><code>{file.path}</code> · aggiornato {timeAgo(file.mtime)} · {fmtBytes(file.size)}</div>
          </div>
          <button className="icon-btn sm" title="Modifica" onClick={() => setEdit({ name: file.name, description: file.description, body: file.body })}><Pencil size={14} /></button>
          <button className="icon-btn sm" title="Cronologia" onClick={() => setHistory(true)}><History size={14} /></button>
          <button className="icon-btn sm" title="Elimina" onClick={remove}><Trash2 size={14} /></button>
        </div>
        {file.description && <div className="mem-desc small">{file.description}</div>}
        {!file.category && <div className="tiny muted">Nella radice: sempre presente nel prompt di ogni chat.</div>}
        {file.folder && <div className="row tiny muted" style={{ gap: 8, flexWrap: 'wrap' }}>
          <span>Memoria del progetto · collegata a</span>
          <select className="input mem-scope" value={folder?.projects?.[0]?.id || ''} onChange={(e) => link(e.target.value)}>
            <option value="" disabled>nessun progetto di Lumen</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </div>}
        <div className="mem-body">{file.body.trim() ? <Markdown text={file.body} /> : <div className="tiny muted">File vuoto.</div>}</div>
      </>}
      {history && <HistoryModal path={path} onClose={() => setHistory(false)} onRestored={() => { setHistory(false); load(); onChanged() }} />}
    </div>
  )
}

function PrivateView() {
  const { toast } = useApp()
  const [file, setFile] = useState(null)
  const [shown, setShown] = useState(false)
  const [edit, setEdit] = useState(null)
  const [busy, setBusy] = useState(false)
  const [history, setHistory] = useState(false)
  const load = () => api.get('/api/memory/private').then(setFile).catch((e) => { toast(e.message, 'error'); setFile(false) })
  useEffect(() => { load() }, []) // eslint-disable-line
  if (file === null) return <div className="card pad"><Loading /></div>
  if (!file) return <div className="card pad empty"><Lock size={26} />File privato non disponibile.</div>
  const save = async () => {
    setBusy(true)
    try { await api.put('/api/memory/private', { body: edit }); setEdit(null); await load(); toast('File privato salvato') }
    catch (e) { toast(e.message, 'error') }
    finally { setBusy(false) }
  }
  return (
    <div className="card pad col mem-view">
      <div className="row" style={{ alignItems: 'flex-start' }}>
        <div className="grow" style={{ minWidth: 0 }}>
          <h2 className="mem-title row" style={{ gap: 8 }}><Lock size={17} /> File privato</h2>
          <div className="tiny muted">{file.encrypted ? 'Cifrato con il tuo account di Windows' : 'Non cifrato su questo sistema'}
            {file.exists ? ` · aggiornato ${timeAgo(file.mtime)}` : ' · ancora vuoto'}</div>
        </div>
        {!edit && <>
          <button className="icon-btn sm" title={shown ? 'Nascondi' : 'Mostra'} onClick={() => setShown((v) => !v)}>{shown ? <EyeOff size={14} /> : <Eye size={14} />}</button>
          <button className="icon-btn sm" title="Modifica" onClick={() => { setEdit(file.body); setShown(true) }}><Pencil size={14} /></button>
          <button className="icon-btn sm" title="Cronologia" onClick={() => setHistory(true)}><History size={14} /></button>
        </>}
      </div>
      <div className="mem-desc small">Credenziali e dati riservati. Lo leggono solo i modelli locali (e le connessioni API su questo PC);
        i modelli cloud non lo vedono, nemmeno nella cronologia delle chat. Ogni modifica fatta da un modello chiede la tua approvazione.
        Non metterci carte di pagamento, CVV o PIN.</div>
      {edit !== null ? <>
        <textarea className="textarea mem-editor" rows={14} value={edit} placeholder={'## Moodle Unipd\n- URL: https://elearning.unipd.it\n- Username: …\n- Password: …'}
          onChange={(e) => setEdit(e.target.value)} />
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button className="btn" onClick={() => setEdit(null)} disabled={busy}>Annulla</button>
          <button className="btn primary" onClick={save} disabled={busy}>{busy ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />} Salva</button>
        </div>
      </> : <div className="mem-body">{!file.body.trim() ? <div className="tiny muted">Vuoto. Premi la matita per aggiungere qualcosa.</div>
        : shown ? <Markdown text={file.body} />
          : <button className="btn sm" onClick={() => setShown(true)}><Eye size={13} /> Mostra il contenuto</button>}</div>}
      {history && <HistoryModal path={PRIVATE} onClose={() => setHistory(false)} onRestored={() => { setHistory(false); load() }} />}
    </div>
  )
}

function NewFileModal({ folders, onClose, onCreated }) {
  const { toast } = useApp()
  const [dir, setDir] = useState('topics')
  const [custom, setCustom] = useState('')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [body, setBody] = useState('')
  const [busy, setBusy] = useState(false)
  const slug = name.trim().toLocaleLowerCase('it-IT').normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')
  const base = dir === '__custom' ? custom.trim().replace(/^\/+|\/+$/g, '') : dir
  const path = slug ? `${base ? base + '/' : ''}${slug}.md` : ''
  const create = async () => {
    setBusy(true)
    try { await api.put('/api/memory/file', { path, name: name.trim(), description, body, create: true }); onCreated(path) }
    catch (e) { toast(e.message, 'error'); setBusy(false) }
  }
  return (
    <Modal title="Nuovo file di memoria" onClose={() => { if (!busy) onClose() }} width={640}
      footer={<><button className="btn" onClick={onClose} disabled={busy}>Annulla</button>
        <button className="btn primary" onClick={create} disabled={!path || busy}>Crea file</button></>}>
      <div className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
        <label className="col grow" style={{ minWidth: 200 }}>Cartella
          <select className="input" value={dir} onChange={(e) => setDir(e.target.value)}>
            <option value="">Radice (sempre nel prompt)</option>
            <option value="topics">Argomenti (topics)</option>
            <option value="areas">Aree (areas)</option>
            <option value="people">Persone (people)</option>
            {folders.map((f) => <option key={f.folder} value={`projects/${f.folder}`}>Progetto · {f.folder}</option>)}
            <option value="__custom">Altra cartella…</option>
          </select>
        </label>
        {dir === '__custom' && <label className="col grow" style={{ minWidth: 200 }}>Percorso
          <input className="input" value={custom} placeholder="es. projects/Nuovo progetto" onChange={(e) => setCustom(e.target.value)} /></label>}
        <label className="col grow" style={{ minWidth: 200 }}>Nome
          <input className="input" autoFocus value={name} maxLength={120} placeholder="es. palestra" onChange={(e) => setName(e.target.value)} /></label>
      </div>
      <label className="col">Descrizione <span className="tiny muted">una riga: cosa contiene, per l'indice</span>
        <input className="input" value={description} maxLength={500} onChange={(e) => setDescription(e.target.value)} /></label>
      <label className="col">Contenuto
        <textarea className="textarea mem-editor" rows={10} value={body} placeholder="- un fatto per riga" onChange={(e) => setBody(e.target.value)} /></label>
      {path && <div className="tiny muted">Verrà creato <code>{path}</code></div>}
    </Modal>
  )
}

/* ------------------------------------------------------------------ pagina */
function Group({ id, title, count, open, onToggle, extra, project, children }) {
  return (
    <div className="mem-group">
      <button className={`mem-group-h ${project ? 'project' : ''}`} onClick={() => onToggle(id)} aria-expanded={open}>
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        {project && <FolderOpen size={13} />}
        <span className="grow mem-ellipsis">{title}</span>{extra}<span className="tiny faint">{count}</span>
      </button>
      {open && children}
    </div>
  )
}

export default function MemoryPage({ projectId, selectedId }) {
  const { projects, toast, refreshProjects } = useApp()
  const [data, setData] = useState(null)
  const [selected, setSelected] = useState(selectedId || null)
  const [query, setQuery] = useState('')
  const [hits, setHits] = useState(null)
  const [searching, setSearching] = useState(false)
  const [jobs, setJobs] = useState([])
  const [dialog, setDialog] = useState(null)
  const [menu, setMenu] = useState(false)
  const [toggled, setToggled] = useState(new Set())
  const upload = useRef(null)
  const linkedFolder = projectId ? projects.find((p) => p.id === projectId)?.memory_folder : null

  const load = () => api.get('/api/memory/files').then(setData).catch((e) => toast(e.message, 'error'))
  const loadJobs = () => api.get('/api/memory/jobs').then(setJobs).catch(() => {})
  useEffect(() => { load(); loadJobs() }, []) // eslint-disable-line
  const running = jobs.some((j) => j.status === 'running')
  useEffect(() => {
    if (!running) return
    const t = setInterval(loadJobs, 2000)
    return () => clearInterval(t)
  }, [running]) // eslint-disable-line
  useEffect(() => {
    if (selected || !data?.files?.length) return
    const own = linkedFolder && data.files.filter((f) => f.folder === linkedFolder)
    setSelected((own?.find((f) => f.path.endsWith('/index.md')) || own?.[0] || data.files[0]).path)
  }, [data]) // eslint-disable-line

  const term = query.trim().toLocaleLowerCase()
  const submitted = hits?.term === query.trim() ? hits.paths : null
  const visible = (f) => !term || [f.name, f.description, f.path].some((v) => v.toLocaleLowerCase().includes(term)) || submitted?.has(f.path)
  const files = (data?.files || []).filter(visible)
  const groups = useMemo(() => {
    const out = []
    const root = files.filter((f) => !f.category)
    if (root.length) out.push({ id: 'root', title: 'Sempre nel prompt', files: root })
    const cats = [...new Set(files.filter((f) => f.category && !f.folder).map((f) => f.category))]
      .sort((a, b) => (a === 'projects') - (b === 'projects') || a.localeCompare(b))
    for (const c of cats) out.push({ id: `cat:${c}`, title: CATEGORY_NAMES[c] || c, files: files.filter((f) => f.category === c && !f.folder) })
    for (const folder of data?.folders || []) {
      const inside = files.filter((f) => f.folder === folder.folder)
      if (inside.length || !term) out.push({ id: `p:${folder.folder}`, title: folder.folder, files: inside, folder })
    }
    return out
  }, [files, data, term]) // eslint-disable-line
  const isOpen = (g) => {
    const def = !g.folder || Boolean(term) || g.folder.folder === linkedFolder || g.files.some((f) => f.path === selected)
    return toggled.has(g.id) ? !def : def
  }
  const toggle = (id) => setToggled((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n })

  const search = async (e) => {
    e.preventDefault()
    if (!query.trim() || searching) return
    setSearching(true)
    try {
      const found = await api.get(`/api/memory/search?q=${enc(query.trim())}`)
      setHits({ term: query.trim(), paths: new Set(found.map((f) => f.path)) })
      if (found[0]) setSelected(found[0].path)
    } catch (err) { toast(err.message, 'error') }
    finally { setSearching(false) }
  }
  const importZip = async (file) => {
    if (!file) return
    const fd = new FormData()
    fd.append('file', file, file.name)
    try {
      const r = await api.form('/api/memory/import', fd)
      toast(`Importati ${r.created} file nuovi, ${r.updated} aggiornati${r.skipped ? `, ${r.skipped} saltati` : ''}${r.linked.length ? ` · collegati ${r.linked.length} progetti` : ''}`)
      load(); refreshProjects()
    } catch (e) { toast(e.message, 'error') }
  }
  const folders = data?.folders || []
  const shownJobs = jobs.filter((j) => j.status !== 'applied' && j.status !== 'discarded')
  return (
    <div className="page"><div className="page-inner" style={{ maxWidth: 1100 }}>
      <div className="row"><h1 className="page-h1 grow">Memoria</h1>
        <button className="btn primary" onClick={() => setDialog({ kind: 'add' })}><Sparkles size={15} /> Aggiungi alla memoria</button>
        <button className="btn" onClick={() => setDialog({ kind: 'new' })}><Plus size={15} /> Nuovo file</button>
        <div style={{ position: 'relative' }}>
          <button className="icon-btn" title="Altro" onClick={() => setMenu((m) => !m)}><MoreHorizontal size={16} /></button>
          <Popover open={menu} onClose={() => setMenu(false)} style={{ right: 0, top: 38, width: 240, padding: 6 }}>
            <button className="menu-item" onClick={() => { setMenu(false); upload.current?.click() }}><Upload size={14} /> Importa memoria (.zip)</button>
            <button className="menu-item" onClick={() => { setMenu(false); api.post('/api/memory/open-folder').catch((e) => toast(e.message, 'error')) }}>
              <FolderOpen size={14} /> Apri la cartella</button>
          </Popover>
          <input ref={upload} type="file" accept=".zip" hidden onChange={(e) => { importZip(e.target.files?.[0]); e.target.value = '' }} />
        </div>
      </div>
      <p className="page-sub">Le istruzioni sono sempre nel prompt. La memoria è fatta di file, uno per argomento: ogni modello riceve l'indice e apre quelli che gli servono, anche quelli degli altri progetti.</p>
      <InstructionsCard initialScope={projectId || ''} projects={projects} refreshProjects={refreshProjects} toast={toast} />
      {shownJobs.length > 0 && <div className="col" style={{ gap: 8, marginBottom: 18 }}>
        {shownJobs.map((j) => <JobCard key={j.id} job={j} onReview={(id) => setDialog({ kind: 'review', id })} onChanged={loadJobs} />)}
      </div>}
      <div className="section-title"><Brain size={15} /> Ricordi {data && <span className="tiny faint">{data.files.length} file</span>}</div>
      {!data ? <Loading /> : <div className="mem-layout">
          <div className="card mem-list">
            <form className="row mem-search" onSubmit={search}>
              <input className="input grow" type="search" maxLength={4000} aria-label="Cerca nella memoria"
                placeholder="Filtra o cerca…" value={query} onChange={(e) => setQuery(e.target.value)} />
              <button type="submit" className="icon-btn sm" title="Cerca anche nel contenuto e per significato" disabled={!query.trim() || searching}>
                {searching ? <LoaderCircle size={14} className="spin" /> : <Search size={14} />}</button>
            </form>
            {!term && <button className={`mem-item mem-private ${selected === PRIVATE ? 'on' : ''}`} onClick={() => setSelected(PRIVATE)}>
              <span className="row" style={{ gap: 6 }}><Lock size={13} /><span className="mem-name grow">File privato</span></span>
              <span className="tiny muted">Solo modelli locali · cifrato</span>
            </button>}
            {!groups.length && <div className="tiny muted" style={{ padding: 12 }}>Nessun file corrisponde. Premi Invio per cercare nel contenuto.</div>}
            {groups.map((g, i) => <div key={g.id}>
              {g.folder && !groups[i - 1]?.folder && <div className="mem-section">Progetti</div>}
              <Group id={g.id} title={g.title} count={g.files.length} open={isOpen(g)} onToggle={toggle} project={Boolean(g.folder)}
                extra={g.folder?.projects?.length ? <span className="badge outline">{g.folder.projects[0].name}</span> : null}>
                {g.folder?.description && <div className="tiny muted mem-folder-desc">{g.folder.description}</div>}
                {g.files.map((f) => (
                  <button key={f.path} className={`mem-item ${selected === f.path ? 'on' : ''}`} onClick={() => setSelected(f.path)}>
                    <span className="row" style={{ gap: 6 }}><span className="mem-name grow mem-ellipsis">{f.name}</span>
                      <span className="tiny faint">{timeAgo(f.mtime)}</span></span>
                    {f.description && <span className="tiny muted mem-ellipsis">{f.description}</span>}
                  </button>
                ))}
              </Group>
            </div>)}
          </div>
          {selected === PRIVATE ? <PrivateView />
            : selected && data.files.some((f) => f.path === selected)
            ? <FileView key={selected} path={selected} folders={folders} projects={projects} onChanged={() => { load(); refreshProjects() }}
              onDeleted={() => { setSelected(null); load() }} />
            : <div className="card pad empty"><FileText size={26} />{data.files.length ? "Scegli un file dall'elenco."
              : 'La memoria è vuota. Usa «Aggiungi alla memoria», crea un file o importa lo zip esportato da Claude.'}</div>}
        </div>}
      {dialog?.kind === 'add' && <AddMemoryModal folders={folders} defaultFolder={linkedFolder || ''} onClose={() => setDialog(null)}
        onStarted={() => { setDialog(null); loadJobs(); toast('Il modello sta preparando la proposta') }} />}
      {dialog?.kind === 'review' && <ReviewModal jobId={dialog.id} onClose={() => setDialog(null)}
        onDone={() => { setDialog(null); loadJobs(); load() }} />}
      {dialog?.kind === 'new' && <NewFileModal folders={folders} onClose={() => setDialog(null)}
        onCreated={(path) => { setDialog(null); setSelected(path); load(); toast('File creato') }} />}
    </div></div>
  )
}
