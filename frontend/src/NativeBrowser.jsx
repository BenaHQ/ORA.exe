// Browser nativo della shell desktop: ogni scheda è una WebView2 vera, posizionata sopra il segnaposto del
// pannello. Niente fotogrammi JPEG: la pagina si disegna e si usa direttamente. Sotto menu e dialoghi la vista
// viene sostituita da una sua cattura statica ("congelata"), perché una vista nativa sta sopra all'HTML.
import { useCallback, useEffect, useRef, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'
import {
  ArrowLeft, ArrowRight, Check, Download, History, LoaderCircle, Plus, RotateCw, ScanText, Settings, ShieldAlert, X,
} from 'lucide-react'
import { api } from './api'
import CHALLENGE_SRC from '../../backend/lumen/challenge.js?raw'

export const inShell = typeof window !== 'undefined' && !!window.__TAURI_INTERNALS__

const CHALLENGE = CHALLENGE_SRC.split('\n').filter((l) => !l.trim().startsWith('//')).join('\n')
const ALARM = new Set(['interstitial', 'blocking'])
const POLL_MS = 1500
// Impronta della pagina visibile: se cambia, l'immagine pronta non vale più
const PAGE_KEY = "[location.href, scrollX, scrollY, innerWidth, innerHeight, document.documentElement.scrollHeight].join('|')"
const SELECTION = `(rect) => {
  const parts = [], seen = new Set(), range = document.createRange()
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  while (walker.nextNode()) {
    const node = walker.currentNode, value = node.nodeValue.replace(/\\s+/g, ' ').trim()
    if (!value) continue
    range.selectNodeContents(node)
    for (const r of range.getClientRects()) {
      if (r.right >= rect.x && r.left <= rect.x + rect.w && r.bottom >= rect.y && r.top <= rect.y + rect.h) {
        if (!seen.has(node)) { seen.add(node); parts.push(value) }
        break
      }
    }
  }
  return { text: parts.join(' ').slice(0, 4000), width: innerWidth, title: document.title, url: location.href }
}`

let seq = 0
// Le viste native sopravvivono alla chiusura del pannello (restano nascoste nella shell): l'elenco delle schede
// vive qui, fuori dal componente, così riaprendo il pannello si ritrovano le stesse schede.
const saved = { tabs: null, cur: null, touched: false }
// Schede la cui vista ha già ricevuto un indirizzo: le altre (nuove, con la pagina iniziale) lo ricevono al primo posizionamento.
const started = new Set()

// Indirizzi che l'agente chiede di aprire quando nessuna scheda è visibile (la shell manda 'lumen-agent'):
// si accodano qui e il pannello li apre appena montato.
const agentQueue = []
const agentSubs = new Set()
export function queueAgentOpen(url, newTab) {
  agentQueue.push({ url, newTab })
  agentSubs.forEach((f) => f())
}
// Pagina iniziale delle nuove schede (impostazioni del browser); DuckDuckGo finché non arrivano le impostazioni.
export const home = { url: 'https://duckduckgo.com/' }
export function refreshHome() {
  return api.get('/api/browser/settings').then((cfg) => { home.url = cfg.home_page ?? home.url }).catch(() => {})
}
const newTab = (url = '') => ({ id: `t${Date.now().toString(36)}${(seq++).toString(36)}`, url, title: url ? '' : 'Nuova scheda', loading: !!url, back: false, fwd: false, challenge: null, next: null })

// Come in un browser normale: un indirizzo si apre, una frase diventa una ricerca DuckDuckGo.
export function omniboxTarget(value) {
  const v = value.trim()
  if (!v) return null
  if (/^https?:\/\//i.test(v)) return v
  if (/^[^\s/]+\.[a-z]{2,}(:\d+)?(\/\S*)?$/i.test(v) || /^(localhost|\d{1,3}(\.\d{1,3}){3})(:\d+)?(\/\S*)?$/i.test(v)) return `https://${v}`
  return `https://duckduckgo.com/?q=${encodeURIComponent(v)}`
}

export default function NativeBrowser({ active, onOpenHistory, onOpenSettings, onAsk }) {
  const [tabs, setTabs] = useState(() => saved.tabs || [newTab(home.url)])
  const [cur, setCur] = useState(() => (saved.tabs && saved.cur) || tabs[0].id)
  const [address, setAddress] = useState(() => tabs.find((t) => t.id === cur)?.url || '')
  // Impostazioni aggiornate: la prima scheda, se è ancora vuota o sulla vecchia pagina iniziale, segue la nuova.
  useEffect(() => {
    const before = home.url
    refreshHome().then(() => {
      if (home.url === before) return
      setTabs((l) => l.length === 1 && (!l[0].url || l[0].url === before) && !saved.touched
        ? [{ ...l[0], url: home.url, title: home.url ? '' : 'Nuova scheda', loading: !!home.url }] : l)
      setAddress((a) => (!a || a === before ? home.url : a))
    })
  }, [])
  useEffect(() => { saved.tabs = tabs; saved.cur = cur }, [tabs, cur])
  const [overlay, setOverlay] = useState(false)
  const [selecting, setSelecting] = useState(false)
  const [sel, setSel] = useState(null)
  const [shot, setShot] = useState(null)
  const [note, setNote] = useState(null)
  const [downloads, setDownloads] = useState([])
  const holder = useRef(null)
  const onDownload = useRef(() => {})
  const editing = useRef(false)
  // Immagine pronta della scheda attiva, per mostrare subito menu e dialoghi sopra la pagina (vedi tick).
  const shots = useRef({})
  const frozenRef = useRef(false)
  const tabsRef = useRef(tabs)
  tabsRef.current = tabs
  const tab = tabs.find((t) => t.id === cur) || tabs[0]
  const frozen = overlay || selecting
  frozenRef.current = frozen

  const patch = useCallback((id, p) => setTabs((l) => l.map((t) => (t.id === id ? { ...t, ...(typeof p === 'function' ? p(t) : p) } : t))), [])

  const bounds = () => {
    const r = holder.current.getBoundingClientRect()
    return { x: r.left, y: r.top, width: r.width, height: r.height, viewportWidth: window.innerWidth }
  }
  const show = useCallback((id, url) => {
    if (!holder.current) return Promise.resolve()
    if (url == null && !started.has(id)) url = tabsRef.current.find((t) => t.id === id)?.url || null
    if (url) started.add(id)
    return invoke('browser_view_show', { tab: id, url: url ?? null, bounds: bounds() }).catch((e) => setNote(String(e)))
  }, [])

  // Posizione della vista: segue il segnaposto (ridimensionamenti, zoom dell'interfaccia, scorrimento del layout).
  const hasPage = !!tab.url
  useEffect(() => {
    if (!active || frozen) return
    if (!hasPage) { invoke('browser_view_park').catch(() => {}); return }
    let raf = 0
    const place = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(() => show(cur)) }
    place()
    const ro = new ResizeObserver(place)
    ro.observe(holder.current)
    window.addEventListener('resize', place)
    return () => { cancelAnimationFrame(raf); ro.disconnect(); window.removeEventListener('resize', place) }
  }, [active, frozen, cur, show, hasPage])

  // Congelamento: cattura statica al posto della vista mentre un menu o un dialogo le stanno sopra.
  useEffect(() => {
    if (!frozen) { setShot(null); return }
    let gone = false
    const id = cur
    const sh = shots.current[id]
    // Ogni immagine si decodifica prima di mostrarla: niente fotogramma vuoto tra la vista e la sua cattura.
    const decode = (img) => (img ? new Promise((r) => { const im = new Image(); im.onload = im.onerror = () => r(img); im.src = img }) : Promise.resolve(null))
    const later = (f) => requestAnimationFrame(() => requestAnimationFrame(() => { if (!gone) f() }))
    const show = (src) => { if (!gone && src) setShot(src) }
    // Prima la vista esce solo dalla finestra e continua a disegnare: chiudendo un menu torna subito, senza il
    // fotogramma bianco di una WebView2 nascosta e ridisegnata. Se il blocco dura, si parcheggia davvero.
    let sleep = 0
    const park = () => {
      invoke('browser_view_stash', { tab: id }).catch(() => {})
      clearTimeout(sleep)
      sleep = setTimeout(() => { if (!gone) invoke('browser_view_park', { keep: true }).catch(() => {}) }, 4000)
    }
    const capture = () => invoke('browser_view_capture', { tab: id }).catch(() => null).then(decode)
    if (!sh?.img) {
      // Nessuna immagine pronta (pagina appena aperta): la vista resta finché la cattura non è pronta.
      capture().then((src) => { show(src); later(park) })
    } else {
      invoke('browser_view_eval', { tab: id, script: PAGE_KEY }).catch(() => null).then((k) => decode(sh.img).then((img) => {
        show(img)
        if (k === sh.key && !selecting) { later(park); return }
        // Pagina cambiata da poco (scroll, caricamento): il menu compare subito sopra l'ultima immagine,
        // la vista esce dalla finestra continuando a disegnare e l'immagine si aggiorna appena catturata.
        later(() => invoke('browser_view_stash', { tab: id }).catch(() => {})
          .then(capture).then((src) => { if (gone) return; show(src); if (src) { sh.img = src; sh.key = k } later(park) }))
      }))
    }
    return () => { gone = true; clearTimeout(sleep) }
  }, [frozen, cur, selecting])

  useEffect(() => {
    if (!active) invoke('browser_view_park').catch(() => {})
  }, [active])
  useEffect(() => () => { invoke('browser_view_park').catch(() => {}) }, [])

  // Dialoghi e palette dell'app sopra il pannello
  useEffect(() => {
    const check = () => setOverlay(!!document.querySelector('.overlay, .palette-overlay'))
    check()
    const mo = new MutationObserver(check)
    mo.observe(document.body, { childList: true, subtree: true })
    return () => mo.disconnect()
  }, [])

  // Toast e card degli aggiornamenti si spostano a sinistra del pannello
  useEffect(() => {
    const el = holder.current?.closest('.side-panel')
    if (!el) return
    const set = () => document.body.style.setProperty('--native-browser-w', `${el.getBoundingClientRect().width}px`)
    set()
    document.body.classList.add('native-browser-open')
    const ro = new ResizeObserver(set)
    ro.observe(el)
    return () => { ro.disconnect(); document.body.classList.remove('native-browser-open') }
  }, [])

  // Eventi della shell: caricamenti, nuove finestre (diventano schede), navigazioni rifiutate.
  useEffect(() => {
    let off = null
    listen('lumen-browser', ({ payload: p }) => {
      if (p.kind === 'load') patch(p.tab, (t) => ({ loading: p.loading, url: p.url === 'about:blank' ? t.url : p.url }))
      else if (p.kind === 'new-tab') { const t = newTab(p.url); setTabs((l) => [...l, t]); setCur(t.id); setTimeout(() => show(t.id, p.url), 0) }
      else if (p.kind === 'blocked') setNote(p.reason)
      else if (p.kind === 'download') onDownload.current(p)
    }).then((u) => { off = u })
    return () => off?.()
  }, [patch, show])

  // Stato della scheda attiva e verifiche anti-bot: valutati a intervalli, senza listener nella pagina.
  useEffect(() => {
    if (!active) return
    let stop = false
    const tick = async () => {
      const id = cur
      const t = tabsRef.current.find((x) => x.id === id)
      if (!t?.url) return
      try {
        const s = await invoke('browser_view_state', { tab: id })
        if (stop) return
        patch(id, { url: s.url === 'about:blank' ? t.url : s.url, title: s.title, back: s.canGoBack, fwd: s.canGoForward })
        if (!editing.current && id === cur && s.url !== 'about:blank') setAddress(s.url)
        const r = await invoke('browser_view_eval', { tab: id, script: `({ c: (${CHALLENGE})(), k: ${PAGE_KEY} })` }).catch(() => null)
        if (stop || !r) return
        const c = r.c
        // L'immagine si rifà solo se la pagina è cambiata e poi è rimasta ferma per un intervallo: nessun costo
        // su una pagina che si legge senza scorrere, e niente catture a metà di uno scroll o di un caricamento.
        const sh = shots.current[id] || (shots.current[id] = {})
        if (r.k !== sh.key && r.k === sh.seen && !frozenRef.current && !tabsRef.current.find((x) => x.id === id)?.loading) {
          const img = await invoke('browser_view_capture', { tab: id }).catch(() => null)
          if (img && !stop && !frozenRef.current) { sh.key = r.k; sh.img = img }
        }
        sh.seen = r.k
        // Un avviso parte solo se confermato da due letture consecutive; il ritorno alla calma è immediato.
        patch(id, (x) => {
          if (!ALARM.has(c.state)) return { challenge: null, next: null }
          if (x.challenge?.state === c.state) return { next: null }
          if (x.next === c.state) return { challenge: c, next: null }
          return { next: c.state }
        })
      } catch { /* scheda non ancora creata */ }
    }
    tick()
    const iv = setInterval(tick, POLL_MS)
    return () => { stop = true; clearInterval(iv) }
  }, [active, cur, patch])

  // Aperture chieste dall'agente: nella scheda attiva se è vuota, altrimenti in una nuova
  useEffect(() => {
    const drain = () => {
      while (agentQueue.length) {
        const { url, newTab: fresh } = agentQueue.shift()
        // Richiesta ripetuta dal motore mentre la scheda si stava già aprendo: niente doppioni
        if (!fresh && tabsRef.current.some((x) => x.url === url)) continue
        const empty = !tabsRef.current.find((x) => x.id === cur)?.url
        if (empty && !fresh) { patch(cur, { url, loading: true, challenge: null, next: null }); setAddress(url); show(cur, url) }
        else { const t = newTab(url); setTabs((l) => [...l, t]); setCur(t.id); setAddress(url); setTimeout(() => show(t.id, url), 0) }
      }
    }
    if (active) drain()
    agentSubs.add(drain)
    return () => { agentSubs.delete(drain) }
  }, [active, cur, patch, show])

  useEffect(() => { if (!note) return; const t = setTimeout(() => setNote(null), 6000); return () => clearTimeout(t) }, [note])

  const go = (value) => {
    const target = omniboxTarget(value)
    if (!target) return
    saved.touched = true
    editing.current = false
    holder.current?.focus()
    patch(cur, { url: target, loading: true, challenge: null, next: null })
    setAddress(target)
    show(cur, target)
  }
  const openTab = () => { const t = newTab(home.url); setTabs((l) => [...l, t]); setCur(t.id); setAddress(home.url) }
  const closeTab = (id) => {
    delete shots.current[id]
    started.delete(id)
    invoke('browser_view_close', { tab: id }).catch(() => {})
    setTabs((l) => {
      const rest = l.filter((t) => t.id !== id)
      if (!rest.length) { const t = newTab(home.url); setCur(t.id); setAddress(home.url); return [t] }
      if (id === cur) { setCur(rest[rest.length - 1].id); setAddress(rest[rest.length - 1].url) }
      return rest
    })
  }
  // Download: la shell li tiene in sospeso; qui si applica la politica di Lumen (browser.downloads)
  const decideDownload = (id, allow) => {
    setDownloads((l) => l.filter((d) => d.id !== id))
    invoke('browser_view_download', { id, allow }).catch((e) => setNote(String(e)))
  }
  onDownload.current = (p) => {
    if (p.state === 'pending') {
      api.get('/api/browser/settings').then((cfg) => {
        const rule = cfg.downloads || 'ask'
        if (rule === 'allow') decideDownload(p.id, true)
        else if (rule === 'block') { decideDownload(p.id, false); setNote(`Download bloccato dalle impostazioni: ${p.name}`) }
        else setDownloads((l) => [...l.filter((d) => d.id !== p.id), p])
      }).catch(() => setDownloads((l) => [...l, p]))
    } else {
      setDownloads((l) => l.filter((d) => d.id !== p.id))
      if (p.state === 'saved') setNote(`Download salvato: ${p.name}`)
      else if (p.state === 'error') setNote(`Download non riuscito: ${p.name}`)
      else if (p.state === 'denied' && p.reason === 'timeout') setNote(`Download annullato senza risposta: ${p.name}`)
    }
  }
  const act = (action) => invoke('browser_view_go', { tab: cur, action }).catch(() => {})

  // Richiedi modifiche: riquadro sulla cattura congelata, testo dalla pagina e ritaglio dell'immagine.
  const point = (e) => { const r = e.currentTarget.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top, w: r.width, h: r.height } }
  const finishSelection = async (img) => {
    const s = sel
    setSel(null)
    if (!s || Math.abs(s.x2 - s.x1) < 6 || Math.abs(s.y2 - s.y1) < 6) { setSelecting(false); return }
    const box = { x: Math.min(s.x1, s.x2), y: Math.min(s.y1, s.y2), w: Math.abs(s.x2 - s.x1), h: Math.abs(s.y2 - s.y1) }
    const info = await invoke('browser_view_eval', { tab: cur, script: `(${SELECTION})({x:0,y:0,w:0,h:0})` }).catch(() => null)
    const k = (info?.width || s.w) / s.w
    const page = await invoke('browser_view_eval', { tab: cur, script: `(${SELECTION})(${JSON.stringify({ x: box.x * k, y: box.y * k, w: box.w * k, h: box.h * k })})` }).catch(() => null)
    const canvas = document.createElement('canvas')
    const kx = img.naturalWidth / s.w, ky = img.naturalHeight / s.h
    canvas.width = Math.max(1, Math.round(box.w * kx)); canvas.height = Math.max(1, Math.round(box.h * ky))
    canvas.getContext('2d').drawImage(img, box.x * kx, box.y * ky, canvas.width, canvas.height, 0, 0, canvas.width, canvas.height)
    setSelecting(false)
    onAsk?.({ text: page?.text || '', image: canvas.toDataURL('image/jpeg', 0.85), title: page?.title || tab.title, url: page?.url || tab.url })
  }

  const alarm = tab.challenge
  return (
    <div className="browser-view native">
      <div className="native-tabs">
        {tabs.map((t) => (
          <div key={t.id} className={`native-tab ${t.id === cur ? 'on' : ''}`} title={t.url} onClick={() => { setCur(t.id); setAddress(t.url) }}>
            {t.loading ? <LoaderCircle size={12} className="spin" /> : null}
            <span className="ellipsis">{t.title || t.url || 'Nuova scheda'}</span>
            <button className="icon-btn xs" title="Chiudi scheda" onClick={(e) => { e.stopPropagation(); closeTab(t.id) }}><X size={11} /></button>
          </div>))}
        <button className="icon-btn sm" title="Nuova scheda" onClick={openTab}><Plus size={14} /></button>
      </div>
      <div className="browser-bar">
        <button className="icon-btn sm" title="Indietro" disabled={!tab.back} onClick={() => act('back')}><ArrowLeft size={14} /></button>
        <button className="icon-btn sm" title="Avanti" disabled={!tab.fwd} onClick={() => act('forward')}><ArrowRight size={14} /></button>
        <button className="icon-btn sm" title={tab.loading ? 'Ferma' : 'Ricarica'} disabled={!tab.url} onClick={() => act(tab.loading ? 'stop' : 'reload')}>
          {tab.loading ? <X size={14} /> : <RotateCw size={14} />}</button>
        <input className="input" value={address} placeholder="Cerca con DuckDuckGo o scrivi un indirizzo" onChange={(e) => setAddress(e.target.value)}
          onFocus={(e) => { editing.current = true; e.target.select() }} onBlur={() => { editing.current = false }}
          onKeyDown={(e) => { if (e.key === 'Enter') go(address); if (e.key === 'Escape') { setAddress(tab.url); e.target.blur() } }} />
        <button className={`icon-btn sm ${selecting ? 'on' : ''}`} disabled={!tab.url}
          title="Richiedi modifiche: trascina un riquadro sulla pagina e fai una domanda al modello"
          onClick={() => { setSelecting((v) => !v); setSel(null) }}><ScanText size={14} /></button>
        <button className="icon-btn sm" data-tip="Cronologia" aria-label="Cronologia" onClick={() => onOpenHistory?.()}><History size={14} /></button>
        <button className="icon-btn sm" data-tip="Impostazioni del browser" aria-label="Impostazioni del browser" onClick={() => onOpenSettings?.()}><Settings size={14} /></button>
      </div>
      {selecting && <div className="browser-note tiny"><ScanText size={13} /> Trascina un riquadro sulla parte della pagina da citare.</div>}
      {alarm && <div className="browser-note warn tiny"><ShieldAlert size={13} /> {alarm.state === 'interstitial'
        ? 'Il sito chiede una verifica prima di mostrare la pagina: completala tu qui sotto.'
        : 'Una verifica in questa pagina aspetta che tu la completi qui sotto.'}</div>}
      {note && <div className="browser-note warn tiny"><ShieldAlert size={13} /> {note}</div>}
      {downloads.map((d) => (
        <div key={d.id} className="browser-approval">
          <div className="row small" style={{ fontWeight: 600 }}><Download size={15} /> Scaricare «{d.name}»?</div>
          <div className="tiny faint ellipsis">{d.url}</div>
          <div className="row">
            <button className="btn primary sm" onClick={() => decideDownload(d.id, true)}><Check size={14} /> Consenti</button>
            <button className="btn sm danger" onClick={() => decideDownload(d.id, false)}><X size={14} /> Nega</button>
          </div>
        </div>))}
      <div className={`native-holder ${frozen && !shot ? 'waiting' : ''}`} ref={holder} tabIndex={-1}>
        {frozen && shot && <div className={`native-shot ${selecting ? 'selecting' : ''}`}
          onMouseDown={(e) => { if (selecting) { const p = point(e); setSel({ x1: p.x, y1: p.y, x2: p.x, y2: p.y, w: p.w, h: p.h }) } }}
          onMouseMove={(e) => { if (selecting && sel) { const p = point(e); setSel((s) => s && { ...s, x2: p.x, y2: p.y }) } }}
          onMouseUp={(e) => { if (selecting) finishSelection(e.currentTarget.querySelector('img')) }}>
          <img src={shot} alt="" draggable={false} />
          {sel && <div className="browser-select-rect" style={{ left: Math.min(sel.x1, sel.x2), top: Math.min(sel.y1, sel.y2), width: Math.abs(sel.x2 - sel.x1), height: Math.abs(sel.y2 - sel.y1) }} />}
        </div>}
        {!tab.url && !frozen && <div className="empty native-empty">Cerca con DuckDuckGo o scrivi un indirizzo nella barra qui sopra.</div>}
      </div>
    </div>
  )
}
