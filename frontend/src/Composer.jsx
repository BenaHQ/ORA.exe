import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowUp, BookOpen, ChartPie, Check, FileCode, FileText, Globe, Image as ImageIcon, ListChecks, ListPlus, MemoryStick, Monitor, Paperclip, Plug, Shield,
  ShieldAlert, ShieldCheck, ShieldQuestion, Sparkles, Square, Wrench, X,
} from 'lucide-react'
import { useApp } from './store'
import { api, fmtBytes } from './api'
import { Popover, Switch } from './ui'
import EffortPicker from './EffortPicker'
import { apiSelection } from './endpoints'
import { contextInput, formatContextNumber } from './contextUsage'

export const TOOL_GROUPS = [
  { id: 'web', label: 'Ricerca web', icon: Globe },
  { id: 'knowledge', label: 'Documenti', icon: BookOpen },
  { id: 'memory', label: 'Memoria', icon: MemoryStick },
  { id: 'browser', label: 'Browser', icon: Monitor },
  { id: 'files', label: 'File e Python', icon: FileCode },
  { id: 'skills', label: 'Skill', icon: Sparkles },
  { id: 'mcp', label: 'Server MCP', icon: Plug },
  { id: 'images', label: 'Immagini locali', icon: ImageIcon },
]

export const PERMISSION_MODES = [
  { id: 'ask', label: 'Chiedi', icon: Shield, desc: 'Lettura e ricerca libere, conferma per scrivere file ed eseguire codice' },
  { id: 'smart', label: 'Intelligente', icon: ShieldQuestion, desc: 'Regole fisse più il modello locale come giudice; nei casi incerti chiede a te' },
  { id: 'auto', label: 'Automatico', icon: ShieldCheck, desc: 'Scrive i file. Chiede conferma per cancellazioni, codice e MCP' },
  { id: 'full', label: 'Accesso completo', icon: ShieldAlert, desc: 'Esegue i tool abilitati. La cancellazione integrata richiede conferma' },
]

/* ------------------------------------------------------------------ permessi */
function PermissionPicker({ restricted }) {
  const { options, setOptions } = useApp()
  const [open, setOpen] = useState(false)
  const [fallback, setFallback] = useState('ask')
  useEffect(() => { api.get('/api/settings').then((s) => setFallback(s.permissions?.mode || 'ask')).catch(() => {}) }, [])
  const cur = PERMISSION_MODES.find((m) => m.id === (options.permission_mode || fallback)) || PERMISSION_MODES[0]
  const isCli = (options.model || '').startsWith('cli:')
  return (
    <div style={{ position: 'relative' }}>
      <button className={`chip ${cur.id === 'full' ? 'warn' : ''}`} title="Permessi" onClick={() => setOpen(!open)}>
        <cur.icon size={14} /> {cur.label}
      </button>
      <Popover open={open} onClose={() => setOpen(false)} style={{ bottom: 40, left: 0, width: 300, padding: 6 }}>
        <div className="menu-head">Permessi {isCli ? 'della CLI' : 'del modello'}</div>
        {PERMISSION_MODES.map((m) => (
          <div key={m.id} className="menu-item" style={{ cursor: 'pointer', alignItems: 'flex-start' }}
            onClick={() => { setOptions({ permission_mode: m.id }); setOpen(false) }}>
            <m.icon size={15} className={m.id === 'full' ? '' : 'muted'} style={{ marginTop: 2, color: m.id === 'full' ? 'var(--warning)' : undefined }} />
            <div className="grow"><div style={{ fontWeight: 500 }}>{m.label}</div><div className="tiny muted">{m.desc}</div></div>
            {m.id === cur.id && <Check size={14} className="muted" />}
          </div>
        ))}
        {restricted && <div className="tiny muted" style={{ padding: '6px 10px 4px' }}>I permessi cartella del progetto hanno priorità.</div>}
        {isCli && !restricted && <div className="tiny faint" style={{ padding: '6px 10px 4px' }}>Per le CLI la modalità viene tradotta nei loro permessi (es. modifiche ai file consentite in Automatico).</div>}
      </Popover>
    </div>
  )
}

