import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import {
  ArrowLeft, BookOpen, Check, ChevronDown, ChevronLeft, ChevronRight, Circle, CircleDot, FilePlus2, FileMinus2, FilePen, FileText, Folder,
  ArrowDown, ArrowUp, CloudDownload, GitPullRequest, ExternalLink, FolderOpen, GitBranch, GitCommitHorizontal, Globe, MessageSquarePlus, MessageSquare, Send, Trash2, SearchCheck, ListChecks, MemoryStick, RefreshCw, Undo2, X,
} from 'lucide-react'
import { api, fmtBytes, timeAgo } from './api'
import Markdown from './Markdown'
import { Modal, Switch } from './ui'
import { useApp } from './store'
import { archiveAssetUrl, originalDocumentUrl, sourceLocation } from './chatSources'
import DocumentMedia from './DocumentMedia'
import OpenInMenu from './OpenInMenu'
import OfficePreview, { OFFICE_FILE, OfficeActions } from './OfficePreview'
import GitHubReviewDialog from './GitHubReviewDialog'
import WebResearchHistory, { WebSourceLink } from './WebResearchHistory'

/* ------------------------------------------------------------------ avanzamento */
function PlanView({ plan, running }) {
  if (!plan?.length) return (
    <div className="act-empty"><ListChecks size={26} />
      <div>Quando il compito richiede più passaggi, qui compare il piano con l'avanzamento.</div>
      <div className="tiny faint">Con i modelli locali serve almeno uno strumento attivo; Claude e Codex lo mostrano da soli.</div>
    </div>
  )
  const done = plan.filter((p) => p.status === 'completed').length
  return (
    <div className="plan">
      <div className="plan-bar"><div style={{ width: `${(done / plan.length) * 100}%` }} /></div>
      <div className="tiny muted" style={{ margin: '6px 0 10px' }}>{done} di {plan.length} completati</div>
      {plan.map((p, i) => (
        <div key={i} className={`plan-item ${p.status}`}>
          {p.status === 'completed' ? <Check size={14} /> : p.status === 'in_progress'
            ? <CircleDot size={14} className={running ? 'pulse' : ''} /> : <Circle size={14} />}
          <span>{p.content}</span>
        </div>
      ))}
    </div>
  )
}

/* ------------------------------------------------------------------ file */
function buildTree(files) {
  const root = { dirs: {}, files: [] }
  for (const f of files) {
    const parts = f.path.split('/')
    let node = root
    for (const d of parts.slice(0, -1)) node = node.dirs[d] ||= { dirs: {}, files: [] }
    node.files.push({ ...f, name: parts.at(-1) })
  }
  return root
}

function TreeNode({ node, depth, onOpen, changed }) {
  const [open, setOpen] = useState(() => new Set(depth < 1 ? Object.keys(node.dirs) : []))
  return (
    <>
      {Object.entries(node.dirs).sort(([a], [b]) => a.localeCompare(b)).map(([name, child]) => (
        <div key={name}>
          <div className="tree-row" style={{ paddingLeft: 8 + depth * 14 }} onClick={() => setOpen((s) => { const n = new Set(s); n.has(name) ? n.delete(name) : n.add(name); return n })}>
            {open.has(name) ? <ChevronDown size={13} className="faint" /> : <ChevronRight size={13} className="faint" />}
            {open.has(name) ? <FolderOpen size={14} className="muted" /> : <Folder size={14} className="muted" />}
            <span className="ellipsis">{name}</span>
          </div>
          {open.has(name) && <TreeNode node={child} depth={depth + 1} onOpen={onOpen} changed={changed} />}
        </div>
      ))}
      {node.files.map((f) => (
        <div key={f.path} className="tree-row" style={{ paddingLeft: 22 + depth * 14 }} onClick={() => onOpen(f.path)} title={f.path}>
          <FileText size={14} className="muted" />
          <span className="ellipsis grow">{f.name}</span>
          {changed.has(f.path) && <span className="dot green" title="Modificato in questa chat" />}
          <span className="tiny faint">{fmtBytes(f.size)}</span>
        </div>
      ))}
    </>
  )
}

function Preview({ chatId, path, onBack, startPage = 1, sha256 }) {
  const [page, setPage] = useState(startPage)
  const [response, setResponse] = useState(null)
  const isPdf = /\.pdf$/i.test(path)
  const isOffice = OFFICE_FILE.test(path)
  const record = response?.page === page ? response : null
  const p = record?.file
  const err = record?.error
  const pageCount = response?.file?.page_count
  useEffect(() => {
    if (isOffice) return undefined
    const request = new AbortController()
    const query = new URLSearchParams({ path })
    if (isPdf) query.set('page', page)
    if (sha256) query.set('sha256', sha256)
    api.get(`/api/chats/${chatId}/workspace/file?${query}`, { signal: request.signal })
      .then((file) => { if (!request.signal.aborted) setResponse({ page, file }) })
      .catch((e) => { if (!request.signal.aborted) setResponse({ page, error: e.message }) })
    return () => request.abort()
  }, [chatId, path, isPdf, isOffice, page, sha256])
  const isMd = /\.(md|markdown)$/i.test(path)
  const isHtml = /\.html?$/i.test(path)
  return (
    <div className="preview">
      <div className="preview-head">
        {onBack && <button className="icon-btn sm" title="Indietro" onClick={onBack}><ArrowLeft size={14} /></button>}
        <span className="ellipsis mono small grow" title={path}>{path}</span>
        {isOffice && <OfficeActions chatId={chatId} path={path} compact />}
        {!isOffice && (!sha256 || p) && <button className="btn sm ghost" onClick={() => api.post(`/api/chats/${chatId}/workspace/reveal`, { path })}>
          Mostra nella cartella
        </button>}
      </div>
      {pageCount > 0 && <form className="preview-pagination" onSubmit={(event) => {
        event.preventDefault()
        const target = Number(new FormData(event.currentTarget).get('page'))
        if (Number.isInteger(target) && target >= 1 && target <= pageCount) setPage(target)
      }}>
        <button type="button" className="icon-btn sm" aria-label="Pagina precedente" disabled={!record || page <= 1}
          onClick={() => setPage(page - 1)}><ChevronLeft size={15} /></button>
        <span className="small muted">Pagina</span>
        <input key={page} className="input preview-page-number" type="number" aria-label="Numero di pagina"
          name="page" min={1} max={pageCount} defaultValue={page} required disabled={!record} />
        <span className="small muted">di {pageCount}</span>
        <button type="submit" className="btn sm ghost" disabled={!record}>Vai</button>
        <button type="button" className="icon-btn sm" aria-label="Pagina successiva" disabled={!record || page >= pageCount}
          onClick={() => setPage(page + 1)}><ChevronRight size={15} /></button>
        {p?.ocr && <span className="badge outline">OCR</span>}
      </form>}
      {isOffice && <div className="office-preview-box"><OfficePreview chatId={chatId} path={path} /></div>}
      {err && <div className="small" role="alert" style={{ color: 'var(--danger)', padding: 12 }}>{err}</div>}
      {!isOffice && !p && !err && <div className="tiny muted" style={{ padding: 12 }}>Caricamento…</div>}
      {p?.kind === 'image' && <div style={{ padding: 12 }}><img src={p.data} alt={path} style={{ maxWidth: '100%', borderRadius: 8 }} /></div>}
      {p?.kind === 'text' && isHtml && <iframe title={path} className="html-frame" sandbox="allow-scripts" srcDoc={p.text} />}
      {p?.kind === 'text' && isMd && <div style={{ padding: '4px 14px' }}><Markdown text={p.text} /></div>}
      {p?.kind === 'text' && !isMd && !isHtml && <pre className="preview-code">{p.text}</pre>}
      {p?.kind === 'document' && <pre className="preview-code" style={{ whiteSpace: 'pre-wrap' }}>
        {p.text || 'Nessun testo rilevato.'}
      </pre>}
      {p?.kind === 'binary' && <div className="act-empty"><FileText size={24} /><div>Anteprima non disponibile ({fmtBytes(p.size)}).</div></div>}
    </div>
  )
}

