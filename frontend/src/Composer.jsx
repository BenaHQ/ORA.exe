import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowUp, AtSign, BookOpen, ChartPie, Check, ChevronDown, FileCode, FileText, Globe, Image as ImageIcon, ListChecks, ListPlus, MemoryStick, Monitor, Paperclip,
  Plug, Plus, Shield, ShieldAlert, ShieldCheck, ShieldQuestion, Slash, Sparkles, Square, Wrench, X,
} from 'lucide-react'
import { useApp } from './store'
import { api, fmtBytes } from './api'
import { Popover, Switch } from './ui'
import EffortPicker from './EffortPicker'
import { apiSelection } from './endpoints'
import { contextInput, formatContextNumber } from './contextUsage'
import { useComposerDraft } from './composerDrafts'

export const TOOL_GROUPS = [
  { id: 'web', label: 'Ricerca web', icon: Globe, tip: 'Cerca sul web e legge le pagine per risposte aggiornate, con le fonti' },
  { id: 'knowledge', label: 'Documenti', icon: BookOpen, tip: 'Consulta i documenti caricati in Conoscenza' },
  { id: 'memory', label: 'Memoria', icon: MemoryStick, tip: 'Ricorda e richiama ciò che conta tra una chat e l’altra' },
  { id: 'browser', label: 'Browser', icon: Monitor, tip: 'Naviga nel browser integrato: apre pagine, clicca, compila' },
  { id: 'files', label: 'File e Python', icon: FileCode, tip: 'Legge e scrive file nella cartella di lavoro ed esegue Python' },
  { id: 'skills', label: 'Skill', icon: Sparkles, tip: 'Usa le skill installate per compiti specifici' },
  { id: 'mcp', label: 'Server MCP', icon: Plug, tip: 'Usa gli strumenti dei server MCP configurati' },
  { id: 'images', label: 'Immagini locali', icon: ImageIcon, tip: 'Genera immagini con un modello locale' },
]

export const PERMISSION_MODES = [
  { id: 'ask', label: 'Chiedi', icon: Shield, desc: 'Lettura e ricerca libere, conferma per scrivere file ed eseguire codice' },
  { id: 'smart', label: 'Intelligente', icon: ShieldQuestion, desc: 'Regole fisse più il modello locale come giudice; nei casi incerti chiede a te' },
  { id: 'auto', label: 'Automatico', icon: ShieldCheck, desc: 'Scrive i file. Chiede conferma per cancellazioni, codice e MCP' },
  { id: 'full', label: 'Accesso completo', icon: ShieldAlert, desc: 'Esegue i tool abilitati. La cancellazione integrata richiede conferma' },
]
const PLAN_MODE = { id: 'plan', label: 'Piano', icon: ListChecks, desc: 'Solo consultazione: prepara una proposta da approvare prima di agire' }

