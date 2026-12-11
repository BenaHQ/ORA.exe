import { useEffect, useMemo, useRef, useState } from 'react'
import { Boxes, Cloud, CornerDownLeft, FolderOpen, MessageSquare, Plus, Search, Settings, SquarePen } from 'lucide-react'
import { useApp } from './store'
import { api, timeAgo } from './api'
import { NAV } from './Sidebar'
import { chooseLocalModel, isChatModel } from './localModels'

const norm = (s) => (s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '')
const match = (q, ...fields) => !q || fields.some((f) => norm(f).includes(q))

/** Ricerca rapida (Ctrl+K): chat (anche nel testo dei messaggi), progetti, modelli e pagine. */
export default function Palette() {
  const app = useApp()
  const { palette, setPalette, route, chats, projects, models, providers, nav, engine, setOptions } = app
  const [q, setQ] = useState('')
  const [selected, setSelected] = useState(null)
  const [scoped, setScoped] = useState(false)
  const [deep, setDeep] = useState(null)
  const listRef = useRef(null)
  const inputRef = useRef(null)
  const close = () => { setPalette(false); setQ(''); setSelected(null); setScoped(false); setDeep(null) }
  const term = q.trim()
  const nq = norm(term)
  const inChat = route.page === 'c' && Boolean(route.id)
  const chatScope = inChat && scoped ? route.id : null
  const key = `${chatScope || ''}\0${term}`
  const search = deep?.key === key ? deep : null
  const canSearch = [...term].length >= 3
  const pending = canSearch && !search
  const selectScope = (value) => {
    setScoped(value)
    setSelected(null)
    inputRef.current?.focus()
  }

  useEffect(() => {
    if (!palette || !canSearch) return
    const ctl = new AbortController()
    const params = new URLSearchParams({ q: term })
    if (chatScope) params.set('chat_id', chatScope)
    const t = setTimeout(async () => {
      try {
        const result = await api.get(`/api/chats/search?${params}`, { signal: ctl.signal })
        if (!ctl.signal.aborted) setDeep({ key, ...result })
      } catch {
        if (!ctl.signal.aborted) setDeep({ key, error: true })
      }
    }, 220)
    return () => { clearTimeout(t); ctl.abort() }
  }, [palette, canSearch, term, chatScope, key])

  const sections = useMemo(() => {
    const out = []
    const messageItems = (search?.messages || []).map((m) => ({
      key: `msg-${m.message_id}`, icon: MessageSquare, label: m.title || 'Nuova chat', excerpt: m.excerpt,
      hint: [m.project, m.role === 'assistant' ? 'Risposta' : m.role === 'user' ? 'Utente'
        : m.name === 'ask_user' ? 'Chiarimento' : 'Strumento'].filter(Boolean).join(' · '),
      run: () => nav(`/c/${m.chat_id}?message=${encodeURIComponent(m.message_id)}`),
    }))
    if (chatScope) return messageItems.length ? [{ title: 'Messaggi in questa chat', items: messageItems }] : out
    const actions = [
      { key: 'new', icon: SquarePen, label: 'Nuova chat', run: () => nav('/') },
      { key: 'settings', icon: Settings, label: 'Impostazioni', run: () => nav('/settings') },
      { key: 'appearance', icon: Settings, label: 'Aspetto: testo, scala e contrasto', run: () => nav('/appearance') },
      ...NAV.map((n) => ({ key: `nav-${n.page}`, icon: n.icon, label: n.label, run: () => nav(`/${n.page}`) })),
    ].filter((a) => match(nq, a.label))
    const titleHits = chats.filter((c) => match(nq, c.title))
    const seen = new Set(titleHits.map((c) => c.id))
    const olderTitles = (search?.chats || []).filter((c) => !seen.has(c.id))
    const chatItems = [...titleHits, ...olderTitles].slice(0, nq ? 12 : 6).map((c) => ({
      key: `c-${c.id}`, icon: MessageSquare, label: c.title || 'Nuova chat',
      hint: timeAgo(c.updated),
      run: () => nav(`/c/${c.id}`),
    }))
    const projItems = projects.filter((p) => match(nq, p.name)).slice(0, 5).map((p) => ({
      key: `p-${p.id}`, icon: FolderOpen, color: p.color, label: p.name, hint: `${p.chats || 0} chat`, run: () => nav(`/p/${p.id}`),
    }))
    const local = models.filter((m) => isChatModel(m) && match(nq, m.name, m.repo)).slice(0, nq ? 8 : 4).map((m) => {
      const isLoaded = engine.model_id === m.id && ['ready', 'starting'].includes(engine.status)
      return {
        key: `m-${m.id}`, icon: Boxes, label: `Usa ${m.name}`, hint: isLoaded ? 'già caricato' : 'caricamento all’invio',
        run: () => chooseLocalModel(app, m, isLoaded ? engine.engine : undefined),
      }
    })
    const cloud = providers.filter((p) => p.installed).flatMap((p) => (p.models || []).map((m) => ({ p, m })))
      .filter(({ p, m }) => nq && match(nq, p.name, m.label, m.id)).slice(0, 8).map(({ p, m }) => ({
        key: `cl-${p.id}-${m.id}`, icon: Cloud, label: `${p.name} · ${m.label}`, hint: 'abbonamento cloud',
        run: () => setOptions((o) => ({ ...o, model: `cli:${p.id}`, cli: { ...(o.cli || {}), [p.id]: { model: m.id, effort: '' } } })),
      }))
    if (chatItems.length) out.push({ title: nq ? 'Chat' : 'Chat recenti', items: chatItems })
    if (messageItems.length) out.push({ title: 'Messaggi', items: messageItems })
    if (projItems.length) out.push({ title: 'Progetti', items: projItems })
    if (local.length || cloud.length) out.push({ title: 'Modelli', items: [...local, ...cloud] })
    if (actions.length) out.push({ title: 'Vai a', items: actions })
    if (nq && !pending && !chatItems.length && !messageItems.length && !projItems.length) {
      out.push({ title: 'Azioni', items: [{ key: 'ask', icon: Plus, label: `Nuova chat: "${term}"`, run: () => { sessionStorage.setItem('lumen-draft', term); nav('/'); setTimeout(() => window.dispatchEvent(new Event('lumen-draft')), 50) } }] })
    }
    return out
  }, [nq, term, chats, search, pending, projects, models, providers, engine, nav, setOptions, app, chatScope])

  const flat = sections.flatMap((s) => s.items)
  const cur = Math.max(0, flat.findIndex((item) => item.key === selected))

  useEffect(() => {
    listRef.current?.querySelector('.palette-item.sel')?.scrollIntoView({ block: 'nearest' })
  }, [cur])

  if (!palette) return null
  const go = (it) => { close(); it.run() }
  const onKey = (e) => {
    if (e.key === 'Escape') { close(); return }
    if (e.target.tagName !== 'INPUT') return
    if (e.key === 'ArrowDown' && flat.length) { e.preventDefault(); setSelected(flat[(cur + 1) % flat.length].key) }
    else if (e.key === 'ArrowUp' && flat.length) { e.preventDefault(); setSelected(flat[(cur - 1 + flat.length) % flat.length].key) }
    else if (e.key === 'Enter' && flat[cur]) { e.preventDefault(); go(flat[cur]) }
  }
  let i = -1
  return (
    <div className="palette-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) close() }}>
      <div className="palette" role="dialog" aria-modal="true" aria-label="Ricerca rapida" onKeyDown={onKey}>
        <div className="palette-input">
          <Search size={17} className="muted" />
          <input ref={inputRef} autoFocus value={q} maxLength={160} role="combobox" aria-expanded="true" aria-controls="palette-results"
            aria-activedescendant={flat[cur] ? `palette-option-${cur}` : undefined} aria-autocomplete="list" aria-label="Cerca in Lumen"
            placeholder={chatScope ? 'Cerca nei messaggi di questa chat…' : 'Cerca chat, messaggi, progetti o modelli…'}
            onChange={(e) => { setQ(e.target.value); setSelected(null) }} />
          <kbd>Esc</kbd>
        </div>
        {inChat && <div className="palette-scope row">
          <button className={`btn sm ${chatScope ? 'ghost' : ''}`} aria-pressed={!chatScope}
            onClick={() => selectScope(false)}>Tutte le chat</button>
          <button className={`btn sm ${chatScope ? '' : 'ghost'}`} aria-pressed={Boolean(chatScope)}
            onClick={() => selectScope(true)}>Questa chat</button>
        </div>}
        {pending && <div className="palette-status" role="status">Ricerca nei messaggi…</div>}
        {search?.error && <div className="palette-status" role="status">Ricerca nei messaggi non disponibile.</div>}
        {flat.length === 0 && !pending && !search?.error && <div className="palette-status">
          {chatScope && !canSearch ? 'Scrivi almeno 3 caratteri per cercare in questa chat.' : 'Nessun risultato'}
        </div>}
        <div className="palette-list" id="palette-results" role="listbox" aria-label="Risultati" ref={listRef}>
          {sections.map((s) => (
            <div key={s.title} role="group" aria-label={s.title}>
              <div className="palette-sec">{s.title}</div>
              {s.items.map((it) => {
                i += 1
                const idx = i
                return (
                  <div key={it.key} id={`palette-option-${idx}`} role="option" aria-selected={idx === cur}
                    className={`palette-item ${idx === cur ? 'sel' : ''}`}
                    onMouseMove={() => idx !== cur && setSelected(it.key)} onClick={() => go(it)}>
                    <it.icon size={16} style={it.color ? { color: it.color } : undefined} />
                    <div className="palette-label grow">
                      <div className="ellipsis">{it.label}</div>
                      {it.excerpt && <div className="palette-excerpt">
                        {it.excerpt.before}{it.excerpt.match && <mark>{it.excerpt.match}</mark>}{it.excerpt.after}
                      </div>}
                    </div>
                    {it.hint && <span className="snip">{it.hint}</span>}
                    {idx === cur && <CornerDownLeft size={13} />}
                  </div>
                )
              })}
            </div>
          ))}
        </div>
        <div className="palette-foot"><span>↑↓ per scegliere</span><span>Invio per aprire</span><span>Esc per chiudere</span></div>
      </div>
    </div>
  )
}
