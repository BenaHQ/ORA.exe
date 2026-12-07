import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Eraser, Square, SquareTerminal, X } from 'lucide-react'
import { api, streamGet } from './api'
import { useApp } from './store'

const MAX_SHOWN = 2000
const histories = new Map()

/** Terminale PowerShell nella cartella di lavoro della chat (comandi dell’utente, non del modello). */
export default function TerminalPanel({ chatId, onClose }) {
  const { toast } = useApp()
  const [lines, setLines] = useState([])
  const [state, setState] = useState(null)
  const [input, setInput] = useState('')
  const [connected, setConnected] = useState(false)
  const historyIndex = useRef(-1)
  const body = useRef(null)
  const field = useRef(null)
  const stick = useRef(true)

  useEffect(() => {
    const abort = new AbortController()
    let after = 0
    const connect = async () => {
      while (!abort.signal.aborted) {
        try {
          setConnected(true)
          await streamGet(`/api/chats/${chatId}/terminal/events?after=${after}`, (ev) => {
            if (ev.type === 'state') { setState(ev); return }
            after = ev.seq
            if (ev.kind === 'clear') { setLines([]); return }
            setLines((prev) => {
              const next = [...prev, ev]
              return next.length > MAX_SHOWN ? next.slice(-MAX_SHOWN) : next
            })
          }, abort.signal)
        } catch {
          if (abort.signal.aborted) return
          setConnected(false)
        }
        await new Promise((r) => setTimeout(r, 1500))
      }
    }
    setLines([])
    connect()
    return () => abort.abort()
  }, [chatId])

  useLayoutEffect(() => {
    const el = body.current
    if (el && stick.current) el.scrollTop = el.scrollHeight
  }, [lines])
  useEffect(() => { field.current?.focus() }, [chatId])

  const run = async () => {
    const command = input.trim()
    if (!command) return
    const history = histories.get(chatId) || []
    if (history.at(-1) !== command) history.push(command)
    histories.set(chatId, history.slice(-100))
    historyIndex.current = -1
    setInput('')
    stick.current = true
    try { setState(await api.post(`/api/chats/${chatId}/terminal/run`, { command })) } catch (e) { toast(e.message, 'error'); setInput(command) }
  }
  const stop = () => api.post(`/api/chats/${chatId}/terminal/stop`).catch((e) => toast(e.message, 'error'))
  const clear = () => api.post(`/api/chats/${chatId}/terminal/clear`).catch(() => {})

  const onKey = (e) => {
    const history = histories.get(chatId) || []
    if (e.key === 'Enter') { e.preventDefault(); if (!state?.running) run() }
    else if (e.key === 'c' && e.ctrlKey && state?.running && !window.getSelection()?.toString()) { e.preventDefault(); stop() }
    else if (e.key === 'l' && e.ctrlKey) { e.preventDefault(); clear() }
    else if (e.key === 'ArrowUp' && history.length) {
      e.preventDefault()
      historyIndex.current = historyIndex.current < 0 ? history.length - 1 : Math.max(0, historyIndex.current - 1)
      setInput(history[historyIndex.current])
    } else if (e.key === 'ArrowDown' && historyIndex.current >= 0) {
      e.preventDefault()
      historyIndex.current += 1
      if (historyIndex.current >= history.length) { historyIndex.current = -1; setInput('') } else setInput(history[historyIndex.current])
    }
  }

  const cwd = state?.cwd || ''
  const short = cwd && state?.root && cwd.toLowerCase().startsWith(state.root.toLowerCase())
    ? `~${cwd.slice(state.root.length).replace(/\\/g, '/') || ''}` : cwd
  return (
    <section className="terminal-panel" aria-label="Terminale">
      <div className="terminal-head">
        <SquareTerminal size={14} className="muted" />
        <span className="small" style={{ fontWeight: 600 }}>Terminale</span>
        <span className="tiny muted mono ellipsis grow" title={cwd}>{cwd}</span>
        {!connected && <span className="tiny" style={{ color: 'var(--warning)' }}>Riconnessione…</span>}
        {state?.running && <button className="btn sm ghost" onClick={stop} title="Interrompi (Ctrl+C)"><Square size={12} /> Interrompi</button>}
        <button className="icon-btn sm" title="Pulisci (Ctrl+L)" aria-label="Pulisci il terminale" onClick={clear}><Eraser size={14} /></button>
        <button className="icon-btn sm" title="Chiudi (Ctrl+J)" aria-label="Chiudi il terminale" onClick={onClose}><X size={14} /></button>
      </div>
      <div className="terminal-body mono" ref={body} onClick={() => { if (!window.getSelection()?.toString()) field.current?.focus() }}
        onScroll={() => { const el = body.current; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40 }}>
        {lines.length === 0 && <div className="faint">PowerShell nella cartella di lavoro della chat. I comandi li esegui tu: il modello non li vede.</div>}
        {lines.map((l) => l.kind === 'command'
          ? <div key={l.seq} className="t-cmd"><span className="t-prompt">❯</span> {l.text}</div>
          : l.kind === 'exit' ? (l.text !== '0' ? <div key={l.seq} className="t-exit">Uscita con codice {l.text}</div> : null)
            : <div key={l.seq} className={l.kind === 'info' ? 't-info' : undefined}>{l.text || ' '}</div>)}
      </div>
      <div className="terminal-input mono">
        <span className="t-prompt" title={cwd}>{short || '~'} ❯</span>
        <input ref={field} value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={onKey} spellCheck={false}
          aria-label="Comando PowerShell" placeholder={state?.running ? `In esecuzione: ${state.command}` : 'Scrivi un comando e premi Invio'} />
      </div>
    </section>
  )
}
