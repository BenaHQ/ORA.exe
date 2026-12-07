import { useState } from 'react'
import { Check, ChevronDown, LoaderCircle, Plug, Power, SlidersHorizontal } from 'lucide-react'
import { useApp } from './store'
import { api, fmtBytes, fmtDiskGb } from './api'
import { Popover, ProviderIcon, Seg } from './ui'
import { LoadProgress, MemoryEstimate } from './ModelInfo'
import { cliChoice, cliProvider } from './effort'
import { apiCapabilities, apiSelection } from './endpoints'
import { chooseLocalModel, engineLabel, isChatModel, localSelection, localValue, LOCAL_ENGINES } from './localModels'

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

export default function ModelPicker({ restricted = false }) {
  const app = useApp()
  const { options, setOptions, engine, models, strataModels, strataModelsError, refreshStrataModels, providers, endpoints, nav } = app
  const [open, setOpen] = useState(false)
  const [targetEngine, setTargetEngine] = useState(null)
  const current = options.model || 'local'
  const selected = localSelection(current)
  const eid = targetEngine || selected?.engine || engine.engine || 'llamacpp'
  const baseEngine = selected?.engine || engine.engine || 'llamacpp'
  const chatModels = eid === 'strata' ? strataModels : models.filter(isChatModel)
  const selectedModel = (selected?.engine === 'strata' ? strataModels : models).find((m) => m.id === selected?.modelId)
  const listLoaded = eid === 'strata' ? app.loaded.strataModels : app.loaded.models
  let label, icon
  const cur = cliProvider(options, providers)
  const remote = apiSelection(current, endpoints)
  if (remote) {
    label = `${remote.endpoint?.name || 'Connessione API'} · ${remote.modelId}`
    icon = 'api'
  } else if (cur) {
    const ch = cliChoice(options, cur)
    label = ch.entry && ch.entry.id ? `${cur.name} · ${ch.entry.label}` : cur.name
    icon = cur.id
  } else {
    label = selected
      ? `${selectedModel?.name || (engine.model_id === selected.modelId ? engine.model_name : null) || 'Modello locale'} · ${engineLabel(selected.engine)}`
      : engine.status === 'ready' || engine.status === 'starting' ? engine.model_name : 'Scegli un modello'
    icon = 'local'
  }

  return (
    <div className="picker-anchor">
      <button className="picker-btn" aria-expanded={open} aria-label="Scegli modello" title={label}
        onClick={() => { setTargetEngine(null); if (!open && baseEngine === 'strata') refreshStrataModels(); setOpen(!open) }}>
        <ProviderIcon id={icon} size={24} />
        <span className="ellipsis">{label}</span>
        <ChevronDown size={15} className="muted" />
      </button>
      <Popover open={open} onClose={() => setOpen(false)} className="picker">
        <div className="row picker-local-head">
          <div className="menu-head grow">Modelli locali</div>
          <Seg value={eid} options={LOCAL_ENGINES} onChange={(next) => {
            setTargetEngine(next)
            if (next === 'strata') refreshStrataModels()
          }} />
        </div>
        {eid === 'strata' && strataModelsError && <div className="small muted picker-local-hint" role="status">{strataModelsError}</div>}
        {!chatModels.length && <div className="small muted picker-local-hint">
          {!listLoaded ? 'Lettura dei modelli…' : eid === 'strata'
            ? 'Nessun modello Strata disponibile. Cerca una variante compatibile nell’Hub.'
            : 'Nessun GGUF trovato. Scaricane uno dall’Hub.'}
        </div>}
        {chatModels.map((m) => {
          const value = localValue(eid, m.id)
          const loaded = value === localValue(engine.engine, engine.model_id) && ['ready', 'starting'].includes(engine.status)
          const sel = current === value || (loaded && current === 'local')
          return (
            <button type="button" key={m.id} aria-pressed={sel} className={`menu-item picker-item ${sel ? 'sel' : ''}`} onClick={() => {
              setOpen(false)
              chooseLocalModel(app, m, eid)
            }}>
              <ProviderIcon id="local" />
              <div className="grow">
                <div className="ellipsis" style={{ fontWeight: 500 }}>{m.name}</div>
                <div className="tiny muted row" style={{ gap: 6 }}>
                  {m.size > 0 && <span>{m.strata_catalog ? `${fmtDiskGb(m.size)} di pesi` : fmtBytes(m.size)}</span>}
                  {m.is_moe && <span className="badge violet" style={{ height: 16 }}>MoE</span>}
                  {(m.vision || m.mmproj) && <span className="badge blue" style={{ height: 16 }}>Visione</span>}
                  {loaded && <span className="badge green" style={{ height: 16 }}>{engine.status === 'ready' ? 'Caricato' : 'In caricamento'}</span>}
                </div>
                {loaded && engine.status === 'starting' ? <LoadProgress engine={engine} compact />
                  : m.strata_catalog ? (m.ngram_ssd > 0 && <div className="tiny muted">Tabella N-gram / PLE · {fmtDiskGb(m.ngram_ssd)} su disco</div>)
                    : <MemoryEstimate est={m.estimate} compact />}
              </div>
              {sel && <Check size={16} className="muted" />}
            </button>
          )
        })}
        {chatModels.length > 0 && <div className="tiny muted picker-local-hint">Il modello viene caricato quando invii un messaggio.</div>}
        <div className="menu-sep" />
        <div className="menu-head">Modelli via API</div>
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
      </Popover>
    </div>
  )
}
