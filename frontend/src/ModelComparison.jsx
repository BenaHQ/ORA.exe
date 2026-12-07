import { useCallback, useEffect, useMemo, useState } from 'react'
import { LoaderCircle, Play, Square } from 'lucide-react'
import { api, timeAgo } from './api'
import { engineLabel, isChatModel, localValue } from './localModels'
import { useApp } from './store'

const DEFAULT_PROMPT = 'Spiega in italiano, in quattro punti e con un esempio concreto, come organizzare il confronto tra due preventivi per lo stesso servizio.'
const PATH = '/api/model-comparisons'
const STATUS = { running: 'In corso', done: 'Terminato', cancelled: 'Interrotto', interrupted: 'Interrotto dal riavvio', error: 'Errore' }
const number = new Intl.NumberFormat('it-IT', { maximumFractionDigits: 2 })
const duration = (ms) => ms == null ? '—' : `${number.format(ms / 1000)} s`
const rate = (value) => value == null ? '—' : `${number.format(value)} tok/s`

function median(values) {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  if (!sorted.length) return null
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
}

function Results({ report, names }) {
  return <section className="col" aria-label="Risultati del confronto">
    <div className="row comparison-heading"><strong className="grow">Risultati</strong><span className="small muted">{STATUS[report.status]}</span></div>
    <p className="small muted comparison-prompt">{report.prompt}</p>
    {report.current && <div className="row small muted" role="status"><LoaderCircle size={14} className="spin" />
      {report.current.phase === 'preparing' ? 'Preparazione' : 'Risposta'} · {names.get(report.current.selection) || report.current.name} · prova {report.current.trial}
    </div>}
    {report.models.map((target) => {
      const attempts = report.results.filter((item) => item.selection === target.selection)
      const successes = attempts.filter((item) => item.status === 'done')
      const observedName = attempts.find((sample) => sample.name !== target.name)?.name
      const name = target.kind === 'api' ? target.name : observedName || names.get(target.selection) || target.name
      return <article className="card pad col" key={target.selection}>
        <div className="row comparison-heading"><strong className="grow">{name}</strong>
          <span className="tiny muted">{successes.length}/{report.repetitions} riuscite</span></div>
        {!!successes.length && <dl className="comparison-metrics small">
          <div><dt>Primo testo</dt><dd>{duration(median(successes.map((item) => item.first_text_ms)))}</dd></div>
          <div><dt>Durata</dt><dd>{duration(median(successes.map((item) => item.total_ms)))}</dd></div>
          <div><dt>Velocità complessiva</dt><dd>{rate(median(successes.map((item) => item.tokens_per_sec)))}</dd></div>
        </dl>}
        {attempts.map((sample) => <details className="comparison-sample" key={sample.trial}>
          <summary>Prova {sample.trial} · {sample.status === 'done' ? duration(sample.total_ms) : 'Errore'}</summary>
          {sample.error ? <p className="small comparison-detail">{sample.error}</p> : <>
            <p className="tiny muted comparison-detail">{[
              `Primo testo ${duration(sample.first_text_ms)}`,
              sample.input_tokens != null && `${number.format(sample.input_tokens)} token in ingresso`,
              sample.output_tokens != null && `${number.format(sample.output_tokens)} token in uscita`,
              sample.output_limit && `Budget ${sample.output_limit} token`,
              sample.preparation_ms != null && `Preparazione ${duration(sample.preparation_ms)}`,
            ].filter(Boolean).join(' · ')}</p>
            <div className="comparison-answer small">{sample.text}</div>
          </>}
        </details>)}
      </article>
    })}
    <p className="tiny muted">Le mediane usano le prove riuscite. La durata parte dopo la preparazione del modello. La velocità complessiva è il rapporto tra token in uscita e durata della richiesta.</p>
  </section>
}