export function WorkspaceFileDialog({ chatId, file, onClose }) {
  return <Modal title={file.name} onClose={onClose} className="modal-fixed-actions" width={720}
    footer={<button className="btn primary" onClick={onClose}>Chiudi</button>}>
    <Preview key={file.path} chatId={chatId} path={file.path} startPage={file.page} sha256={file.sha256} />
  </Modal>
}

function FilesView({ chatId, tick, changedPaths }) {
  const [data, setData] = useState(null)
  const [open, setOpen] = useState(null)
  const load = useCallback(() => { if (chatId) api.get(`/api/chats/${chatId}/workspace`).then(setData).catch(() => setData({ files: [] })) }, [chatId])
  useEffect(() => { load() }, [load, tick])
  const tree = useMemo(() => buildTree(data?.files || []), [data])
  if (!chatId) return <div className="act-empty"><Folder size={26} /><div>La cartella di lavoro viene creata con il primo messaggio.</div></div>
  if (open) return <Preview chatId={chatId} path={open} onBack={() => setOpen(null)} />
  return (
    <div>
      <div className="act-toolbar">
        <span className="tiny muted ellipsis grow mono" title={data?.root}>{data?.root || ''}</span>
        <button className="icon-btn sm" title="Aggiorna" onClick={load}><RefreshCw size={13} /></button>
        <OpenInMenu chatId={chatId} />
      </div>
      {data && data.files.length === 0 && <div className="act-empty"><Folder size={26} /><div>Cartella vuota. Allega file o chiedi al modello di crearne.</div></div>}
      {data && data.files.length > 0 && <div className="tree"><TreeNode node={tree} depth={0} onOpen={setOpen} changed={changedPaths} /></div>}
    </div>
  )
}

/* ------------------------------------------------------------------ git */
const FENCE = '`'.repeat(3)
const GIT_KIND = {
  untracked: { label: 'Nuovo', cls: 'green', letter: 'U' },
  added: { label: 'Aggiunto', cls: 'green', letter: 'A' },
  modified: { label: 'Modificato', cls: 'blue', letter: 'M' },
  renamed: { label: 'Rinominato', cls: 'blue', letter: 'R' },
  copied: { label: 'Copiato', cls: 'blue', letter: 'C' },
  deleted: { label: 'Eliminato', cls: 'red', letter: 'D' },
  conflict: { label: 'Conflitto', cls: 'red', letter: '!' },
}

/** Testo della richiesta di code review con il diff delle modifiche non registrate della cartella di lavoro. */
export async function gitReviewPrompt(chatId, focus = '') {
  const r = await api.get(`/api/chats/${chatId}/git/review`)
  const omitted = r.omitted.length ? `\n\nFile esclusi per lunghezza: ${r.omitted.join(', ')}.` : ''
  const extra = focus.trim() ? `\n\nConcentrati su: ${focus.trim()}` : ''
  return `Fai una code review delle modifiche non ancora registrate nella cartella di lavoro (ramo ${r.branch}, ${r.files} file). Segnala bug, rischi e miglioramenti in ordine di gravità, citando file e righe. Non modificare i file.${extra}${omitted}\n\n${FENCE}diff\n${r.diff}\n${FENCE}`
}

