import { useCallback, useEffect, useRef, useState } from 'react'
import { api, fmtBytes } from './api'
import { useApp } from './store'
import { ChevronDown, Download, X } from 'lucide-react'
import Markdown from './Markdown'

const preferenceKey = 'lumen.engine-update-decisions'
const fiveMinutes = 5 * 60 * 1000
const phases = {
  prepare: 'Preparazione', download: 'Download', verify: 'Verifica del pacchetto',
  test: 'Verifica di avvio', stage: 'Preparazione dei file', install: 'Installazione', switch: 'Attivazione',
}

function UpdateProgress({ job }) {
  if (job.status === 'error') return <div className="small" role="alert">{job.error}</div>
  if (job.status === 'done') return <div className="small">Installato · {job.version}</div>
  if (job.status === 'queued') return <div className="small muted">In coda</div>
  const transferring = job.phase === 'download' && job.total > 0
  const percent = transferring ? Math.min(100, Math.floor(100 * job.done / job.total)) : null
  return <div className="col" style={{ gap: 5 }}>
    <div className="row small muted">
      <span className="grow">{phases[job.phase] || 'Installazione'}</span>
      {transferring && <span>{percent}% · {fmtBytes(job.done)} / {fmtBytes(job.total)}</span>}
    </div>
    <progress aria-label={`Avanzamento ${job.title}`} max={100} value={percent ?? undefined} />
    {transferring && job.speed > 0 && <span className="tiny muted">{fmtBytes(job.speed)}/s</span>}
  </div>
}

function readDecisions() {
  try { return JSON.parse(localStorage.getItem(preferenceKey)) || {} } catch { return {} }
}

function saveDecisions(offers, skip) {
  const now = Date.now()
  const next = { ...readDecisions() }
  for (const offer of offers) {
    next[offer.component] = { version: offer.version, skip, until: skip ? null : now + fiveMinutes }
  }
  try { localStorage.setItem(preferenceKey, JSON.stringify(next)) } catch { /* session only */ }
  return { next, now }
}