/* ------------------------------------------------------------------ contesto */
function ContextRing({ context, onClick }) {
  const input = contextInput(context)
  const limit = context?.limit
  const pct = input != null && limit ? Math.min(100, (input / limit) * 100) : null
  const c = 2 * Math.PI * 7
  const hint = input == null ? 'Gestisci contesto' : `${context.inputTokens == null ? '≈ ' : ''}${formatContextNumber(input)} token in ingresso${
    limit ? ` su ${formatContextNumber(limit)}` : ''} · ${context.model || 'modello della richiesta'}`
  return (
    <button className="icon-btn ctx-mini" onClick={onClick} aria-label="Gestisci contesto" aria-haspopup="dialog" title={hint}>
      {pct == null ? <ChartPie size={16} aria-hidden="true" /> : <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><circle cx="9" cy="9" r="7" fill="none" stroke="var(--border-strong)" strokeWidth="2.5" />
        <circle cx="9" cy="9" r="7" fill="none" stroke={pct > 75 ? 'var(--warning)' : 'var(--primary)'} strokeWidth="2.5" strokeLinecap="round"
          strokeDasharray={`${(pct / 100) * c} ${c}`} transform="rotate(-90 9 9)" /></svg>}
    </button>
  )
}

/* ------------------------------------------------------------------ @ e / */
function useSuggestions(chatId, projectId) {
  const [files, setFiles] = useState(null)
  const [catalogs, setCatalogs] = useState({})
  const scope = projectId || ''
  const skillList = catalogs[scope] ?? null
  const load = (kind) => {
    if (kind === '@' && files === null && chatId) api.get(`/api/chats/${chatId}/workspace?assistant=true`).then((r) => setFiles(r.files)).catch(() => setFiles([]))
    if (kind === '/' && skillList === null) {
      const path = scope ? `/api/skills?project_id=${encodeURIComponent(scope)}` : '/api/skills'
      api.get(path).then((r) => setCatalogs((c) => ({ ...c, [scope]: r.skills || [] }))).catch(() => {})
    }
  }
  useEffect(() => { setFiles(null) }, [chatId])
  return { files, skillList, load, refreshFiles: () => setFiles(null) }
}

function tokenAt(text, caret) {
  const before = text.slice(0, caret)
  const m = before.match(/(^|\s)([@/])([^\s]*)$/)
  if (!m) return null
  const start = caret - m[3].length - 1
  if (m[2] === '/' && start !== 0) return null // i comandi / valgono solo a inizio messaggio
  return { kind: m[2], query: m[3].toLowerCase(), start, end: caret }
}

/* ------------------------------------------------------------------ composer */
/** Comando / integrato: si esegue scegliendolo dal menu oppure inviando "/nome argomento".
 * Una skill con lo stesso nome ha la precedenza. */
function matchCommand(text, commands, skills) {
  const m = text.match(/^\/(\S+)(?:\s+([\s\S]*))?$/)
  if (!m) return null
  const command = commands.find((c) => c.name === m[1].toLowerCase())
  if (!command || (skills || []).some((s) => s.slug === command.name)) return null
  return { command, arg: (m[2] || '').trim() }
}