export default function ModelComparison() {
  const { engine, endpoints, models, strataModels, refreshStrataModels } = useApp()
  const [prompt, setPrompt] = useState(DEFAULT_PROMPT)
  const [picked, setPicked] = useState([])
  const [repetitions, setRepetitions] = useState(1)
  const [recent, setRecent] = useState([])
  const [id, setId] = useState(null)
  const [report, setReport] = useState(null)
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [stopping, setStopping] = useState(false)

  useEffect(() => { refreshStrataModels() }, [refreshStrataModels])
  const refresh = useCallback(async () => {
    const list = await api.get(PATH)
    setRecent(list)
    return list.find((item) => item.status === 'running')?.id || list[0]?.id || null
  }, [])
  useEffect(() => {
    let active = true
    refresh().then((latest) => { if (active) setId((current) => current || latest) }).catch((e) => { if (active) setError(e.message) })
    return () => { active = false }
  }, [refresh])
  useEffect(() => {
    if (!id) return
    const request = new AbortController()
    let timer
    const check = async () => {
      try {
        const next = await api.get(`${PATH}/${id}`, { signal: request.signal })
        if (request.signal.aborted) return
        setReport(next)
        if (next.status === 'running') timer = setTimeout(check, 850)
        else { setStopping(false); refresh().catch(() => {}) }
      } catch (e) {
        if (!request.signal.aborted) { setError(e.message); if (e.status !== 404) timer = setTimeout(check, 1500) }
      }
    }
    check()
    return () => { request.abort(); clearTimeout(timer) }
  }, [id, refresh])
  const backgroundId = recent.find((item) => item.status === 'running' && item.id !== id)?.id
  useEffect(() => {
    if (!backgroundId) return
    const timer = setInterval(() => refresh().catch(() => {}), 2500)
    return () => clearInterval(timer)
  }, [backgroundId, refresh])

  const groups = useMemo(() => {
    const local = new Map()
    if (engine.status === 'ready') local.set(localValue(engine.engine, engine.model_id), `${engine.model_name || 'Motore attivo'} · ${engineLabel(engine.engine)}`)
    for (const model of models.filter(isChatModel)) local.set(localValue('llamacpp', model.id), `${model.name} · llama.cpp`)
    for (const model of strataModels.filter((item) => item.strata_catalog && !item.load_error)) {
      local.set(localValue('strata', model.id), `${model.name} · Strata`)
    }
    const remote = endpoints.flatMap((endpoint) => endpoint.models.map((model) =>
      [`api:${endpoint.id}:${model}`, `${endpoint.name} · ${model}`]))
    return [['Modelli locali', [...local]], ['Connessioni API', remote]]
  }, [engine, endpoints, models, strataModels])
  const names = new Map(groups.flatMap(([, items]) => items))
  const modelsSelected = picked.filter((selection) => names.has(selection))
  const current = report?.id === id ? report : null
  const running = current?.status === 'running' || recent.some((item) => item.status === 'running' && (item.id !== id || !current))
  const toggle = (selection) => setPicked((previous) => previous.includes(selection)
    ? previous.filter((item) => item !== selection) : [...previous.filter((item) => names.has(item)), selection])

  const submit = async (e) => {
    e.preventDefault()
    setSubmitting(true)
    setError('')
    try {
      const result = await api.post(PATH, { prompt, models: modelsSelected, repetitions })
      setId(result.id)
      await refresh()
    } catch (e) { setError(e.message); if (e.status === 409) refresh().catch(() => {}) }
    finally { setSubmitting(false) }
  }
  const stop = async () => {
    setStopping(true)
    setError('')
    try { await api.post(`${PATH}/${id}/stop`) }
    catch (e) { setError(e.message); setStopping(false) }
  }

  return <div className="comparison-workspace">
    <form className="card pad col" onSubmit={submit}>
      <label className="col">Prompt del confronto
        <textarea className="textarea" rows={5} maxLength={8000} value={prompt} onChange={(e) => setPrompt(e.target.value)} />
      </label>
      <fieldset className="comparison-targets"><legend>Modelli da provare (da 2 a 4)</legend>
        {groups.filter(([, items]) => items.length).map(([label, items]) => <div className="col" key={label}>
          <strong className="tiny muted">{label}</strong>
          {items.map(([selection, name]) => <label className="row small" key={selection}>
            <input type="checkbox" checked={modelsSelected.includes(selection)} disabled={modelsSelected.length === 4 && !modelsSelected.includes(selection)}
              onChange={() => toggle(selection)} />{name}
          </label>)}
        </div>)}
        {names.size === 0 && <p className="small muted">Aggiungi un modello locale o una connessione API.</p>}
      </fieldset>
      <div className="row comparison-heading">
        <label className="row small grow">Prove per modello
          <select className="select" value={repetitions} onChange={(e) => setRepetitions(Number(e.target.value))}><option value="1">1</option><option value="3">3</option></select>
        </label>
        <button className="btn primary sm" disabled={running || submitting || modelsSelected.length < 2 || !prompt.trim()}><Play size={14} /> Avvia confronto</button>
      </div>
      <p className="tiny muted">Stesso prompt, strumenti disattivati e fino a 256 token per prova. I modelli locali vengono caricati in sequenza.</p>
      {modelsSelected.some((selection) => selection.startsWith('api:')) && <p className="tiny muted">Le API ricevono il prompt e usano il ragionamento previsto dal provider. Per la prova locale Lumen chiede di disattivarlo.</p>}
    </form>
    <div className="col comparison-results">
      {recent.length > 0 && <label className="col small">Confronti recenti
        <select className="select" value={recent.some((item) => item.id === id) ? id : ''} onChange={(e) => { setError(''); setStopping(false); setId(e.target.value) }}>
          <option value="" disabled>Scegli un confronto</option>
          {recent.map((item) => <option value={item.id} key={item.id}>{timeAgo(item.created)} · {STATUS[item.status]} · {item.prompt}</option>)}
        </select>
      </label>}
      {current?.status === 'running' && <button className="btn sm" disabled={stopping} onClick={stop}>
        <Square size={13} /> {stopping ? 'Interruzione…' : 'Interrompi confronto'}</button>}
      {error && <p className="small" role="alert">{error}</p>}
      {current ? <Results report={current} names={names} /> : <p className="small muted">{id ? 'Apro i risultati…' : 'I risultati appariranno qui.'}</p>}
    </div>
  </div>
}