export default function EngineUpdates() {
  const { toast } = useApp()
  const [updates, setUpdates] = useState({ offers: [], jobs: {} })
  const [decisions, setDecisions] = useState(readDecisions)
  const [now, setNow] = useState(Date.now)
  const [submitting, setSubmitting] = useState(false)
  const [selection, setSelection] = useState({})
  const [collapsed, setCollapsed] = useState(false)
  const [dismissed, setDismissed] = useState({})
  const seenJobs = useRef({})
  const inFlight = useRef(false)

  const check = useCallback(async (manual = false) => {
    if (inFlight.current) return
    inFlight.current = true
    try {
      const state = await api.get(`/api/engines/updates${manual ? '?refresh=true' : ''}`)
      setUpdates(state)
      setNow(Date.now())
      for (const [component, job] of Object.entries(state.jobs)) {
        const key = `${job.id}:${job.status}`
        if (seenJobs.current[component] === key) continue
        seenJobs.current[component] = key
        if (job.status === 'done') {
          toast(`${job.title} aggiornato a ${job.version}`)
          window.dispatchEvent(new Event('lumen:engine-updated'))
        }
        if (job.status === 'error') toast(job.error, 'error')
      }
      if (manual) {
        const errors = Object.values(state.errors)
        if (errors.length) toast(errors.join(' · '), 'error')
        else if (!state.offers.length) toast('Nessun aggiornamento disponibile.')
        else toast(`${state.offers.length} aggiornamenti rilevati.`)
      }
    } catch (e) {
      if (manual) toast(e.message, 'error')
    } finally { inFlight.current = false }
  }, [toast])

  const running = Object.values(updates.jobs).some((job) => ['queued', 'running'].includes(job.status))
  useEffect(() => {
    const initial = setTimeout(check, 0)
    const timer = setInterval(check, running ? 2000 : 30000)
    const manual = () => { setCollapsed(false); check(true) }
    const started = () => { setCollapsed(false); check() }
    const sync = (e) => { if (e.key === preferenceKey) setDecisions(readDecisions()) }
    window.addEventListener('lumen:check-engine-updates', manual)
    window.addEventListener('lumen:engine-update-started', started)
    window.addEventListener('storage', sync)
    return () => {
      clearTimeout(initial)
      clearInterval(timer)
      window.removeEventListener('lumen:check-engine-updates', manual)
      window.removeEventListener('lumen:engine-update-started', started)
      window.removeEventListener('storage', sync)
    }
  }, [check, running])

  const pending = updates.offers.filter((offer) => {
    const decision = decisions[offer.component]
    return decision?.version !== offer.version || !decision.skip
  })
  const expiry = Math.min(...pending.flatMap((offer) => {
    const decision = decisions[offer.component]
    return decision?.version === offer.version && decision.until > now ? [decision.until] : []
  }))
  useEffect(() => {
    if (!Number.isFinite(expiry)) return
    const timer = setTimeout(() => setNow(Date.now()), Math.max(0, expiry - Date.now()))
    return () => clearTimeout(timer)
  }, [expiry])

  const available = pending.filter((row) => {
    const decision = decisions[row.component]
    const job = updates.jobs[row.component]
    return (job?.version !== row.version || job.status === 'error') &&
      (decision?.version !== row.version || !(decision.until > now))
  })
  const visibleJobs = Object.entries(updates.jobs).filter(([component, job]) => dismissed[component] !== job.id)
  const picked = available.filter((offer) => selection[`${offer.component}:${offer.version}`] ?? Boolean(offer.current))
  const decide = (offers, skip) => {
    const { next, now } = saveDecisions(offers, skip)
    setNow(now)
    setDecisions(next)
  }
  const close = () => {
    if (running) { setCollapsed(true); return }
    decide(available, false)
    setDismissed((old) => ({ ...old, ...Object.fromEntries(visibleJobs.map(([key, job]) => [key, job.id])) }))
  }
  const download = async (offers) => {
    setSubmitting(true)
    try {
      const { jobs } = await api.post('/api/engines/updates/batch', offers.map(({ component, version }) => ({ component, version })))
      setUpdates((state) => ({ ...state, jobs }))
    } catch (e) {
      toast(e.message, 'error')
      check()
    } finally { setSubmitting(false) }
  }

  if (!available.length && !visibleJobs.length) return null
  if (collapsed) return <button className="btn update-collapsed" onClick={() => setCollapsed(false)}>
    <Download size={15} /> {running ? 'Aggiornamenti in corso' : 'Aggiornamenti engine'}
  </button>
  return <aside className="engine-updates" aria-label="Aggiornamenti engine">
    <header className="row">
      <strong className="grow">Aggiornamenti engine</strong>
      <button className="icon-btn sm" onClick={() => setCollapsed(true)} aria-label="Riduci aggiornamenti">
        <ChevronDown size={16} />
      </button>
      <button className="icon-btn sm" onClick={close} disabled={submitting} aria-label="Chiudi aggiornamenti">
        <X size={16} />
      </button>
    </header>
    <div className="engine-updates-body">
      {available.map((offer) => {
        const key = `${offer.component}:${offer.version}`
        return <div className="engine-update-item" key={key}>
          <label className="row">
            <input type="checkbox" checked={picked.includes(offer)} disabled={running || submitting}
              onChange={(e) => setSelection((old) => ({ ...old, [key]: e.target.checked }))} />
            <strong className="small">{offer.title}</strong>
          </label>
          <div className="small muted">
            {offer.current ? `${offer.current} → ${offer.version}` : `Prima installazione · ${offer.version}`}
            {offer.bytes > 0 && ` · ${fmtBytes(offer.bytes)}`}
          </div>
          {offer.description && <div className="tiny muted">{offer.description}</div>}
          {(offer.notes || offer.release_url) && <details>
            <summary className="small">Dettagli</summary>
            {offer.notes && <div className="update-changelog small"><Markdown text={offer.notes} /></div>}
            {offer.release_url && <a className="small" href={offer.release_url} target="_blank" rel="noreferrer">Note ufficiali della release</a>}
          </details>}
        </div>
      })}
      {visibleJobs.map(([key, job]) => <div key={key} className="engine-update-item">
        <strong className="small">{job.title}</strong>
        <UpdateProgress job={job} />
      </div>)}
    </div>
    {available.length > 0 && <footer className="col" style={{ gap: 7 }}>
      <div className="row">
        <button className="btn sm" title="Ricorda tra 5 minuti" disabled={submitting} onClick={() => decide(available, false)}>Più tardi</button>
        <button className="btn sm ghost" disabled={running || submitting || !picked.length} onClick={() => decide(picked, true)}>
          {picked.length > 1 ? 'Salta versioni selezionate' : 'Salta questa versione'}
        </button>
      </div>
      <div className="row">
        {available.length > 1 && <button className="btn sm" disabled={running || submitting || !picked.length}
          onClick={() => download(picked)}>Scarica selezionati</button>}
        <button className="btn sm primary" disabled={running || submitting} onClick={() => download(available)}>
          {available.length > 1 ? 'Scarica tutti' : 'Scarica'}
        </button>
      </div>
    </footer>}
  </aside>
}