function WorktreeBar({ chatId, running, onChanged }) {
  const { toast } = useApp()
  const [info, setInfo] = useState(null)
  const [busy, setBusy] = useState(false)
  const load = useCallback(() => {
    api.get(`/api/chats/${chatId}/worktree`).then(setInfo).catch(() => setInfo(null))
  }, [chatId])
  useEffect(() => { load() }, [load, onChanged.tick])
  const call = async (fn, message) => {
    setBusy(true)
    try { const next = await fn(); setInfo(next); onChanged.reload(); if (message) toast(typeof message === 'function' ? message(next) : message) }
    catch (e) { toast(e.message, 'error') } finally { setBusy(false) }
  }
  if (!info || (!info.available && !info.worktree)) return null
  const tree = info.worktree
  if (!tree) return (
    <div className="worktree-bar">
      <GitBranch size={14} className="muted" />
      <span className="tiny muted grow">Lavora su un ramo separato: la cartella del progetto resta intatta finché non unisci.</span>
      <button className="btn sm" disabled={busy || running} title="Crea un worktree dall’ultimo commit del progetto"
        onClick={() => call(() => api.post(`/api/chats/${chatId}/worktree`), 'Worktree creato: la chat ora lavora sul suo ramo')}>
        Crea worktree</button>
    </div>
  )
  const remove = async () => {
    let force = false
    if (tree.dirty) {
      if (!confirm('Il worktree contiene modifiche non registrate che andranno perse. Rimuoverlo comunque?')) return
      force = true
    } else if (!confirm(`Rimuovere il worktree? Il ramo ${tree.branch} e i suoi commit restano nel repository.`)) return
    call(() => api.del(`/api/chats/${chatId}/worktree?force=${force}`), 'Worktree rimosso: la chat torna nella cartella del progetto')
  }
  return (
    <div className="worktree-bar on">
      <GitBranch size={14} style={{ color: 'var(--primary)' }} />
      <div className="grow" style={{ minWidth: 0 }}>
        <div className="small ellipsis mono" title={tree.path}>{tree.branch}</div>
        <div className="tiny muted">{tree.missing ? 'Cartella del worktree non trovata'
          : `Worktree da ${tree.base_branch || tree.base_commit.slice(0, 7)} · ${tree.ahead || 0} commit da unire${tree.dirty ? ' · modifiche non registrate' : ''}`}</div>
      </div>
      {!tree.missing && <button className="btn sm primary" disabled={busy || running || tree.dirty || !tree.ahead}
        title={tree.dirty ? 'Fai prima un commit delle modifiche' : 'Unisci il ramo nella cartella del progetto'}
        onClick={() => { if (confirm(`Unire ${tree.ahead} commit di ${tree.branch} nella cartella del progetto?`)) call(() => api.post(`/api/chats/${chatId}/worktree/merge`), (r) => `Uniti ${r.merged.commits} commit in ${r.merged.into}`) }}>
        Unisci</button>}
      <button className="btn sm ghost" disabled={busy || running} onClick={remove}>Rimuovi</button>
    </div>
  )
}

const SEVERITY = { alta: 'red', media: 'yellow', bassa: 'blue' }

