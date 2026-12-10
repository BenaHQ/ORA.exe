import { useEffect, useState } from 'react'
import { Check, ChevronDown, LoaderCircle, Plug, Power, Search, SlidersHorizontal, X } from 'lucide-react'
import { AUTO_LOAD_MS, useApp } from './store'
import { api, fmtBytes, fmtDiskGb } from './api'
import { Popover, ProviderIcon, Seg } from './ui'
import { LoadProgress, MemoryEstimate } from './ModelInfo'
import { cliChoice, cliProvider } from './effort'
import { apiCapabilities, apiSelection } from './endpoints'
import { chooseLocalModel, engineLabel, engineListLoaded, engineModels, findLocalModel, localSelection, localValue, LOCAL_ENGINES } from './localModels'

export async function loadModel(app, model, engine = 'llamacpp') {
  const { setEngine, toast, refreshEngine } = app
  try {
    const s = await api.post('/api/engine/load', { engine, model_id: model.id })
    setEngine(s)
    chooseLocalModel(app, model, engine)
    toast(`Caricamento di ${model.name}…`)
  } catch (e) {
    toast(e.message, 'error')
    refreshEngine()
  }
}

export async function unloadModel(app) {
  try {
    app.setEngine(await api.post('/api/engine/unload'))
    app.toast('Modello scaricato')
  } catch (e) { app.toast(e.message, 'error') }
}

export function EnginePill() {
  const app = useApp()
  const { engine, nav, options } = app
  if (engine.status === 'idle') return null
  const selected = localSelection(options.model)
  const different = selected && localValue(engine.engine, engine.model_id) !== options.model
  return (
    <div className="engine-pill" title={engine.error || engine.model_name || ''}>
      {engine.status === 'starting' && <><LoaderCircle size={13} className="spin" /> {engine.progress ? `${Math.round(engine.progress.pct * 100)}%` : 'Caricamento…'}
        {engine.progress && <span className="pill-bar"><i style={{ width: `${Math.round(engine.progress.pct * 100)}%` }} /></span>}</>}
      {engine.status === 'ready' && <><span className="dot green" /> {engineLabel(engine.engine)}
        {different ? <span className="faint engine-detail">· altro modello attivo</span>
          : engine.n_ctx ? <span className="faint engine-detail">· {Math.round(engine.n_ctx / 1024)}k ctx</span> : null}</>}
      {engine.status === 'error' && <><span className="dot red" /> Errore engine</>}
      <button className="icon-btn sm" title="Impostazioni engine"
        onClick={() => nav(`/engine/${engine.model_id || ''}`)}><SlidersHorizontal size={13} /></button>
      <button className="icon-btn sm" title="Scarica modello" onClick={() => unloadModel(app)}><Power size={13} /></button>
    </div>
  )
}

function AutoLoadChip() {
  const { autoLoad, cancelAutoLoad, setEngine, refreshEngine, toast } = useApp()
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!autoLoad) return
    const iv = setInterval(() => setNow(Date.now()), 200)
    return () => clearInterval(iv)
  }, [autoLoad])
  if (!autoLoad) return null
  const remaining = Math.min(AUTO_LOAD_MS, Math.max(0, autoLoad.deadline - now))
  const loadNow = async () => {
    cancelAutoLoad()
    try { setEngine(await api.post('/api/engine/load', { engine: autoLoad.engine, model_id: autoLoad.modelId })) } catch (e) {
      toast(e.message, 'error'); refreshEngine()
    }
  }
  return (
    <div className="autoload-chip" role="status" title={`${autoLoad.name} si carica da solo se non cambi scelta`}>
      <span className="autoload-ring" style={{ '--p': 1 - remaining / AUTO_LOAD_MS }} aria-hidden="true" />
      <span>Carico tra {Math.ceil(remaining / 1000)} s</span>
      <button type="button" className="autoload-now" onClick={loadNow}>Ora</button>
      <button type="button" className="icon-btn sm" aria-label="Annulla il caricamento automatico" title="Annulla: il modello si caricherà al primo messaggio"
        onClick={cancelAutoLoad}><X size={13} /></button>
    </div>
  )
}

function ModelMeta({ m, engineId }) {
  if (engineId === 'extensa') {
    return <div className="tiny muted picker-meta">{fmtBytes(m.size)} di pesi su SSD{m.load_time ? ` · pronto in ~${Math.round(m.load_time)} s` : ''}</div>
  }
  if (m.strata_catalog) return m.ngram_ssd > 0 ? <div className="tiny muted picker-meta">Tabella N-gram / PLE · {fmtDiskGb(m.ngram_ssd)} su disco</div> : null
  return <MemoryEstimate est={m.estimate} compact />
}