/* ------------------------------------------------------------------ permessi (e modalità Piano) */
function PermissionPicker({ restricted, showModes, allowsPlan }) {
  const { options, setOptions } = useApp()
  const [open, setOpen] = useState(false)
  const [fallback, setFallback] = useState('ask')
  useEffect(() => { api.get('/api/settings').then((s) => setFallback(s.permissions?.mode || 'ask')).catch(() => {}) }, [])
  const cur = PERMISSION_MODES.find((m) => m.id === (options.permission_mode || fallback)) || PERMISSION_MODES[0]
  const planning = options.planning === true
  const shown = planning ? PLAN_MODE : cur
  const isCli = (options.model || '').startsWith('cli:')
  if (!showModes && !allowsPlan && !planning) return null
  const choose = (patch) => { setOptions((previous) => ({ ...previous, ...patch })); setOpen(false) }
  return (
    <div style={{ position: 'relative' }}>
      <button className={`chip bar-chip ${shown.id === 'full' ? 'warn' : planning ? 'on' : ''}`} aria-haspopup="menu" aria-expanded={open}
        data-tip={planning ? 'Modalità Piano attiva' : 'Permessi del modello'} onClick={() => setOpen(!open)}>
        <shown.icon size={14} /> {shown.label} <ChevronDown size={12} />
      </button>
      <Popover open={open} onClose={() => setOpen(false)} style={{ bottom: 36, left: 0, width: 310, padding: 6 }}>
        {showModes && <>
          <div className="menu-head">Permessi {isCli ? 'della CLI' : 'del modello'}</div>
          {PERMISSION_MODES.map((m) => (
            <div key={m.id} className="menu-item" style={{ cursor: 'pointer', alignItems: 'flex-start' }}
              onClick={() => choose({ permission_mode: m.id, planning: false })}>
              <m.icon size={15} className={m.id === 'full' ? '' : 'muted'} style={{ marginTop: 2, color: m.id === 'full' ? 'var(--warning)' : undefined }} />
              <div className="grow"><div style={{ fontWeight: 500 }}>{m.label}</div><div className="tiny muted">{m.desc}</div></div>
              {!planning && m.id === cur.id && <Check size={14} className="muted" />}
            </div>
          ))}
        </>}
        {(allowsPlan || planning) && <>
          {showModes && <div className="menu-sep" />}
          <div className="menu-item" style={{ cursor: 'pointer', alignItems: 'flex-start' }}
            onClick={() => choose({ planning: !planning })}>
            <PLAN_MODE.icon size={15} className={planning ? '' : 'muted'} style={{ marginTop: 2, color: planning ? 'var(--primary)' : undefined }} />
            <div className="grow"><div style={{ fontWeight: 500 }}>{PLAN_MODE.label}</div><div className="tiny muted">{PLAN_MODE.desc}</div></div>
            {planning && <Check size={14} className="muted" />}
          </div>
        </>}
        {restricted && <div className="tiny muted" style={{ padding: '6px 10px 4px' }}>I permessi cartella del progetto hanno priorità.</div>}
        {isCli && !restricted && <div className="tiny faint" style={{ padding: '6px 10px 4px' }}>Per le CLI la modalità viene tradotta nei loro permessi (es. modifiche ai file consentite in Automatico).</div>}
      </Popover>
    </div>
  )
}

/* ------------------------------------------------------------------ + : allegati, file citati, comandi */
function AddMenu({ disabled, onAttach, onMention, onCommand }) {
  const [open, setOpen] = useState(false)
  const run = (fn) => () => { setOpen(false); fn() }
  return (
    <div style={{ position: 'relative' }}>
      <button className={`icon-btn add-btn ${open ? 'on' : ''}`} disabled={disabled} aria-label="Aggiungi" aria-haspopup="menu" aria-expanded={open}
        data-tip="Allega file, cita un file o usa un comando" onClick={() => setOpen(!open)}><Plus size={18} /></button>
      <Popover open={open} onClose={() => setOpen(false)} style={{ bottom: 40, left: 0, width: 220, padding: 6 }}>
        <button className="menu-item" data-tip="PDF, Office, codice, immagini, audio… oppure trascinali sul campo" data-tip-side="right"
          onClick={run(onAttach)}><Paperclip size={15} className="muted" /><span className="grow">Allega file</span></button>
        <button className="menu-item" onClick={run(onMention)}><AtSign size={15} className="muted" />
          <span className="grow">Cita un file</span><kbd>@</kbd></button>
        <button className="menu-item" onClick={run(onCommand)}><Slash size={15} className="muted" />
          <span className="grow">Comandi e skill</span><kbd>/</kbd></button>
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
    <button className="icon-btn ctx-mini" onClick={(e) => onClick(e.currentTarget.getBoundingClientRect())} aria-label="Gestisci contesto" aria-haspopup="dialog" data-tip={hint}>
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

function imageData(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result)
    reader.onerror = () => reject(new Error(`Impossibile leggere ${file.name}.`))
    reader.readAsDataURL(file)
  })
}