/** Revisione del modello locale sulle modifiche non registrate; le segnalazioni diventano commenti sul diff. */
function ReviewCard({ chatId, tick, running }) {
  const { toast } = useApp()
  const comments = useContext(DiffComments)
  const [state, setState] = useState(null)
  const [open, setOpen] = useState(true)
  const [scope, setScope] = useState('changes')
  const load = useCallback(() => { api.get(`/api/chats/${chatId}/review`).then(setState).catch(() => setState(null)) }, [chatId])
  useEffect(() => { load() }, [load, tick])
  useEffect(() => {
    if (!state?.running) return undefined
    const t = setInterval(load, 3000)
    return () => clearInterval(t)
  }, [state?.running, load])
  if (!state) return null
  const busy = state.running
  const findings = state.status === 'done' ? state.findings || [] : []
  const comment = (f) => comments?.add({ path: f.path, line: f.line, side: 'new', code: '', text: `[${f.severity}] ${f.text}` })
  return (
    <div className="review-card">
      <div className="row" style={{ gap: 8 }}>
        <SearchCheck size={14} className="muted" />
        <b className="small grow">Revisione del modello</b>
        <label className="row tiny muted" style={{ gap: 6 }} title="Dopo ogni risposta che modifica file, il modello locale rivede il diff">
          Automatica <Switch on={state.auto} onChange={async (auto) => setState(await api.put(`/api/chats/${chatId}/review`, { auto }))} /></label>
        <select className="input sm" style={{ width: 'auto' }} value={scope} aria-label="Cosa rivedere" disabled={busy}
          onChange={(e) => setScope(e.target.value)} title="Modifiche: solo ciò che non è ancora registrato. Ramo: tutto il lavoro del ramo rispetto a main, come una pull request">
          <option value="changes">Modifiche</option><option value="branch">Ramo</option></select>
        <button className="btn sm ghost" disabled={busy || running} title={scope === 'branch' ? 'Rivedi tutto il ramo rispetto al ramo di partenza' : 'Rivedi ora le modifiche non registrate'} onClick={async () => {
          setState({ ...state, running: true })
          try { const res = await api.post(`/api/chats/${chatId}/review`, { scope }); setState(res); if (res.status === 'error') toast(res.error, 'error') }
          catch (e) { toast(e.message, 'error'); load() }
        }}><RefreshCw size={13} className={busy ? 'spin' : ''} /> {busy ? 'In corso…' : 'Rivedi'}</button>
      </div>
      {state.status === 'error' && !busy && <div className="tiny" style={{ color: 'var(--danger)' }}>{state.error}</div>}
      {state.status === 'done' && !busy && <>
        <button type="button" className="review-summary tiny" onClick={() => setOpen(!open)} aria-expanded={open}>
          {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          <span className="grow">{findings.length ? (findings.length === 1 ? "1 segnalazione" : `${findings.length} segnalazioni`) : 'Nessun problema trovato'} · {state.scope === 'branch' ? `ramo rispetto a ${state.base}` : 'modifiche'} · {state.model} · {timeAgo(state.finished)}</span>
        </button>
        {open && <>
          {state.summary && <div className="small muted">{state.summary}</div>}
          {findings.map((f, i) => (
            <div key={i} className="review-finding">
              <span className={`badge ${SEVERITY[f.severity] || ''}`}>{f.severity}</span>
              <div className="grow col" style={{ gap: 2 }}>
                <span className="mono tiny muted">{f.path}:{f.line}</span>
                <span className="small">{f.text}</span>
              </div>
              {comments && <button className="icon-btn sm" title="Aggiungi ai commenti da inviare al modello" aria-label="Aggiungi ai commenti"
                onClick={() => { comment(f); toast('Aggiunto ai commenti') }}><MessageSquarePlus size={13} /></button>}
            </div>
          ))}
          {findings.length > 1 && comments && <button className="btn sm ghost" style={{ alignSelf: 'flex-start' }}
            onClick={() => { findings.forEach(comment); toast(`${findings.length} segnalazioni aggiunte ai commenti`) }}>
            <MessageSquarePlus size={13} /> Aggiungi tutte ai commenti</button>}
          {state.scope === 'branch' && <button className="btn sm ghost" style={{ alignSelf: 'flex-start' }}
            title="Pubblica la revisione come commenti sulla pull request aperta di questo ramo su GitHub" onClick={async () => {
              if (!confirm(`Pubblicare questa revisione (${findings.length} segnalazioni) sulla pull request del ramo ${state.branch} su GitHub? Sarà visibile a chi può vedere il repository.`)) return
              try { const res = await api.post(`/api/chats/${chatId}/review/publish`); toast(`Revisione pubblicata sulla PR #${res.number}`); if (res.url) window.open(res.url, '_blank', 'noopener,noreferrer') }
              catch (e) { toast(e.message, 'error') }
            }}><GitPullRequest size={13} /> Pubblica sulla PR</button>}
        </>}
      </>}
    </div>
  )
}

/** Pull request del ramo: creata direttamente con GitHub CLI o un token, altrimenti la pagina web già compilata. */
function PullRequestDialog({ chatId, info, onClose }) {
  const { toast } = useApp()
  const [title, setTitle] = useState(info.title || '')
  const [body, setBody] = useState(info.body || '')
  const [draft, setDraft] = useState(false)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(null)
  const open = (url) => window.open(url, '_blank', 'noopener,noreferrer')
  const create = async () => {
    setBusy(true)
    try {
      const res = await api.post(`/api/chats/${chatId}/git/pull-request`, { title, body, draft })
      if (res.created) { setDone(res); toast('Pull request creata') }
      else { if (res.reason) toast(res.reason); open(res.url); onClose() }
    } catch (e) { toast(e.message, 'error') } finally { setBusy(false) }
  }
  const host = info.kind === 'gitlab' ? 'GitLab' : 'GitHub'
  return (
    <Modal title={info.kind === 'gitlab' ? 'Merge request' : 'Pull request'} width={560} onClose={onClose} footer={done
      ? <><button className="btn" onClick={onClose}>Chiudi</button><button className="btn primary" onClick={() => open(done.url)}><ExternalLink size={14} /> Apri su {host}</button></>
      : <><button className="btn ghost" onClick={onClose}>Annulla</button>
        <button className="btn primary" disabled={busy || !title.trim()} onClick={create}>
          {info.direct ? <><GitPullRequest size={14} /> {busy ? 'Creazione…' : 'Crea pull request'}</> : <><ExternalLink size={14} /> Continua su {host}</>}</button></>}>
      {done ? <div className="col" style={{ gap: 8 }}>
        <div className="row" style={{ gap: 8 }}><Check size={16} style={{ color: 'var(--primary)' }} /> <b>Pull request creata{draft ? ' come bozza' : ''}</b></div>
        <a className="mono small" href={done.url} target="_blank" rel="noopener noreferrer">{done.url}</a>
      </div> : <div className="col" style={{ gap: 10 }}>
        <div className="small muted"><span className="mono">{info.branch}</span> → <span className="mono">{info.base}</span>
          {info.commits ? ` · ${info.commits} commit` : ''}</div>
        <label className="col" style={{ gap: 4 }}><span className="tiny muted">Titolo</span>
          <input className="input" value={title} autoFocus onChange={(e) => setTitle(e.target.value)} /></label>
        <label className="col" style={{ gap: 4 }}><span className="tiny muted">Descrizione</span>
          <textarea className="input" rows={7} value={body} onChange={(e) => setBody(e.target.value)} style={{ resize: 'vertical', minHeight: 140 }} /></label>
        {info.direct ? <label className="row small" style={{ gap: 8 }}><input type="checkbox" checked={draft} onChange={(e) => setDraft(e.target.checked)} /> Crea come bozza</label>
          : <div className="tiny muted">{info.kind === 'github'
            ? <>Per crearla direttamente da Lumen installa GitHub CLI (<span className="mono">winget install GitHub.cli</span>, poi <span className="mono">gh auth login</span>) o imposta la variabile <span className="mono">GH_TOKEN</span>. Intanto si apre la pagina di GitHub già compilata.</>
            : 'Si apre la pagina di GitLab già compilata.'}</div>}
      </div>}
    </Modal>
  )
}

function GitView({ chatId, tick, running, onReview }) {
  const { toast } = useApp()
  const [state, setState] = useState(null)
  const [open, setOpen] = useState(null)
  const [diff, setDiff] = useState(null)
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [pr, setPr] = useState(null)
  const [githubReview, setGithubReview] = useState(false)
  const load = useCallback(() => {
    if (!chatId) return
    api.get(`/api/chats/${chatId}/git`).then(setState).catch((e) => setState({ error: e.message }))
  }, [chatId])
  useEffect(() => { load() }, [load, tick])
  useEffect(() => {
    if (!open) { setDiff(null); return }
    let active = true
    setDiff(null)
    api.get(`/api/chats/${chatId}/git/diff?path=${encodeURIComponent(open)}`)
      .then((d) => { if (active) setDiff(d) }).catch((e) => { if (active) setDiff({ error: e.message }) })
    return () => { active = false }
  }, [chatId, open, tick])
  const act = async (fn, done) => {
    setBusy(true)
    try { setState(await fn()); done?.() } catch (e) { toast(e.message, 'error') } finally { setBusy(false) }
  }
  const review = async () => {
    setBusy(true)
    try {
      await onReview(await gitReviewPrompt(chatId))
    } catch (e) { toast(e.message, 'error') } finally { setBusy(false) }
  }
  const commit = () => act(() => api.post(`/api/chats/${chatId}/git/commit`, { message }), () => { setMessage(''); setOpen(null); toast('Commit registrato') })
  const discard = (f) => {
    const isNew = f.status === 'untracked' || f.status === 'added'
    if (!confirm(isNew
      ? `Spostare “${f.path}” nel Cestino? Il file non è mai stato registrato con un commit.`
      : `Annullare le modifiche a “${f.path}”? Il file torna alla versione dell’ultimo commit e le modifiche non registrate si perdono.`)) return
    act(() => api.post(`/api/chats/${chatId}/git/discard`, { path: f.path }), () => { setOpen(null); toast(isNew ? 'File spostato nel Cestino' : 'Modifiche annullate') })
  }
  if (!chatId) return <div className="act-empty"><GitBranch size={26} /><div>La cartella di lavoro viene creata con il primo messaggio.</div></div>
  if (!state) return <div className="tiny muted" style={{ padding: 14 }}>Caricamento…</div>
  if (state.error) return <div className="act-empty"><GitBranch size={26} /><div>{state.error}</div></div>
  if (!state.available) return (
    <div className="act-empty"><GitBranch size={26} /><div>Git non è installato su questo PC.</div>
      <div className="tiny faint mono">winget install Git.Git</div></div>
  )
  if (!state.repo) return (
    <div className="act-empty"><GitBranch size={26} />
      <div>La cartella di lavoro non è un repository Git.</div>
      <div className="tiny faint">Con Git puoi registrare versioni dei file e confrontarle con quelle precedenti.</div>
      <button className="btn sm primary" disabled={busy || running} onClick={() => act(() => api.post(`/api/chats/${chatId}/git/init`), () => toast('Repository creato'))}>
        <GitBranch size={13} /> Inizializza repository</button>
    </div>
  )
  const files = state.files || []
  return (
    <div>
      <WorktreeBar chatId={chatId} running={running} onChanged={{ tick: `${tick}:${state.commits?.[0]?.hash}:${files.length}`, reload: load }} />
      <div className="act-toolbar">
        <GitBranch size={14} className="muted" />
        <span className="small grow ellipsis" title={state.toplevel}>{state.branch}{state.prefix ? <span className="tiny muted mono"> · {state.prefix}</span> : null}</span>
        {(state.ahead > 0 || state.behind > 0) && <span className="tiny muted" title={`Rispetto a ${state.upstream}`}>↑{state.ahead} ↓{state.behind}</span>}
        <button className="icon-btn sm" title="Aggiorna" aria-label="Aggiorna stato Git" onClick={load}><RefreshCw size={13} /></button>
      </div>
      {state.remotes?.length > 0 && <div className="act-toolbar git-sync">
        <span className="tiny muted grow ellipsis" title={state.remotes.map((r) => `${r.name}: ${r.url}`).join('\n')}>
          {state.upstream ? `Segue ${state.upstream}` : `Ramo non ancora su ${state.remotes[0].name}`}</span>
        <button className="btn sm ghost" disabled={busy || running} title="Controlla se sul remoto ci sono commit nuovi"
          onClick={() => act(() => api.post(`/api/chats/${chatId}/git/fetch`))}><CloudDownload size={13} /> Controlla</button>
        {state.upstream && state.behind > 0 && <button className="btn sm" disabled={busy || running} title="Scarica i commit del remoto (solo avanzamento rapido)"
          onClick={() => act(() => api.post(`/api/chats/${chatId}/git/pull`), () => toast('Ramo aggiornato'))}><ArrowDown size={13} /> Pull {state.behind}</button>}
        {(!state.upstream || state.ahead > 0) && <button className="btn sm" disabled={busy || running || !state.commits?.length}
          onClick={() => {
            const target = state.upstream || `${state.remotes.find((r) => r.name === 'origin')?.name || state.remotes[0].name}/${state.branch}`
            if (!confirm(state.upstream ? `Inviare ${state.ahead} commit di ${state.branch} a ${target}?` : `Pubblicare il ramo ${state.branch} su ${target}?`)) return
            act(() => api.post(`/api/chats/${chatId}/git/push`), () => toast('Commit inviati'))
          }}><ArrowUp size={13} /> {state.upstream ? `Push ${state.ahead}` : 'Pubblica ramo'}</button>}
        {state.upstream && state.remotes.some((r) => r.kind) && <button className="btn sm ghost" disabled={busy}
          title="Apri la pagina per creare una pull request di questo ramo"
          onClick={async () => {
            try { setPr(await api.get(`/api/chats/${chatId}/git/pull-request`)) }
            catch (e) { toast(e.message, 'error') }
          }}><GitPullRequest size={13} /> Pull request</button>}
        {pr && <PullRequestDialog chatId={chatId} info={pr} onClose={() => setPr(null)} />}
      </div>}
      {(files.length > 0 || state.commits?.length > 0) && <ReviewCard chatId={chatId} tick={tick} running={running} />}
      {state.remotes?.some(({ web }) => web?.startsWith('https://github.com/')) && <div className="act-toolbar">
        <button className="btn sm ghost" onClick={() => setGithubReview(true)}>
          <GitPullRequest size={14} /> Rivedi pull request GitHub
        </button>
        {githubReview && <GitHubReviewDialog chatId={chatId} onClose={() => setGithubReview(false)} />}
      </div>}
      {files.length === 0 ? <div className="tiny muted git-clean"><Check size={13} /> Nessuna modifica da registrare.</div> : <>
        {files.map((f) => {
          const K = GIT_KIND[f.status] || GIT_KIND.modified
          const isOpen = open === f.path
          return (
            <div key={f.path} className="change">
              <button type="button" className="change-head" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : f.path)}>
                {isOpen ? <ChevronDown size={13} className="faint" /> : <ChevronRight size={13} className="faint" />}
                <span className={`git-letter ${K.cls}`} title={K.label}>{K.letter}</span>
                <span className="ellipsis mono small grow" title={f.path}>{f.path}</span>
                {f.staged && <span className="badge" title="Già nell’area di staging">staged</span>}
              </button>
              {isOpen && (!diff ? <div className="tiny muted change-action">Caricamento…</div>
                : diff.error ? <div className="tiny change-action" style={{ color: 'var(--danger)' }}>{diff.error}</div>
                  : diff.binary ? <div className="tiny muted change-action">File binario: confronto testuale non disponibile.</div>
                    : diff.diff ? <Diff text={diff.diff} path={f.path} /> : <div className="tiny muted change-action">Nessuna differenza testuale.</div>)}
              {isOpen && <div className="change-action row">
                <button className="btn sm ghost" disabled={busy || running} onClick={() => discard(f)}
                  title={f.status === 'untracked' || f.status === 'added' ? 'Sposta il file nel Cestino' : 'Riporta il file all’ultimo commit'}>
                  <Undo2 size={13} /> Annulla modifiche</button>
              </div>}
            </div>
          )
        })}
        {state.truncated && <div className="tiny muted change-action">Mostro i primi {files.length} file.</div>}
        <div className="git-commit">
          <textarea className="textarea" rows={2} value={message} placeholder="Messaggio di commit…" aria-label="Messaggio di commit"
            onChange={(e) => setMessage(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && message.trim() && !busy && !running) commit() }} />
          <button className="btn sm primary" disabled={busy || running || !message.trim()}
            title={running ? 'Attendi la fine del turno' : 'Registra tutte le modifiche della cartella'}
            onClick={commit}>
            <GitCommitHorizontal size={14} /> Commit di {files.length} file</button>
          {onReview && <button className="btn sm ghost" disabled={busy || running} onClick={review}
            title="Invia le modifiche non registrate al modello della chat e chiedi una revisione"><SearchCheck size={14} /> Chiedi una revisione</button>}
        </div>
      </>}
      {state.commits?.length > 0 && <>
        <div className="act-subhead tiny muted">Cronologia</div>
        {state.commits.map((c) => (
          <div key={c.hash} className="git-log-row" title={`${c.hash} · ${c.author}`}>
            <GitCommitHorizontal size={13} className="faint" />
            <span className="small grow ellipsis">{c.subject}</span>
            <span className="tiny faint mono">{c.hash}</span>
            <span className="tiny muted">{timeAgo(c.time)}</span>
          </div>
        ))}
      </>}
    </div>
  )
}