export default function ModelPicker({ restricted = false, placement = 'top' }) {
  const app = useApp()
  const { options, setOptions, engine, strataModelsError, refreshStrataModels, refreshExtensaModels, providers, endpoints, nav, scheduleAutoLoad } = app
  const [open, setOpen] = useState(false)
  const [targetEngine, setTargetEngine] = useState(null)
  const [query, setQuery] = useState('')
  const current = options.model || 'local'
  const selected = localSelection(current)
  const eid = targetEngine || selected?.engine || engine.engine || 'llamacpp'
  const baseEngine = selected?.engine || engine.engine || 'llamacpp'
  const allModels = engineModels(app, eid)
  const q = query.trim().toLowerCase()
  const chatModels = q ? allModels.filter((m) => `${m.name} ${m.quant || ''}`.toLowerCase().includes(q)) : allModels
  const selectedModel = findLocalModel(app, selected)
  const listLoaded = engineListLoaded(app, eid)
  const engineValue = localValue(engine.engine, engine.model_id)
  const engineActive = ['ready', 'starting'].includes(engine.status)
  let label, sub, icon
  const cur = cliProvider(options, providers)
  const remote = apiSelection(current, endpoints)
  if (remote) {
    label = remote.modelId
    sub = remote.endpoint?.name || 'Connessione API'
    icon = 'api'
  } else if (cur) {
    const ch = cliChoice(options, cur)
    label = ch.entry && ch.entry.id ? ch.entry.label : cur.name
    sub = ch.entry && ch.entry.id ? cur.name : ''
    icon = cur.id
  } else {
    label = selected
      ? selectedModel?.name || (engine.model_id === selected.modelId ? engine.model_name : null) || 'Modello locale'
      : engineActive ? engine.model_name : 'Scegli un modello'
    sub = selected ? engineLabel(selected.engine) : engineActive ? engineLabel(engine.engine) : ''
    icon = selected?.engine || (engineActive ? engine.engine : 'local')
  }
  const refresh = (id) => {
    if (id === 'strata') refreshStrataModels()
    if (id === 'extensa') refreshExtensaModels()
  }
  const counts = Object.fromEntries(LOCAL_ENGINES.map((e) => [e.value, engineModels(app, e.value).length]))
  const pick = (m) => {
    setOpen(false)
    chooseLocalModel(app, m, eid)
    const value = localValue(eid, m.id)
    if (!(engineActive && engineValue === value) && !m.load_error) scheduleAutoLoad(eid, m)
  }

  return (
    <div className={`picker-anchor ${placement === 'composer' ? 'in-composer' : ''}`}>
      <button className="picker-btn" aria-expanded={open} aria-label="Scegli modello" title={sub ? `${label} · ${sub}` : label}
        onClick={() => { setTargetEngine(null); setQuery(''); if (!open) refresh(baseEngine); setOpen(!open) }}>
        <ProviderIcon id={icon} size={24} />
        <span className="picker-btn-text">
          <span className="ellipsis">{label}</span>
          {sub && <span className="picker-btn-sub ellipsis">{sub}</span>}
        </span>
        <ChevronDown size={15} className="muted" />
      </button>
      <AutoLoadChip />
      <Popover open={open} onClose={() => setOpen(false)} className={`picker ${placement === 'composer' ? 'up' : ''}`}>
        <div className="menu-head">Modelli locali</div>
        <div className="picker-engines" role="tablist" aria-label="Engine locale">
          {LOCAL_ENGINES.map((e) => (
            <button key={e.value} type="button" role="tab" aria-selected={eid === e.value}
              className={`picker-engine ${eid === e.value ? 'on' : ''}`}
              onClick={() => { setTargetEngine(e.value); setQuery(''); refresh(e.value) }}>
              <ProviderIcon id={e.value} size={18} />
              <span>{e.label}</span>
              {counts[e.value] > 0 && <span className="picker-count">{counts[e.value]}</span>}
              {engine.engine === e.value && engineActive && <span className={`dot ${engine.status === 'ready' ? 'green' : 'yellow'}`} />}
            </button>
          ))}
        </div>
        {allModels.length > 5 && <div className="picker-search">
          <Search size={14} className="muted" />
          <input autoFocus value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Cerca un modello" aria-label="Cerca un modello" />
        </div>}
        {eid === 'strata' && strataModelsError && <div className="small muted picker-local-hint" role="status">{strataModelsError}</div>}
        {!chatModels.length && <div className="small muted picker-local-hint">
          {!listLoaded ? 'Lettura dei modelli…' : q ? 'Nessun modello corrisponde alla ricerca.' : eid === 'strata'
            ? 'Nessun modello Strata disponibile. Cerca una variante compatibile nell’Hub.'
            : eid === 'extensa' ? 'Nessun modello trovato nella cartella models di Extensa.'
              : 'Nessun GGUF trovato. Scaricane uno dall’Hub.'}
        </div>}
        <div className="picker-list">
          {chatModels.map((m) => {
            const value = localValue(eid, m.id)
            const loaded = value === engineValue && engineActive
            const sel = current === value || (loaded && current === 'local')
            return (
              <button type="button" key={m.id} aria-pressed={sel} disabled={Boolean(m.load_error)} title={m.load_error || ''}
                className={`menu-item picker-item ${sel ? 'sel' : ''}`} onClick={() => pick(m)}>
                <div className="grow picker-item-body">
                  <div className="row picker-item-title">
                    <span className="ellipsis">{m.name}</span>
                    {loaded && <span className={`dot ${engine.status === 'ready' ? 'green' : 'yellow'}`} title={engine.status === 'ready' ? 'Caricato' : 'In caricamento'} />}
                  </div>
                  <div className="tiny muted row picker-badges">
                    {m.size > 0 && eid !== 'extensa' && <span>{m.strata_catalog ? `${fmtDiskGb(m.size)} di pesi` : fmtBytes(m.size)}</span>}
                    {m.quant && eid === 'extensa' && <span className="badge">{m.quant}</span>}
                    {m.is_moe && <span className="badge violet">MoE</span>}
                    {(m.vision || m.mmproj) && <span className="badge blue">Visione</span>}
                    {m.draft && <span className="badge green">DFlash2</span>}
                    {m.load_error && <span className="badge red">Incompleto</span>}
                  </div>
                  {loaded && engine.status === 'starting' ? <LoadProgress engine={engine} compact /> : <ModelMeta m={m} engineId={eid} />}
                </div>
                {sel && <Check size={16} className="picker-check" />}
              </button>
            )
          })}
        </div>
        {chatModels.length > 0 && <div className="tiny faint picker-local-hint">Si carica da solo {AUTO_LOAD_MS / 1000} s dopo la scelta, oppure al primo messaggio.</div>}
        <div className="menu-sep" />
        <div className="menu-head">Connessioni API</div>
        {endpoints.map((endpoint) => (
          <div key={endpoint.id}>
            <div className="picker-group" title={endpoint.base_url}><Plug size={15} /> <span className="ellipsis">{endpoint.name}</span></div>
            {endpoint.models.map((modelId) => {
              const value = `api:${endpoint.id}:${modelId}`
              const caps = apiCapabilities(endpoint, modelId)
              return (
                <button key={modelId} type="button" className={`menu-item picker-item picker-sub ${current === value ? 'sel' : ''}`}
                  onClick={() => { setOpen(false); setOptions({ model: value }) }}>
                  <span className="grow ellipsis">{modelId}</span>
                  {caps.vision && <span className="badge blue" aria-hidden="true">Visione</span>}
                  {current === value && <Check size={15} className="muted" />}
                </button>
              )
            })}
          </div>
        ))}
        <button type="button" className="menu-item" onClick={() => { setOpen(false); nav('/settings') }}>
          <Plug size={15} /> Configura connessioni API
        </button>
        <div className="menu-sep" />
        <div className="menu-head">Abbonamenti cloud (via CLI)</div>
        {restricted && <div className="tiny muted picker-local-hint">Con i permessi cartella attivi scegli un modello locale o API.</div>}
        {!restricted && providers.map((p) => {
          const active = cur?.id === p.id
          const ch = cliChoice(options, p)
          const choose = (modelId) => {
            setOpen(false)
            setOptions((o) => {
              const prev = (o.cli || {})[p.id] || {}
              const entry = (p.models || []).find((m) => m.id === modelId)
              // l'effort scelto resta solo se il nuovo modello lo supporta
              const effort = entry && entry.efforts.includes(prev.effort) ? prev.effort : ''
              return { ...o, model: `cli:${p.id}`, cli: { ...(o.cli || {}), [p.id]: { model: modelId, effort } } }
            })
          }
          if (!p.installed) {
            return (
              <div key={p.id} className="picker-item" onClick={() => { setOpen(false); nav('/settings') }}>
                <ProviderIcon id={p.id} />
                <div className="grow">
                  <div style={{ fontWeight: 500 }}>{p.name}</div>
                  <div className="tiny muted">CLI non installata — clic per configurarla</div>
                </div>
              </div>
            )
          }
          const list = p.models?.length ? p.models : [{ id: '', label: 'Predefinito', efforts: [] }]
          return (
            <div key={p.id}>
              <div className="picker-group">
                <ProviderIcon id={p.id} size={22} />
                <span style={{ fontWeight: 600 }}>{p.name}</span>
                <span className="tiny faint">{p.vendor} · il tuo abbonamento</span>
              </div>
              {list.map((m) => {
                const sel = active && ch.model === m.id
                return (
                  <div key={m.id || 'default'} className={`picker-item picker-sub ${sel ? 'sel' : ''}`} onClick={() => choose(m.id)}>
                    <span className="grow ellipsis">{m.label}</span>
                    {m.efforts?.length > 0 && <span className="tiny faint">{m.efforts.length} livelli</span>}
                    {sel && <Check size={15} className="muted" />}
                  </div>
                )
              })}
            </div>
          )
        })}
        <div className="menu-sep" />
        <button className="menu-item" onClick={() => { setOpen(false); nav(eid === 'strata' ? '/models/strata' : '/models') }}>Sfoglia e scarica modelli…</button>
        {selected && <button className="menu-item" onClick={() => { setOpen(false); nav(`/engine/${selected.modelId}`) }}>
          <SlidersHorizontal size={15} /> Impostazioni dell’engine per questo modello</button>}
      </Popover>
    </div>
  )
}