function DraftImage({ file }) {
  const [url, setUrl] = useState(null)
  useEffect(() => {
    const source = URL.createObjectURL(file)
    setUrl(source)
    return () => URL.revokeObjectURL(source)
  }, [file])
  return url && <img src={url} alt={file.name} />
}

export default function Composer({ modelPicker = null, onSend, onStop, onQueue, onContext, streaming, blocked, placeholder, autoFocus, initial, chatId, projectId, context, queued = 0, commands = [] }) {
  const { options, setOptions, setChatMemory, engine, endpoints, toast, chats, projects, models } = useApp()
  const { draft, ready, saving, error, conflict, recovery, change, useCurrent, useSaved, recover } = useComposerDraft(chatId, projectId)
  const { text, textVersion, attachments } = draft
  const setText = useCallback((value) => change((current) => {
    const next = typeof value === 'function' ? value(current.text) : value
    return next === current.text ? current : { ...current, text: next, textVersion: crypto.randomUUID() }
  }), [change])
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

  useEffect(() => {
    if (!ready || initial === undefined) return
    setText(initial)
    if (initial) requestAnimationFrame(() => {
      const el = ta.current
      if (!el) return
      el.focus()
      // Nei modelli di attività il primo [segnaposto] resta selezionato, così si sovrascrive scrivendo.
      const slot = /\[[^\]\n]{1,80}\]/.exec(initial)
      if (slot) el.setSelectionRange(slot.index, slot.index + slot[0].length)
      else el.setSelectionRange(initial.length, initial.length)
    })
  }, [initial, ready, setText])
  useLayoutEffect(() => {
    const el = ta.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 240)}px`
  }, [text])
  useEffect(() => { if (autoFocus && ready) ta.current?.focus() }, [autoFocus, ready])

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
    try {
      if (await command.run(arg) !== false) change((current) => current.textVersion === textVersion
        ? { ...current, text: '', textVersion: '' } : current)
    } catch (e) { toast(e.message, 'error') }
  }

  const toggle = (id) => {
    const s = new Set(options.tools || [])
    if (id === 'memory') { setChatMemory(chatId, !s.has(id) || options.use_memory === false); return }
    s.has(id) ? s.delete(id) : s.add(id)
    setOptions({ tools: [...s] })
  }
  const send = async () => {
    if (!ready || sending) return
    const invoked = !attachments.length && matchCommand(text.trim(), commands, sugg.skillList)
    if (invoked) {
      setTok(null)
      await runCommand(invoked.command, invoked.arg)
      return
    }
    if (blocked || (!text.trim() && !attachments.length)) return
    if (planning && isCli) {
      toast('Per la modalità Piano scegli un modello locale o API.', 'error')
      return
    }
    const inlineImages = attachments.filter((item) => item.inline)
    if (remote?.endpoint && inlineImages.length > 0 && !allowsVision) {
      toast('Scegli un modello con input immagini o rimuovi le immagini dalla bozza.', 'error')
      return
    }
    setSending(true)
    try {
      const images = await Promise.all(inlineImages.map((item) => imageData(item.file)))
      const files = attachments.filter((item) => !item.inline).map((item) => item.file)
      if (await onSend(text.trim(), images, files) === false) return
      const sent = new Set(attachments.map((item) => item.id))
      change((current) => ({
        ...current,
        ...(current.textVersion === textVersion && { text: '', textVersion: '' }),
        attachments: current.attachments.filter((item) => !sent.has(item.id)),
      }))
      setTok(null)
      sugg.refreshFiles()
    } catch (e) {
      toast(e.message, 'error')
    } finally { setSending(false) }
  }
  const addFiles = (list) => {
    if (!ready || !list.length) return
    const added = Array.from(list, (file) => ({ id: crypto.randomUUID(), file, inline: Boolean(allowsVision && file.type.startsWith('image/')) }))
    change((current) => ({ ...current, attachments: [...current.attachments, ...added] }))
  }
  // "Richiedi modifiche" dal pannello del browser: citazione nel testo e ritaglio come immagine allegata.
  const addFilesRef = useRef(addFiles)
  useLayoutEffect(() => { addFilesRef.current = addFiles })
  useEffect(() => {
    const onInsert = async (e) => {
      const { text: quoted = '', images = [] } = e.detail || {}
      if (quoted) setText((current) => (current.trim() ? `${current.trimEnd()}\n\n${quoted}` : quoted))
      const files = await Promise.all(images.filter(Boolean).map(async (url, i) => {
        const blob = await (await fetch(url)).blob()
        return new File([blob], `selezione-pagina-${i + 1}.jpg`, { type: blob.type || 'image/jpeg' })
      }))
      if (files.length) addFilesRef.current(files)
      requestAnimationFrame(() => { const el = ta.current; if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length) } })
    }
    window.addEventListener('lumen:composer-insert', onInsert)
    return () => window.removeEventListener('lumen:composer-insert', onInsert)
  }, [setText])
  const removeAttachment = (id) => change((current) => ({ ...current, attachments: current.attachments.filter((item) => item.id !== id) }))
  // Dal menu +: scrive @ o / nel testo e apre i suggerimenti come se fossero stati digitati.
  const insertTrigger = (kind) => {
    const el = ta.current
    if (!el) return
    let next, caret
    if (kind === '/') {
      next = text.startsWith('/') ? text : `/${text}`
      caret = 1
    } else {
      const at = el.selectionStart ?? text.length
      const before = text.slice(0, at)
      const lead = before && !/\s$/.test(before) ? ' ' : ''
      next = `${before}${lead}@${text.slice(at)}`
      caret = at + lead.length + 1
    }
    setText(next)
    requestAnimationFrame(() => { el.focus(); el.setSelectionRange(caret, caret); updateTok(next, caret) })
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

  const canSend = ready && Boolean(text.trim() || attachments.length)
  return (
    <>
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
      {attachments.length > 0 && <div className="attach-row">
        {attachments.map(({ id, file, inline }) => <div key={id} className={`attach${inline ? '' : ' file-chip'}`}>
          {inline ? <DraftImage file={file} /> : <><FileText size={15} />
            <div className="grow" style={{ minWidth: 0 }}><div className="ellipsis small" style={{ fontWeight: 500 }}>{file.name}</div>
              <div className="tiny faint">{fmtBytes(file.size)}</div></div></>}
          <button aria-label={`Rimuovi ${file.name}`} onClick={() => removeAttachment(id)}><X size={12} /></button>
        </div>)}
      </div>}
      <textarea ref={ta} rows={1} value={text} disabled={!ready}
        placeholder={!ready ? 'Apro la bozza…' : placeholder || (streaming ? 'Scrivi il prossimo messaggio: parte quando il modello ha finito…' : 'Scrivi un messaggio…')}
        onChange={(e) => { setText(e.target.value); updateTok(e.target.value, e.target.selectionStart) }}
        onClick={(e) => updateTok(text, e.currentTarget.selectionStart)}
        onBlur={() => setTimeout(() => setTok(null), 120)}
        onPaste={(e) => { if (e.clipboardData.files.length) { addFiles(e.clipboardData.files); e.preventDefault() } }}
        onKeyDown={onKeyDown} />
      {(text || attachments.length > 0 || recovery) && <div className="composer-draft-state tiny muted">
        <span role="status">{error ? 'Salvataggio della bozza non disponibile.' : saving ? 'Salvataggio bozza…'
          : conflict ? 'Una modifica da un’altra finestra è già salvata. Questa bozza è conservata a parte.'
          : recovery ? 'È disponibile una bozza recuperata.' : 'Bozza salvata in questo browser.'}</span>
        {conflict ? <div className="row">
          <button className="btn sm" disabled={saving} onClick={useCurrent}>Usa questa bozza</button>
          <button className="btn sm ghost" disabled={saving} onClick={useSaved}>Apri la bozza salvata</button>
        </div> : recovery && <button className="btn sm ghost" disabled={saving} onClick={recover}>Ripristina bozza recuperata</button>}
      </div>}
      <div className="composer-row">
        <input ref={fileRef} type="file" multiple hidden onChange={(e) => { addFiles(e.target.files); e.target.value = '' }} />
        <AddMenu disabled={!ready} onAttach={() => fileRef.current?.click()} onMention={() => insertTrigger('@')} onCommand={() => insertTrigger('/')} />
        {allowsTools && <>
          <button className={`chip ${enabled.has('web') ? 'on' : ''}`} aria-pressed={enabled.has('web')} data-tip={TOOL_GROUPS[0].tip}
            onClick={() => toggle('web')}><Globe size={14} /> Web</button>
          {enabled.has('browser') && <button className="chip on composer-browser-chip"
            data-tip="Il modello può navigare nel pannello accanto alla chat · clic per disattivare"
            onClick={() => toggle('browser')}><Monitor size={14} /> Browser <X size={12} /></button>}
          <div style={{ position: 'relative' }}>
            <button className={`chip ${enabled.size > (enabled.has('web') ? 1 : 0) ? 'on' : ''}`} aria-expanded={toolsOpen}
              data-tip="Scegli gli strumenti che il modello può usare" onClick={() => setToolsOpen(!toolsOpen)}>
              <Wrench size={14} /> Strumenti {enabled.size - (enabled.has('web') ? 1 : 0) > 0 && <span>· {enabled.size - (enabled.has('web') ? 1 : 0)}</span>}
            </button>
            <Popover open={toolsOpen} onClose={() => setToolsOpen(false)} style={{ bottom: 40, left: 0, width: 260, padding: 6 }}>
              <div className="menu-head">Strumenti del modello</div>
              {TOOL_GROUPS.filter((g) => g.id !== 'web' && (g.id !== 'images' || canGenerateImages) &&
                (!(restricted || planning) || (g.id !== 'mcp' && g.id !== 'browser'))).map((g) => (
                <div key={g.id} className="menu-item" style={{ cursor: 'pointer' }} data-tip-side="right"
                  data-tip={planning && g.id === 'files' ? 'In modalità Piano legge i file ma non li modifica' : g.tip} onClick={() => toggle(g.id)}>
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
          {queued > 0 && (onQueue ? <button className="chip" onClick={onQueue} aria-label={`Gestisci coda (${queued})`} aria-haspopup="dialog">
            <ListPlus size={13} /> {queued} in coda
          </button> : <span className="tiny muted row"><ListPlus size={13} /> {queued} in coda</span>)}
          {streaming && <button className={canSend ? 'icon-btn' : 'send-btn'} data-tip="Interrompi" aria-label="Interrompi" onClick={onStop}>
            <Square size={13} fill="currentColor" />
          </button>}
          {(!streaming || canSend) && <button className="send-btn" aria-label={streaming ? 'Metti in coda' : 'Invia'} data-tip={streaming ? 'Metti in coda' : undefined}
            disabled={!canSend || blocked || sending} onClick={send}>
            {streaming ? <ListPlus size={17} /> : <ArrowUp size={18} />}
          </button>}
        </div>
      </div>
    </div>
    <div className="composer-bar">
      <PermissionPicker restricted={restricted} showModes={isCli || allowsTools} allowsPlan={!isCli} />
      <div className="composer-bar-right">
        {modelPicker}
        <EffortPicker />
        {onContext && <ContextRing context={context} onClick={onContext} />}
      </div>
    </div>
    </>
  )
}