/* ------------------------------------------------------------------ modifiche */
/* Commenti sulle righe del confronto, come nella revisione di Codex: si raccolgono e si inviano al modello in un colpo solo. */
const DiffComments = createContext(null)

function useDiffComments(chatId) {
  const key = `lumen.diffComments.${chatId}`
  const [items, setItems] = useState([])
  useEffect(() => {
    try { setItems(JSON.parse(localStorage.getItem(key) || '[]')) } catch { setItems([]) }
  }, [key])
  const save = useCallback((fn) => setItems((cur) => {
    const next = fn(cur)
    try { next.length ? localStorage.setItem(key, JSON.stringify(next)) : localStorage.removeItem(key) } catch { /* spazio pieno */ }
    return next
  }), [key])
  return useMemo(() => ({
    items,
    add: (c) => save((cur) => [...cur, { ...c, id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}` }]),
    remove: (id) => save((cur) => cur.filter((c) => c.id !== id)),
    clear: () => save(() => []),
  }), [items, save])
}

export function diffCommentsPrompt(items) {
  const byFile = new Map()
  for (const c of items) byFile.set(c.path, [...(byFile.get(c.path) || []), c])
  const parts = ['Ho dei commenti sulle modifiche ai file. Applicali uno per uno, poi riassumi cosa hai cambiato.',
    'Prima di modificare un file leggilo per intero: le righe citate sono solo un riferimento. Cambia solo ciò che chiede il commento e lascia intatto il resto del file.']
  for (const [path, list] of byFile) {
    parts.push(`\n### ${path}`)
    for (const c of list.sort((a, b) => a.line - b.line)) {
      const where = c.side === 'old' ? `riga ${c.line} della versione precedente` : `riga ${c.line}`
      const code = c.code.trim() ? `: \`${c.code.trim().slice(0, 160)}\`` : ''
      parts.push(`- ${where}${code}\n  ${c.text.replace(/\n/g, '\n  ')}`)
    }
  }
  return parts.join('\n')
}

/** Numera le righe di un diff unificato: n = riga nel file nuovo, o = riga nel vecchio. */
function numberDiff(text) {
  let o = 0
  let n = 0
  let inHunk = false
  return text.split('\n').map((ln) => {
    const h = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(ln)
    if (h) { o = +h[1]; n = +h[2]; inHunk = true; return { ln, cls: 'hunk' } }
    if (!inHunk || ln.startsWith('\\')) return { ln, cls: ln.startsWith('+++') || ln.startsWith('---') || ln.startsWith('diff ') || ln.startsWith('index ') ? 'hunk' : '' }
    if (ln.startsWith('+')) return { ln, cls: 'add', line: n++, side: 'new' }
    if (ln.startsWith('-')) return { ln, cls: 'del', line: o++, side: 'old' }
    o++
    return { ln, cls: '', line: n++, side: 'new' }
  })
}

export function Diff({ text, path }) {
  const comments = useContext(DiffComments)
  const [draft, setDraft] = useState(null)
  const rows = useMemo(() => numberDiff(text), [text])
  const canComment = !!(comments && path)
  const mine = canComment ? comments.items.filter((c) => c.path === path) : []
  const submit = () => {
    if (!draft.text.trim()) return
    comments.add({ path, line: draft.line, side: draft.side, code: draft.code.slice(1), text: draft.text.trim() })
    setDraft(null)
  }
  return (
    <pre className={`diff ${canComment ? 'commentable' : ''}`}>{rows.map((r, i) => {
      const here = r.line != null ? mine.filter((c) => c.line === r.line && c.side === r.side) : []
      const open = draft && draft.i === i
      return (
        <div key={i} className="diff-row">
          <div className={r.cls}>
            {canComment && r.line != null && <button type="button" className="diff-add-comment" title={`Commenta la riga ${r.line}`}
              aria-label={`Commenta la riga ${r.line}`} onClick={() => setDraft({ i, line: r.line, side: r.side, code: r.ln, text: '' })}>
              <MessageSquarePlus size={11} /></button>}
            {r.ln || ' '}
          </div>
          {here.map((c) => (
            <div key={c.id} className="diff-comment"><MessageSquare size={12} className="muted" />
              <span className="grow">{c.text}</span>
              <button type="button" className="icon-btn sm" title="Elimina il commento" aria-label="Elimina il commento" onClick={() => comments.remove(c.id)}><Trash2 size={12} /></button>
            </div>
          ))}
          {open && <div className="diff-comment-edit">
            <textarea className="input" rows={2} autoFocus placeholder="Cosa va cambiato in questa riga?" value={draft.text}
              onChange={(e) => setDraft({ ...draft, text: e.target.value })}
              onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) submit(); if (e.key === 'Escape') setDraft(null) }} />
            <div className="row" style={{ justifyContent: 'flex-end', gap: 6 }}>
              <button type="button" className="btn sm ghost" onClick={() => setDraft(null)}>Annulla</button>
              <button type="button" className="btn sm primary" disabled={!draft.text.trim()} onClick={submit}>Aggiungi commento</button>
            </div>
          </div>}
        </div>
      )
    })}</pre>
  )
}

function CommentsBar({ running, onReview }) {
  const comments = useContext(DiffComments)
  const { toast } = useApp()
  const [busy, setBusy] = useState(false)
  if (!comments?.items.length) return null
  const n = comments.items.length
  return (
    <div className="diff-comments-bar">
      <MessageSquare size={14} />
      <span className="small grow">{n === 1 ? '1 commento' : `${n} commenti`} sulle modifiche</span>
      <button className="btn sm ghost" disabled={busy} title="Elimina tutti i commenti" onClick={() => { if (confirm('Eliminare tutti i commenti?')) comments.clear() }}>
        <Trash2 size={13} /></button>
      {onReview && <button className="btn sm primary" disabled={busy || running} title={running ? 'Attendi la fine della risposta in corso' : 'Invia i commenti al modello'}
        onClick={async () => {
          setBusy(true)
          try { if (await onReview(diffCommentsPrompt(comments.items))) comments.clear() }
          catch (e) { toast(e.message, 'error') }
          finally { setBusy(false) }
        }}><Send size={13} /> Invia al modello</button>}
    </div>
  )
}

const KIND = {
  added: { icon: FilePlus2, label: 'Nuovo', cls: 'green' },
  modified: { icon: FilePen, label: 'Modificato', cls: 'blue' },
  deleted: { icon: FileMinus2, label: 'Eliminato', cls: 'red' },
}

function ChangesView({ changes, chatId, running, onRestored }) {
  const { toast } = useApp()
  const [open, setOpen] = useState(() => new Set())
  const [picked, setPicked] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const restore = async () => {
    setBusy(true); setError('')
    try {
      await api.post(`/api/chats/${chatId}/changes/${picked.undo.id}/undo`)
      onRestored()
      setPicked(null)
      toast(picked.undo.kind === 'added' ? 'File creato rimosso' : 'File ripristinato')
    } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  if (!changes) return <div className="tiny muted" style={{ padding: 14 }}>Caricamento…</div>
  if (!changes.length) return (
    <div className="act-empty"><FilePen size={26} /><div>Nessun file creato o modificato in questa chat.</div>
      <div className="tiny faint">Qui vedrai le differenze, riga per riga, di ogni file toccato dal modello.</div></div>
  )
  const tot = changes.reduce((a, c) => [a[0] + c.added, a[1] + c.removed], [0, 0])
  return (
    <div>
      <div className="act-toolbar"><span className="small grow">{changes.length} file</span>
        <span className="tiny" style={{ color: 'var(--primary)' }}>+{tot[0]}</span><span className="tiny" style={{ color: 'var(--danger)' }}>−{tot[1]}</span></div>
      {changes.map((c) => {
        const K = KIND[c.kind] || KIND.modified
        const isOpen = open.has(c.path)
        return (
          <div key={c.path} className="change">
            <button type="button" className="change-head" aria-expanded={isOpen}
              onClick={() => setOpen((s) => { const n = new Set(s); n.has(c.path) ? n.delete(c.path) : n.add(c.path); return n })}>
              {isOpen ? <ChevronDown size={13} className="faint" /> : <ChevronRight size={13} className="faint" />}
              <K.icon size={14} className="muted" />
              <span className="ellipsis mono small grow" title={c.path}>{c.path}</span>
              {!c.binary && <><span className="tiny" style={{ color: 'var(--primary)' }}>+{c.added}</span><span className="tiny" style={{ color: 'var(--danger)' }}>−{c.removed}</span></>}
              <span className={`badge ${K.cls}`}>{K.label}</span>
            </button>
            {isOpen && <>
              {c.binary ? <div className="tiny muted change-action">Confronto testuale non disponibile · {timeAgo(c.updated)}</div>
                : c.diff ? <Diff text={c.diff} path={c.path} />
                  : <div className="tiny muted change-action">Nessuna differenza riga per riga.</div>}
              <div className="change-action">
                {c.undo ? <button className="btn sm" disabled={running} onClick={() => { setError(''); setPicked(c) }}>
                  <Undo2 size={14} /> Annulla ultima modifica
                </button> : <span className="tiny muted">Ripristino non disponibile per questa versione.</span>}
              </div>
            </>}
          </div>
        )
      })}
      {picked && <Modal title="Annulla ultima modifica" width={720} onClose={() => { if (!busy) setPicked(null) }}
        footer={<><button className="btn" disabled={busy} onClick={() => setPicked(null)}>Annulla</button>
          <button className="btn primary" disabled={busy || running} onClick={restore}>
            {busy ? 'Ripristino…' : picked.undo.kind === 'added' ? 'Rimuovi file creato' : 'Ripristina file'}
          </button></>}>
        <div className="small mono ellipsis" title={picked.path}>{picked.path}</div>
        <div className="small muted">
          {picked.undo.kind === 'added'
            ? 'Verrà rimosso il file creato durante il turno.'
            : 'Verrà ripristinata la versione del file prima dell’ultima modifica registrata.'}
        </div>
        {picked.undo.diff && <div className="col"><div className="small muted">Ultima modifica registrata</div><Diff text={picked.undo.diff} /></div>}
        {error && <div className="small" role="alert">{error}</div>}
      </Modal>}
    </div>
  )
}

/* ------------------------------------------------------------------ pannello */
function SourcesView({ chatId, sources, research, filtered, onShowAll, onDocument }) {
  const { nav } = useApp()
  const [recall, setRecall] = useState(null)
  const [view, setView] = useState('sources')
  const [excerpt, setExcerpt] = useState(null)
  const memories = sources.filter((source) => source.kind === 'memory').map((source) => source.ref).join(',')
  useEffect(() => {
    if (!chatId || !memories) return
    let active = true
    api.get(`/api/chats/${encodeURIComponent(chatId)}/memory-sources`)
      .then((data) => { if (active) setRecall(data) })
      .catch(() => { if (active) setRecall({}) })
    return () => { active = false }
  }, [chatId, memories])
  const openMemory = (detail) => nav(`/memory?file=${encodeURIComponent(detail.path)}`)
  const showResearch = research.length > 0 && (view === 'research' || !sources.length)
  if (!sources.length && !research.length) return <div className="act-empty"><BookOpen size={25} /><div>Nessuna fonte raccolta.</div></div>
  return (
    <div className="act-sources">
      {filtered && <div className="row" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
        <span className="tiny muted">Questa risposta</span>
        <button className="btn sm ghost" onClick={onShowAll}>Tutta la chat</button>
      </div>}
      {sources.length > 0 && research.length > 0 && <div className="act-tabs act-source-tabs" role="group" aria-label="Vista delle fonti">
        <button className={showResearch ? '' : 'on'} aria-pressed={!showResearch} onClick={() => setView('sources')}>
          Fonti <span className="act-n">{sources.length}</span>
        </button>
        <button className={showResearch ? 'on' : ''} aria-pressed={showResearch} onClick={() => setView('research')}>
          Ricerche web <span className="act-n">{research.length}</span>
        </button>
      </div>}
      {showResearch ? <WebResearchHistory operations={research} onExcerpt={setExcerpt} /> : sources.map((item) => {
        if (item.kind === 'memory') {
          const detail = recall?.[item.ref]
          return <div className="act-source" key={item.ref}>
            <div className="row tiny muted"><MemoryStick size={13} /> <span className="grow">
              {item.via === 'search' ? 'Letto dal modello' : 'Passato al modello'} · {item.path || 'memoria'}
            </span>
              {detail?.folder && <span className="badge outline">{detail.folder}</span>}
            </div>
            <div className="small act-source-preview" style={{ marginTop: 6, whiteSpace: 'pre-wrap' }}>
              {detail?.status === 'available' ? detail.snippet : detail?.status === 'updated' ? 'Il file è stato modificato da allora.'
                : recall ? 'Il file non esiste più.' : 'Caricamento…'}
            </div>
            {detail?.path && detail.status !== 'unavailable' && <button className="btn sm ghost" onClick={() => openMemory(detail)} style={{ marginTop: 4 }}>
              Apri in Memoria
            </button>}
          </div>
        }
        if (['document', 'file', 'reference'].includes(item.kind)) {
          const label = { file: 'File della chat', document: 'Documento', reference: 'Riferimento dall’archivio' }[item.kind]
          return <div className="act-source" key={item.ref}>
            <div className="row tiny muted"><BookOpen size={12} /> <span className="grow">{label}</span>
              <span className="badge outline">{sourceLocation(item)}</span>
            </div>
            <button type="button" className="act-source-link act-source-button" onClick={() => onDocument(item)}>
              <span>{item.title}</span><FileText size={13} />
            </button>
            <div className="tiny muted act-source-preview">{item.snippet}</div>
          </div>
        }
        return <div className="act-source" key={item.url}>
          <div className="row tiny muted"><Globe size={12} /> <span className="grow ellipsis">{item.host}</span>
            <span className={`badge ${item.kind === 'read' ? 'green' : ''}`}>{item.kind === 'read' ? 'Pagina letta' : 'Risultato'}</span>
          </div>
          <WebSourceLink source={item} />
          {item.snippet && <div className="tiny muted act-source-preview">{item.snippet}</div>}
          {item.excerpt && <button className="btn sm ghost" onClick={() => setExcerpt(item)}>Leggi estratto</button>}
        </div>
      })}
      {excerpt && <Modal title={excerpt.title || excerpt.host} onClose={() => setExcerpt(null)} width={690}
        footer={<button className="btn primary" onClick={() => setExcerpt(null)}>Chiudi</button>}>
        <WebSourceLink source={{ ...excerpt, title: excerpt.url }} />
        <div className="document-excerpt">{excerpt.excerpt}</div>
      </Modal>}
    </div>
  )
}

export function DocumentSourceDialog({ source, chatId, onClose, onOpenFile }) {
  return <Modal title={source.title} onClose={onClose} className="modal-fixed-actions" width={690}
    footer={<>
      {source.asset_id && <a className="btn" target="_blank" rel="noopener noreferrer"
        href={archiveAssetUrl(chatId, source.asset_id, source.page)}>
        <ExternalLink size={14} /> {source.page ? 'Apri l’allegato alla pagina' : 'Apri allegato dell’archivio'}
      </a>}
      {source.has_original && <a className="btn" target="_blank" rel="noopener noreferrer"
        href={originalDocumentUrl(source.doc_id, { chatId, page: source.page, startMs: source.start_ms, endMs: source.end_ms })}>
        <ExternalLink size={14} /> {source.page ? 'Apri alla pagina' : source.start_ms == null ? 'Apri originale' : 'Apri al punto'}
      </a>}
      {source.kind === 'file' && source.page && source.sha256 && <button className="btn" onClick={() => onOpenFile({
        path: source.path, name: source.title, page: source.page, sha256: source.sha256,
      })}>
        <FileText size={14} /> Apri pagina del PDF
      </button>}
      <button className="btn primary" onClick={onClose}>Chiudi</button>
    </>}>
    <div><span className="badge outline">{sourceLocation(source)}</span></div>
    {source.media_type && source.has_original
      ? <DocumentMedia source={source} chatId={chatId} />
      : source.snippet && <div className="document-excerpt">{source.snippet}</div>}
  </Modal>
}

export default function ActivityPanel({ chatId, plan, running, tick, tab, setTab, onClose, sources, research, filtered, onShowAll, onDocument, onReview }) {
  const [changes, setChanges] = useState(null)
  const [restoreTick, setRestoreTick] = useState(0)
  const revision = tick + restoreTick
  useEffect(() => {
    let active = true
    if (chatId) api.get(`/api/chats/${chatId}/changes`).then((value) => { if (active) setChanges(value) }).catch(() => { if (active) setChanges([]) })
    else setChanges([])
    return () => { active = false }
  }, [chatId, revision])
  const changedPaths = useMemo(() => new Set((changes || []).filter((c) => c.kind !== 'deleted').map((c) => c.path)), [changes])
  const comments = useDiffComments(chatId)
  const tabs = [
    { id: 'plan', label: 'Avanzamento', n: plan?.length ? `${plan.filter((p) => p.status === 'completed').length}/${plan.length}` : '' },
    { id: 'files', label: 'File' },
    { id: 'changes', label: 'Modifiche', n: changes?.length || '' },
    { id: 'sources', label: 'Fonti', n: sources.length || '' },
    { id: 'git', label: 'Git' },
  ]
  return (
    <div className="side-panel activity">
      <div className="sp-head">
        <div className="act-tabs grow">
          {tabs.map((t) => <button key={t.id} className={tab === t.id ? 'on' : ''} onClick={() => setTab(t.id)}>
            {t.label}{t.n ? <span className="act-n">{t.n}</span> : null}</button>)}
        </div>
        <button className="icon-btn sm" onClick={onClose}><X size={15} /></button>
      </div>
      <DiffComments.Provider value={chatId ? comments : null}>
      {(tab === 'changes' || tab === 'git') && <CommentsBar running={running} onReview={onReview} />}
      <div className="act-body">
        {tab === 'plan' && <PlanView plan={plan} running={running} />}
        {tab === 'files' && <FilesView chatId={chatId} tick={revision} changedPaths={changedPaths} />}
        {tab === 'changes' && <ChangesView chatId={chatId} changes={chatId ? changes : []} running={running}
          onRestored={() => setRestoreTick((n) => n + 1)} />}
        {tab === 'git' && <GitView chatId={chatId} tick={revision} running={running} onReview={onReview} />}
        {tab === 'sources' && <SourcesView key={chatId} chatId={chatId} sources={sources} research={research}
          filtered={filtered} onShowAll={onShowAll} onDocument={onDocument} />}
      </div>
      </DiffComments.Provider>
    </div>
  )
}