export default function Composer({ onSend, onStop, onQueue, onContext, streaming, blocked, placeholder, autoFocus, initial, chatId, projectId, context, queued = 0, commands = [] }) {
  const { options, setOptions, setChatMemory, engine, endpoints, toast, chats, projects, models } = useApp()
  const [text, setText] = useState(initial || '')
  const [images, setImages] = useState([])
  const [files, setFiles] = useState([])
  const [toolsOpen, setToolsOpen] = useState(false)
  const [tok, setTok] = useState(null)
  const [sel, setSel] = useState(0)
  const [sending, setSending] = useState(false)
  const ta = useRef(null)
  const fileRef = useRef(null)
  const scopedProject = projectId || chats.find((c) => c.id === chatId)?.project_id
  const restricted = Boolean(projects.find((p) => p.id === scopedProject)?.folder_policy)
  const sugg = useSuggestions(chatId, scopedProject)
  const isCli = (options.model || '').startsWith('cli:')
  const remote = apiSelection(options.model, endpoints)
  const planning = options.planning === true
  const allowsTools = !isCli && (!remote || remote.capabilities?.tools)
  const allowsVision = !isCli && (remote ? remote.capabilities?.vision : engine.modalities?.vision)
  const canGenerateImages = !planning && models.some((model) => model.image_available)
  const enabled = new Set(options.tools || [])
  if (restricted || planning) {
    enabled.delete('browser')
    enabled.delete('mcp')
  }

  useEffect(() => { if (initial !== undefined) { setText(initial); if (initial) requestAnimationFrame(() => { const el = ta.current; if (el) { el.focus(); el.setSelectionRange(initial.length, initial.length) } }) } }, [initial])
  useLayoutEffect(() => {
    const el = ta.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 240)}px`
  }, [text])
  useEffect(() => { if (autoFocus) ta.current?.focus() }, [autoFocus])

  const items = useMemo(() => {
    if (!tok) return []
    if (tok.kind === '@') {
      return (sugg.files || []).filter((f) => f.path.toLowerCase().includes(tok.query)).slice(0, 8)
        .map((f) => ({ key: f.path, label: f.path, hint: fmtBytes(f.size), insert: `@${f.path} ` }))
    }
    const skills = (sugg.skillList || []).filter((s) => s.enabled !== false && (s.slug.toLowerCase().includes(tok.query) || (s.name || '').toLowerCase().includes(tok.query)))
      .slice(0, 8).map((s) => ({ key: `skill:${s.slug}`, label: `/${s.slug}`, hint: s.description, insert: `/${s.slug} `, icon: Sparkles, group: 'Skill' }))
    const taken = new Set((sugg.skillList || []).map((s) => s.slug))
    const builtin = commands.filter((c) => !taken.has(c.name) && (c.name.includes(tok.query) || c.hint.toLowerCase().includes(tok.query)))
      .map((c) => ({ key: `cmd:${c.name}`, label: `/${c.name}${c.arg ? ` ${c.arg}` : ''}`, hint: c.hint, icon: c.icon, command: c, group: 'Comandi' }))
    return [...builtin, ...skills]
  }, [tok, sugg.files, sugg.skillList, commands])

  const updateTok = (value, caret) => {
    const t = tokenAt(value, caret)
    setTok(t); setSel(0)
    if (t) sugg.load(t.kind)
  }
  const pick = (it) => {
    if (!tok || !it) return
    if (it.command && !it.command.arg) {
      const rest = text.slice(tok.end).trim()
      setTok(null)
      runCommand(it.command, rest)
      return
    }
    const insert = it.insert ?? `/${it.command.name} `
    const next = text.slice(0, tok.start) + insert + text.slice(tok.end)
    setText(next); setTok(null)
    requestAnimationFrame(() => { const el = ta.current; const pos = tok.start + insert.length; el?.focus(); el?.setSelectionRange(pos, pos) })
  }
  const runCommand = async (command, arg) => {
    const before = text
    try {
      if (await command.run(arg) !== false) setText((draft) => draft === before ? '' : draft)
    } catch (e) { toast(e.message, 'error') }
  }

  const toggle = (id) => {
    const s = new Set(options.tools || [])
    if (id === 'memory') { setChatMemory(chatId, !s.has(id) || options.use_memory === false); return }
    s.has(id) ? s.delete(id) : s.add(id)
    setOptions({ tools: [...s] })
  }
  const send = async () => {
    const invoked = !images.length && !files.length && matchCommand(text.trim(), commands, sugg.skillList)
    if (invoked) {
      setTok(null)
      await runCommand(invoked.command, invoked.arg)
      return
    }
    if (sending || blocked || (!text.trim() && !images.length && !files.length)) return
    if (planning && isCli) {
      toast('Per la modalità Piano scegli un modello locale o API.', 'error')
      return
    }
    if (remote?.endpoint && images.length > 0 && !allowsVision) {
      toast('Scegli un modello con input immagini o rimuovi le immagini dalla bozza.', 'error')
      return
    }
    setSending(true)
    try {
      if (await onSend(text.trim(), images, files) === false) return
      setText((draft) => draft === text ? '' : draft)
      setImages((draft) => draft.filter((item) => !images.includes(item)))
      setFiles((draft) => draft.filter((item) => !files.includes(item)))
      setTok(null)
      sugg.refreshFiles()
    } catch (e) {
      toast(e.message, 'error')
    } finally { setSending(false) }
  }
  const addFiles = (list) => {
    for (const f of list) {
      if (f.type.startsWith('image/') && allowsVision) {
        const r = new FileReader()
        r.onload = () => setImages((x) => [...x, r.result])
        r.readAsDataURL(f)
      } else {
        setFiles((x) => [...x, f])
      }
    }
  }

  const onKeyDown = (e) => {
    if (tok && items.length) {
      if (e.key === 'ArrowDown') { e.preventDefault(); setSel((s) => (s + 1) % items.length); return }
      if (e.key === 'ArrowUp') { e.preventDefault(); setSel((s) => (s - 1 + items.length) % items.length); return }
      if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); pick(items[sel]); return }
      if (e.key === 'Escape') { e.preventDefault(); setTok(null); return }
    }
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send() }
  }

  const canSend = Boolean(text.trim() || images.length || files.length)
  return (
    <div className="composer" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); addFiles(e.dataTransfer.files) }}>
      {tok && (
        <div className="mention-pop">
          {tok.kind === '@' && <div className="menu-head">File della cartella di lavoro</div>}
          {items.length === 0 && <div className="tiny muted" style={{ padding: '4px 10px 8px' }}>
            {tok.kind === '@' ? (chatId ? (sugg.files === null ? 'Caricamento…' : 'Nessun file corrispondente') : 'La cartella di lavoro esiste dal primo messaggio della chat') : (sugg.skillList === null ? 'Caricamento…' : 'Nessun comando o skill corrispondente')}
          </div>}
          {items.map((it, i) => {
            const Icon = it.icon || FileText
            return <div key={it.key}>
              {it.group && it.group !== items[i - 1]?.group && <div className="menu-head">{it.group}</div>}
              <div className={`menu-item ${i === sel ? 'focus' : ''}`} style={{ cursor: 'pointer' }}
                onMouseDown={(e) => { e.preventDefault(); pick(it) }} onMouseEnter={() => setSel(i)}>
                <Icon size={14} className="muted" />
                <span className="ellipsis mono small">{it.label}</span>
                <span className="grow tiny faint ellipsis" style={{ textAlign: 'right' }}>{it.hint}</span>
              </div>
            </div>
          })}
        </div>
      )}
      {(images.length > 0 || files.length > 0) && <div className="attach-row">
        {images.map((src, i) => <div key={i} className="attach"><img src={src} alt="" />
          <button onClick={() => setImages(images.filter((_, k) => k !== i))}><X size={12} /></button></div>)}
        {files.map((f, i) => <div key={`f${i}`} className="attach file-chip"><FileText size={15} />
          <div className="grow" style={{ minWidth: 0 }}><div className="ellipsis small" style={{ fontWeight: 500 }}>{f.name}</div>
            <div className="tiny faint">{fmtBytes(f.size)}</div></div>
          <button onClick={() => setFiles(files.filter((_, k) => k !== i))}><X size={12} /></button></div>)}
      </div>}
      <textarea ref={ta} rows={1} value={text} placeholder={placeholder || (streaming ? 'Scrivi il prossimo messaggio: parte quando il modello ha finito…' : 'Scrivi un messaggio… (@ per citare un file, / per comandi e skill)')}
        onChange={(e) => { setText(e.target.value); updateTok(e.target.value, e.target.selectionStart) }}
        onClick={(e) => updateTok(text, e.currentTarget.selectionStart)}
        onBlur={() => setTimeout(() => setTok(null), 120)}
        onPaste={(e) => { if (e.clipboardData.files.length) { addFiles(e.clipboardData.files); e.preventDefault() } }}
        onKeyDown={onKeyDown} />
      <div className="composer-row">
        <input ref={fileRef} type="file" multiple hidden onChange={(e) => { addFiles(e.target.files); e.target.value = '' }} />
        <button className="icon-btn" title="Allega file (PDF, Word, codice, immagini, audio…)" onClick={() => fileRef.current?.click()}><Paperclip size={17} /></button>
        {(isCli || allowsTools) && <PermissionPicker restricted={restricted} />}
        {(!isCli || planning) && <button className={`chip ${planning ? 'on' : ''}`} aria-pressed={planning}
          title="Modalità Piano. Consulta le fonti e prepara una proposta da approvare."
          onClick={() => setOptions((previous) => ({ ...previous, planning: !previous.planning }))}>
          <ListChecks size={14} /> Piano
        </button>}
        {!remote && <EffortPicker />}
        {allowsTools && <>
          <button className={`chip ${enabled.has('web') ? 'on' : ''}`} onClick={() => toggle('web')}><Globe size={14} /> Web</button>
          <div style={{ position: 'relative' }}>
            <button className={`chip ${enabled.size > (enabled.has('web') ? 1 : 0) ? 'on' : ''}`} onClick={() => setToolsOpen(!toolsOpen)}>
              <Wrench size={14} /> Strumenti {enabled.size - (enabled.has('web') ? 1 : 0) > 0 && <span>· {enabled.size - (enabled.has('web') ? 1 : 0)}</span>}
            </button>
            <Popover open={toolsOpen} onClose={() => setToolsOpen(false)} style={{ bottom: 40, left: 0, width: 260, padding: 6 }}>
              <div className="menu-head">Strumenti del modello</div>
              {TOOL_GROUPS.filter((g) => g.id !== 'web' && (g.id !== 'images' || canGenerateImages) &&
                (!(restricted || planning) || (g.id !== 'mcp' && g.id !== 'browser'))).map((g) => (
                <div key={g.id} className="menu-item" onClick={() => toggle(g.id)}>
                  <g.icon size={15} className="muted" /><span className="grow">
                    {planning && g.id === 'files' ? 'File in lettura' : restricted && g.id === 'files' ? 'File' : g.label}
                  </span>
                  <Switch on={enabled.has(g.id)} onChange={() => toggle(g.id)} />
                </div>
              ))}
            </Popover>
          </div>
        </>}
        <div className="composer-actions">
          {onContext && <ContextRing context={context} onClick={onContext} />}
          {queued > 0 && (onQueue ? <button className="chip" onClick={onQueue} aria-label={`Gestisci coda (${queued})`} aria-haspopup="dialog">
            <ListPlus size={13} /> {queued} in coda
          </button> : <span className="tiny muted row"><ListPlus size={13} /> {queued} in coda</span>)}
          {streaming && <button className={canSend ? 'icon-btn' : 'send-btn'} title="Interrompi" onClick={onStop}>
            <Square size={13} fill="currentColor" />
          </button>}
          {(!streaming || canSend) && <button className="send-btn" title={streaming ? 'Metti in coda' : 'Invia'}
            disabled={!canSend || blocked || sending} onClick={send}>
            {streaming ? <ListPlus size={17} /> : <ArrowUp size={18} />}
          </button>}
        </div>
      </div>
    </div>
  )
}
