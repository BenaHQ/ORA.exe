import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ArrowLeft, ArrowRight, Check, Download, FileText, Hand, History, LoaderCircle, Monitor, MoreHorizontal, RotateCw,
  Maximize2, Minimize2, ScanText, Settings, ShieldAlert, Square, Trash2, X,
} from 'lucide-react'
import { api, streamGet } from './api'
import { useApp } from './store'
import { Modal, Popover } from './ui'
import Approval from './ToolApproval'
import OfficePreview, { OFFICE_FILE } from './OfficePreview'
import NativeBrowser, { inShell, omniboxTarget } from './NativeBrowser'
import { listen } from '@tauri-apps/api/event'
import { invoke } from '@tauri-apps/api/core'

const VIEW_W = 1280
const VIEW_H = 800
const SPECIAL_KEYS = new Set(['Enter', 'Backspace', 'Tab', 'Escape', 'Delete', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
  'Home', 'End', 'PageUp', 'PageDown'])
const RAW_FILE = /\.(pdf|txt|md|csv|png|jpe?g|gif|webp)$/i

/** Inserisce testo (e immagini come data URL) nel compositore della chat aperta. */
export function insertIntoComposer({ text, images = [] }) {
  window.dispatchEvent(new CustomEvent('lumen:composer-insert', { detail: { text, images } }))
}

function Countdown({ expires }) {
  const [left, setLeft] = useState(() => Math.max(0, Math.round(expires - Date.now() / 1000)))
  useEffect(() => {
    const iv = setInterval(() => setLeft(Math.max(0, Math.round(expires - Date.now() / 1000))), 1000)
    return () => clearInterval(iv)
  }, [expires])
  return <span className="tiny muted">Scade tra {left} s</span>
}

function HistoryDialog({ onClose, onOpen }) {
  const { toast } = useApp()
  const [q, setQ] = useState('')
  const [rows, setRows] = useState(null)
  useEffect(() => {
    const t = setTimeout(() => api.get(`/api/browser/history?q=${encodeURIComponent(q)}`).then(setRows).catch((e) => toast(e.message, 'error')), 200)
    return () => clearTimeout(t)
  }, [q, toast])
  const clear = async () => {
    if (!window.confirm('Cancellare tutta la cronologia del browser integrato?')) return
    await api.del('/api/browser/history')
    setRows([])
    toast('Cronologia cancellata')
  }
  return (
    <Modal title="Cronologia del browser" onClose={onClose} width={620}
      footer={<><button className="btn danger" onClick={clear}><Trash2 size={14} /> Cancella cronologia</button>
        <button className="btn" onClick={onClose}>Chiudi</button></>}>
      <input className="input" autoFocus placeholder="Cerca per titolo o indirizzo" value={q} onChange={(e) => setQ(e.target.value)} />
      <div className="browser-history">
        {rows === null ? <div className="muted small"><LoaderCircle size={14} className="spin" /> Caricamento…</div>
          : rows.length === 0 ? <div className="muted small">Nessuna pagina.</div>
            : rows.map((r, i) => (
              <button key={i} className="browser-history-row" onClick={() => { onOpen(r.url); onClose() }}>
                <span className="ellipsis">{r.title || r.url}</span>
                <span className="tiny faint ellipsis">{r.url}</span>
                <span className="tiny faint">{new Date(r.ts * 1000).toLocaleString('it-IT', { dateStyle: 'short', timeStyle: 'short' })}</span>
              </button>))}
      </div>
    </Modal>
  )
}

function AskBox({ preview, image, placeholder, onCancel, onSubmit }) {
  const [q, setQ] = useState('')
  return (
    <div className="browser-ask">
      <div className="row" style={{ alignItems: 'flex-start', gap: 10 }}>
        {image && <img src={image} alt="selezione" className="browser-ask-img" />}
        <div className="tiny muted browser-ask-text">{preview || 'Nessun testo nell’area selezionata: verrà inviata l’immagine.'}</div>
      </div>
      <textarea className="input" rows={2} autoFocus placeholder={placeholder} value={q} onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); onSubmit(q) } }} />
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button className="btn sm ghost" onClick={onCancel}>Annulla</button>
        <button className="btn sm primary" onClick={() => onSubmit(q)}><Check size={14} /> Aggiungi alla chat</button>
      </div>
    </div>
  )
}

function quote(text) {
  return text.split('\n').map((l) => `> ${l}`).join('\n')
}

/** Visore dei file accanto alla chat, con "Richiedi modifiche" sul testo selezionato. */
function DocumentView({ chatId, file }) {
  const frame = useRef(null)
  const [ask, setAsk] = useState(null)
  const raw = RAW_FILE.test(file.path)
  const src = `/api/chats/${chatId}/workspace/raw?path=${encodeURIComponent(file.path)}`
  const requestEdits = () => {
    let text = ''
    try { text = frame.current?.contentWindow?.getSelection()?.toString() || '' } catch { /* visore PDF o anteprima isolata */ }
    if (!text) text = window.getSelection()?.toString() || ''
    setAsk({ text: text.trim().slice(0, 4000) })
  }
  return (
    <div className="browser-doc">
      <div className="browser-bar">
        <FileText size={15} className="muted" /><span className="grow ellipsis small" title={file.path}>{file.name || file.path}</span>
        <button className="btn sm" title="Seleziona un passaggio e chiedi una modifica al modello" onClick={requestEdits}>
          <ScanText size={14} /> Richiedi modifiche</button>
      </div>
      {ask && <AskBox preview={ask.text || 'Seleziona del testo nel documento per citarlo, oppure scrivi direttamente la richiesta.'}
        placeholder="Cosa vuoi cambiare o chiedere?" onCancel={() => setAsk(null)}
        onSubmit={(q) => {
          const head = `Sul file \`${file.path}\`${ask.text ? ', il passaggio:' : ':'}`
          insertIntoComposer({ text: [head, ask.text && quote(ask.text), q].filter(Boolean).join('\n\n') })
          setAsk(null)
        }} />}
      <div className="browser-doc-body">
        {OFFICE_FILE.test(file.path) ? <OfficePreview chatId={chatId} path={file.path} />
          : raw ? <iframe ref={frame} title={file.name} src={src} className="browser-doc-frame" />
            : <div className="empty" style={{ margin: 24, border: 0 }}><FileText size={28} /><div>Formato non visualizzabile qui.</div></div>}
      </div>
    </div>
  )
}

export default function BrowserPanel({ chatId, onClose, streaming, approval, onApprove, onStop, doc, onCloseDoc }) {
  const { toast, nav } = useApp()
  const [st, setSt] = useState({ open: false })
  const [frame, setFrame] = useState(null)
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [menu, setMenu] = useState(false)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [blocked, setBlocked] = useState(null)
  const [challenge, setChallenge] = useState(null)
  const [downloads, setDownloads] = useState([])
  const [full, setFull] = useState(false)
  useEffect(() => {
    if (!full) return
    const k = (e) => { if (e.key === 'Escape' && !document.querySelector('.overlay')) setFull(false) }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [full])
  const [manual, setManual] = useState(false)
  const [select, setSelect] = useState(null)       // null | { start, end } in coordinate del pannello
  const [selecting, setSelecting] = useState(false)
  const [ask, setAsk] = useState(null)
  const [tab, setTab] = useState(doc ? 'doc' : 'web')
  // Nella shell desktop la vista è nativa (WebView2); il motore attuale resta selezionabile nelle impostazioni.
  const [engine, setEngine] = useState(inShell ? null : 'legacy')
  const native = inShell && engine === 'native'
  const screen = useRef(null)
  const editingUrl = useRef(false)
  const wheel = useRef({ dy: 0, t: null })

  useEffect(() => { if (doc) setTab('doc') }, [doc])
  // L'agente apre una pagina: la vista web torna in primo piano anche se era aperto un documento
  useEffect(() => {
    if (!inShell) return
    let off = null
    listen('lumen-agent', ({ payload }) => { if (payload?.kind === 'open') setTab('web') }).then((u) => { off = u })
    return () => off?.()
  }, [])
  useEffect(() => {
    if (!inShell) return
    api.get('/api/browser/settings').then((s) => {
      setEngine(s.engine === 'legacy' ? 'legacy' : 'native')
      // Ricerche non salvate (default): la shell cancella la cronologia interna di WebView2 all'avvio e all'uscita.
      invoke('browser_view_privacy', { saveSearches: !!s.save_searches }).catch(() => {})
    }).catch(() => setEngine('native'))
  }, [])

  // Vista dal vivo: frame dello screencast e navigazioni via SSE, con riconnessione.
  useEffect(() => {
    if (engine !== 'legacy') return
    const ctrl = new AbortController()
    let stopped = false
    const onEvent = (ev) => {
      if (ev.type === 'frame') setFrame(ev.data)
      else if (ev.type === 'state') {
        setSt(ev)
        if (ev.screenshot) setFrame(ev.screenshot)
        if (ev.url && !editingUrl.current) setUrl(ev.url)
        setDownloads(ev.downloads || [])
        setChallenge(['interstitial', 'blocking'].includes(ev.challenge?.state) ? ev.challenge : null)
      } else if (ev.type === 'nav') {
        setSt((s) => ({ ...s, open: true, url: ev.url, title: ev.title ?? s.title, loading: ev.loading }))
        if (!editingUrl.current && ev.url) setUrl(ev.url)
      } else if (ev.type === 'challenge') {
        // Lo stato arriva confermato dal motore: l'avviso compare e sparisce anche senza navigazione.
        setChallenge(['interstitial', 'blocking'].includes(ev.state) ? ev : null)
      } else if (ev.type === 'blocked') {
        setBlocked(ev.reason)
      } else if (ev.type === 'download') {
        setDownloads((list) => {
          const rest = list.filter((d) => d.id !== ev.id)
          return ev.state === 'pending' ? [...rest, ev] : rest
        })
        if (ev.state === 'saved') toast(`Download salvato: ${ev.name}`)
        else if (ev.state === 'blocked') toast(`Download bloccato: ${ev.name}`, 'error')
      } else if (ev.type === 'closed') {
        setSt({ open: false, available: true }); setFrame(null)
      }
    }
    const loop = async () => {
      while (!stopped) {
        try { await streamGet('/api/browser/stream', onEvent, ctrl.signal) } catch { /* riconnessione */ }
        if (stopped) break
        await new Promise((r) => setTimeout(r, 2000))
      }
    }
    loop()
    return () => { stopped = true; ctrl.abort() }
  }, [toast, engine])

  useEffect(() => { if (!blocked) return; const t = setTimeout(() => setBlocked(null), 6000); return () => clearTimeout(t) }, [blocked])
  useEffect(() => { if (!streaming) setManual(false) }, [streaming])

  const post = useCallback(async (path, body) => {
    try { const s = await api.post(path, body); if (s?.url) setSt(s); return s } catch (e) { toast(e.message, 'error') }
  }, [toast])

  const go = async (target = url) => {
    const value = target.trim()
    if (!value) return
    setBusy(true); editingUrl.current = false
    setTab('web')
    // Come in un browser normale: un indirizzo si apre, qualsiasi altra cosa diventa una ricerca.
    await post('/api/browser/open', { url: omniboxTarget(value) })
    setBusy(false)
  }

  const point = (e) => {
    const r = screen.current.getBoundingClientRect()
    return { x: Math.round((e.clientX - r.left) / r.width * VIEW_W), y: Math.round((e.clientY - r.top) / r.height * VIEW_H),
      px: e.clientX - r.left, py: e.clientY - r.top }
  }
  const input = (body) => {
    if (streaming) setManual(true)
    api.post('/api/browser/input', body).catch((e) => toast(e.message, 'error'))
  }

  const onMouseDown = (e) => {
    if (!selecting) return
    const p = point(e)
    setSelect({ start: p, end: p })
  }
  const onMouseMove = (e) => {
    if (selecting && select) setSelect((s) => s && ({ ...s, end: point(e) }))
  }
  const onMouseUp = async () => {
    if (!selecting || !select) return
    const { start, end } = select
    const rect = { x: Math.min(start.x, end.x), y: Math.min(start.y, end.y), w: Math.abs(end.x - start.x), h: Math.abs(end.y - start.y) }
    setSelecting(false); setSelect(null)
    if (rect.w < 6 || rect.h < 6) return
    try { setAsk(await api.post('/api/browser/selection', rect)) } catch (e) { toast(e.message, 'error') }
  }
  const onClick = (e) => {
    if (selecting || !frame) return
    screen.current?.focus()
    const p = point(e)
    input({ kind: 'click', x: p.x, y: p.y, double: e.detail === 2 })
  }
  const onWheel = (e) => {
    if (!frame) return
    wheel.current.dy += e.deltaY
    if (wheel.current.t) return
    wheel.current.t = setTimeout(() => {
      const dy = wheel.current.dy
      wheel.current = { dy: 0, t: null }
      input({ kind: 'scroll', dy })
    }, 80)
  }
  const onKeyDown = (e) => {
    if (!frame || selecting) return
    const mod = e.ctrlKey || e.metaKey || e.altKey
    if (!mod && e.key.length === 1) { e.preventDefault(); input({ kind: 'type', text: e.key }); return }
    if (SPECIAL_KEYS.has(e.key) || (mod && e.key.length === 1)) {
      e.preventDefault()
      const key = mod ? `${e.ctrlKey || e.metaKey ? 'Control+' : ''}${e.altKey ? 'Alt+' : ''}${e.shiftKey ? 'Shift+' : ''}${e.key}` : (e.shiftKey && e.key === 'Tab' ? 'Shift+Tab' : e.key)
      input({ kind: 'key', key })
    }
  }

  const decideDownload = async (id, decision) => {
    try { await api.post(`/api/browser/downloads/${id}`, { decision }); setDownloads((l) => l.filter((d) => d.id !== id)) }
    catch (e) { toast(e.message, 'error') }
  }

  const browserApproval = approval?.surface === 'browser' ? approval : null
  const rect = select && {
    left: Math.min(select.start.px, select.end.px), top: Math.min(select.start.py, select.end.py),
    width: Math.abs(select.end.px - select.start.px), height: Math.abs(select.end.py - select.start.py),
  }

  const extras = <>
        {ask && <AskBox preview={ask.text} image={ask.image} placeholder="Cosa vuoi chiedere su questa parte della pagina?"
          onCancel={() => setAsk(null)} onSubmit={(q) => {
            const head = `Dalla pagina «${ask.title || ask.url}» (${ask.url}):`
            insertIntoComposer({ text: [head, ask.text && quote(ask.text), q].filter(Boolean).join('\n\n'), images: [ask.image] })
            setAsk(null)
          }} />}
        {downloads.map((d) => (
          <div key={d.id} className="browser-approval">
            <div className="row small" style={{ fontWeight: 600 }}><Download size={15} /> Scaricare «{d.name}»?</div>
            <div className="tiny faint ellipsis">{d.url}</div>
            <div className="row">
              <button className="btn primary sm" onClick={() => decideDownload(d.id, 'allow')}><Check size={14} /> Consenti</button>
              <button className="btn sm danger" onClick={() => decideDownload(d.id, 'deny')}><X size={14} /> Nega</button>
            </div>
          </div>))}
        {browserApproval && <div className="browser-approval">
          {browserApproval.reason && <div className="row small"><Hand size={14} /> {browserApproval.reason}</div>}
          <Approval ap={browserApproval} onDecide={onApprove} />
          {browserApproval.expires && <Countdown expires={browserApproval.expires} />}
        </div>}
  </>

  return (
    <div className={`side-panel wide browser-panel ${full ? 'full' : ''}`}>
      <div className="sp-head"><Monitor size={16} />
        <h4 className="ellipsis" title={st.title || ''}>{tab === 'doc' && doc ? 'Documento' : (st.title || 'Browser integrato')}</h4>
        {streaming && <span className="chip browser-live"><span className="dot" /> {manual ? 'Stai controllando tu' : 'Il modello sta navigando'}</span>}
        {streaming && <button className="btn sm" title="Ferma il modello: completa tu il passaggio, poi chiedigli di continuare" onClick={onStop}>
          <Square size={12} fill="currentColor" /> Stop</button>}
        <button className="icon-btn sm" data-tip={full ? 'Esci dallo schermo intero (Esc)' : 'Schermo intero'}
          aria-label={full ? 'Esci dallo schermo intero' : 'Schermo intero'} onClick={() => setFull(!full)}>
          {full ? <Minimize2 size={14} /> : <Maximize2 size={14} />}</button>
        <button className="icon-btn sm" title="Chiudi pannello" onClick={onClose}><X size={15} /></button>
      </div>
      {doc && <div className="seg sm browser-tabs">
        <button className={tab === 'web' ? 'on' : ''} onClick={() => setTab('web')}><Monitor size={13} /> Web</button>
        <button className={tab === 'doc' ? 'on' : ''} onClick={() => setTab('doc')}><FileText size={13} /> <span className="ellipsis">{doc.name}</span></button>
        <button title="Chiudi documento" onClick={() => { setTab('web'); onCloseDoc?.() }}><X size={12} /></button>
      </div>}
      {native && <div style={{ display: tab === 'doc' && doc ? 'none' : 'contents' }}>
        <NativeBrowser active={!(tab === 'doc' && doc)} onOpenHistory={() => setHistoryOpen(true)} onOpenSettings={() => nav('/tools')} onAsk={setAsk} />
        {extras}
      </div>}
      {tab === 'doc' && doc ? <DocumentView chatId={chatId} file={doc} /> : !native && <div className="browser-view">
        <div className="browser-bar">
          <button className="icon-btn sm" title="Indietro" disabled={!st.open} onClick={() => post('/api/browser/back')}><ArrowLeft size={14} /></button>
          <button className="icon-btn sm" title="Avanti" disabled={!st.open} onClick={() => post('/api/browser/forward')}><ArrowRight size={14} /></button>
          <button className="icon-btn sm" title="Ricarica" disabled={!st.open} onClick={() => post('/api/browser/reload')}>
            {st.loading ? <LoaderCircle size={14} className="spin" /> : <RotateCw size={14} />}</button>
          <input className="input" value={url} placeholder="Cerca o scrivi un indirizzo" onChange={(e) => setUrl(e.target.value)}
            onFocus={(e) => { editingUrl.current = true; e.target.select() }} onBlur={() => { editingUrl.current = false }}
            onKeyDown={(e) => { if (e.key === 'Enter') go() }} />
          <button className="icon-btn sm" title="Vai" onClick={() => go()}>{busy ? <LoaderCircle size={14} className="spin" /> : <ArrowRight size={14} />}</button>
          <button className={`icon-btn sm ${selecting ? 'on' : ''}`} disabled={!frame}
            title="Richiedi modifiche: trascina un riquadro sulla pagina e fai una domanda al modello"
            onClick={() => { setSelecting((v) => !v); setSelect(null) }}><ScanText size={14} /></button>
          <div style={{ position: 'relative' }}>
            <button className="icon-btn sm" title="Altro" onClick={() => setMenu(!menu)}><MoreHorizontal size={14} /></button>
            <Popover open={menu} onClose={() => setMenu(false)} style={{ top: 34, right: 0, width: 230, padding: 6 }}>
              <div className="menu-item" onClick={() => { setMenu(false); setHistoryOpen(true) }}><History size={15} className="muted" /> Cronologia</div>
              <div className="menu-item" onClick={() => { setMenu(false); nav('/tools') }}><Settings size={15} className="muted" /> Permessi del browser</div>
              <div className="menu-item" onClick={async () => { setMenu(false); await post('/api/browser/close'); setFrame(null); setSt({ open: false, available: true }) }}>
                <X size={15} className="muted" /> Chiudi il browser</div>
            </Popover>
          </div>
        </div>
        {selecting && <div className="browser-note tiny"><ScanText size={13} /> Trascina un riquadro sulla parte della pagina da citare.</div>}
        {challenge && <div className="browser-note warn tiny"><ShieldAlert size={13} /> {challenge.state === 'interstitial'
          ? 'Il sito chiede una verifica prima di mostrare la pagina: completala tu qui sotto, poi di’ al modello di continuare.'
          : 'Un modulo di questa pagina chiede una verifica: completala tu qui sotto, poi di’ al modello di continuare.'}</div>}
        {blocked && <div className="browser-note warn tiny"><ShieldAlert size={13} /> {blocked}</div>}
        <div className="browser-screen">
          {frame
            ? <div ref={screen} className={`browser-live-view ${selecting ? 'selecting' : ''}`} tabIndex={0}
              onClick={onClick} onWheel={onWheel} onKeyDown={onKeyDown}
              onMouseDown={onMouseDown} onMouseMove={onMouseMove} onMouseUp={onMouseUp}
              onContextMenu={(e) => e.preventDefault()}>
              <img src={`data:image/jpeg;base64,${frame}`} alt={st.title || 'pagina'} draggable={false} />
              {rect && <div className="browser-select-rect" style={rect} />}
            </div>
            : <div className="empty" style={{ margin: 24, border: 0 }}><Monitor size={30} /><div>
              {st.available === false ? 'Nessun Chrome o Edge trovato sul sistema.'
                : 'Scrivi un indirizzo, oppure attiva Browser dal menu Strumenti e chiedi al modello di navigare: lo vedrai qui dal vivo.'}</div></div>}
        </div>
        {extras}
        <div className="tiny faint" style={{ padding: '6px 12px' }}>
          Puoi cliccare e scrivere direttamente nella pagina. Profilo separato dal tuo Chrome: password e pagamenti li inserisci tu.</div>
      </div>}
      {historyOpen && <HistoryDialog onClose={() => setHistoryOpen(false)} onOpen={(u) => { setUrl(u); go(u) }} />}
    </div>
  )
}
