import { useEffect, useRef, useState } from 'react'
import { Boxes, Check, ChevronDown, Pin, PinOff, Plug, Search, SlidersHorizontal, X } from 'lucide-react'
import { AUTO_LOAD_MS, useApp } from './store'
import { api, fmtBytes, fmtDiskGb } from './api'
import { Popover, ProviderIcon, uiZoom } from './ui'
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

/* ------------------------------------------------------------------ voci fissate */
const CLOUD_NAMES = { claude: 'Claude', codex: 'ChatGPT', antigravity: 'Gemini', gemini: 'Gemini' }
const cloudName = (p) => CLOUD_NAMES[p.id] || p.name.split(' · ')[0]
const cliModels = (p) => {
  const list = (p.models || []).filter((m) => m.id || p.id !== 'claude')
  return list.length ? list : [{ id: '', label: 'Predefinito', efforts: [] }]
}

function PinButton({ pinned, onToggle }) {
  return <span role="button" tabIndex={-1} className={`picker-pin ${pinned ? 'on' : ''}`} aria-label={pinned ? 'Togli dai fissati' : 'Fissa in alto'}
    data-tip={pinned ? 'Togli dai fissati' : 'Fissa in alto'} data-tip-side="left"
    onClick={(e) => { e.stopPropagation(); onToggle() }}>{pinned ? <PinOff size={13} /> : <Pin size={13} />}</span>
}

function sizeLabel(m, eid) {
  if (!(m.size > 0)) return eid === 'extensa' && m.quant ? m.quant : ''
  return m.strata_catalog ? fmtDiskGb(m.size) : fmtBytes(m.size)
}

export default function ModelPicker({ restricted = false, placement = 'top' }) {
  const app = useApp()
  const { options, setOptions, engine, strataModelsError, refreshStrataModels, refreshExtensaModels, providers, endpoints, nav, scheduleAutoLoad } = app
  const [open, setOpen] = useState(false)
  const [targetEngine, setTargetEngine] = useState(null)
  const [query, setQuery] = useState('')
  const [fly, setFly] = useState(null)
  const body = useRef(null)
  const flyTimer = useRef(null)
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
  const pins = options.pinned_models || []
  const togglePin = (key) => setOptions((o) => {
    const list = o.pinned_models || []
    return { ...o, pinned_models: list.includes(key) ? list.filter((k) => k !== key) : [...list, key] }
  })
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
    sub = ch.entry && ch.entry.id ? cloudName(cur) : ''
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
  const close = () => { setOpen(false); setFly(null) }
  const pickLocal = (m, engineId) => {
    close()
    chooseLocalModel(app, m, engineId)
    const value = localValue(engineId, m.id)
    if (!(engineActive && engineValue === value) && !m.load_error) scheduleAutoLoad(engineId, m)
  }
  const pickCli = (p, modelId) => {
    close()
    setOptions((o) => {
      const prev = (o.cli || {})[p.id] || {}
      const entry = (p.models || []).find((m) => m.id === modelId)
      // l'effort scelto resta solo se il nuovo modello lo supporta
      const effort = entry && entry.efforts.includes(prev.effort) ? prev.effort : ''
      return { ...o, model: `cli:${p.id}`, cli: { ...(o.cli || {}), [p.id]: { model: modelId, effort } } }
    })
  }
  const cliSelected = (p, modelId) => cur?.id === p.id && cliChoice(options, p).model === modelId

  // Fissati, raggruppati per provenienza: locali, poi ogni abbonamento cloud, poi le connessioni API.
  const pinnedGroups = []
  const addPinned = (key, label, item) => {
    let g = pinnedGroups.find((x) => x.key === key)
    if (!g) pinnedGroups.push(g = { key, label, items: [] })
    g.items.push(item)
  }
  const order = (key) => key === 'local' ? 0 : key.startsWith('cli:') ? 1 + providers.findIndex((p) => `cli:${p.id}` === key) : 50
  for (const key of pins) {
    const local = localSelection(key)
    if (local) {
      const m = findLocalModel(app, local)
      if (!m && engineListLoaded(app, local.engine)) continue
      addPinned('local', 'Locali', { key, icon: local.engine, label: m?.name || local.modelId, sub: engineLabel(local.engine),
        sel: current === key || (current === 'local' && engineActive && engineValue === key), disabled: !m || Boolean(m.load_error),
        pick: () => m && pickLocal(m, local.engine) })
      continue
    }
    const api = apiSelection(key, endpoints)
    if (api) {
      if (!api.endpoint?.models.includes(api.modelId)) continue
      addPinned('api', 'Connessioni API', { key, icon: 'api', label: api.modelId, sub: api.endpoint.name, sel: current === key,
        pick: () => { close(); setOptions({ model: key }) } })
      continue
    }
    const cli = /^cli:([^:]+):(.*)$/.exec(key)
    const p = cli && providers.find((x) => x.id === cli[1])
    if (!p?.installed || restricted) continue
    const entry = cliModels(p).find((m) => m.id === cli[2])
    if (!entry) continue
    addPinned(`cli:${p.id}`, cloudName(p), { key, icon: p.id, label: entry.label, sub: '', sel: cliSelected(p, entry.id),
      pick: () => pickCli(p, entry.id) })
  }
  pinnedGroups.sort((a, b) => order(a.key) - order(b.key))

  // Menu a comparsa di un abbonamento cloud: si apre al passaggio del cursore sopra la sua voce.
  const keepFly = () => clearTimeout(flyTimer.current)
  const leaveFly = () => { clearTimeout(flyTimer.current); flyTimer.current = setTimeout(() => setFly(null), 220) }
  const showFly = (p, el) => {
    keepFly()
    const box = body.current?.getBoundingClientRect()
    const r = el.getBoundingClientRect()
    if (!box) return
    const width = 250, z = uiZoom()
    setFly({ id: p.id, left: Math.max(6, Math.min((r.left - box.left) / z, box.width / z - width - 6)), bottom: (box.bottom - r.top) / z + 2, width })
  }
  useEffect(() => () => clearTimeout(flyTimer.current), [])
  const flyProvider = fly && providers.find((p) => p.id === fly.id)

  return (
    <div className={`picker-anchor ${placement === 'composer' ? 'in-composer' : ''}`}>
      <button className="picker-btn" aria-expanded={open} aria-label="Scegli modello" data-tip={open ? undefined : (sub ? `${label} · ${sub}` : label)}
        onClick={() => { setTargetEngine(null); setQuery(''); setFly(null); if (!open) refresh(baseEngine); setOpen(!open) }}>
        <ProviderIcon id={icon} size={24} />
        <span className="picker-btn-text">
          <span className="ellipsis">{label}</span>
          {sub && <span className="picker-btn-sub ellipsis">{sub}</span>}
        </span>
        <ChevronDown size={14} className="muted" />
      </button>
      <AutoLoadChip />
      <Popover open={open} onClose={close} className={`picker ${placement === 'composer' ? 'up' : ''}`}>
        <div className="picker-body" ref={body}>
          <div className="picker-scroll" onScroll={() => setFly(null)}>
            {pinnedGroups.length > 0 && <>
              <div className="menu-head">Fissati</div>
              {pinnedGroups.map((g) => <div key={g.key} className="picker-pinned-group">
                {pinnedGroups.length > 1 && <div className="picker-pinned-label">{g.label}</div>}
                {g.items.map((it) => (
                  <button type="button" key={it.key} disabled={it.disabled} className={`menu-item picker-item picker-row ${it.sel ? 'sel' : ''}`} onClick={it.pick}>
                    <ProviderIcon id={it.icon} size={18} />
                    <span className="grow ellipsis">{it.label}</span>
                    <span className="tiny faint picker-row-sub">{it.sub}</span>
                    <PinButton pinned onToggle={() => togglePin(it.key)} />
                    {it.sel && <Check size={15} className="picker-check" />}
                  </button>
                ))}
              </div>)}
              <div className="menu-sep" />
            </>}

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
                const loading = loaded && engine.status === 'starting'
                const pct = loading && engine.progress ? Math.round(engine.progress.pct * 100) : null
                const size = sizeLabel(m, eid)
                const badges = [(m.vision || m.mmproj) && <span key="v" className="badge blue">Visione</span>,
                  m.is_moe && <span key="m" className="badge violet">MoE</span>,
                  m.draft && <span key="d" className="badge green">DFlash2</span>,
                  m.load_error && <span key="e" className="badge red">Incompleto</span>].filter(Boolean)
                return (
                  <button type="button" key={m.id} aria-pressed={sel} disabled={Boolean(m.load_error)}
                    data-tip={m.load_error || undefined} className={`menu-item picker-item picker-local ${sel ? 'sel' : ''}`} onClick={() => pickLocal(m, eid)}>
                    <span className="grow picker-item-body">
                      <span className="picker-line">
                        <span className="ellipsis picker-name">{m.name}</span>
                        {loaded && <span className={`dot ${engine.status === 'ready' ? 'green' : 'yellow'}`} />}
                        {size && <span className="picker-size">{size}</span>}
                      </span>
                      {loading ? <span className="picker-line tiny muted">
                        <span className="picker-loadbar"><i style={{ width: `${pct ?? 0}%` }} /></span>{pct != null ? `${pct}%` : 'Caricamento…'}
                      </span> : badges.length > 0 && <span className="picker-line picker-badges">{badges}</span>}
                    </span>
                    <PinButton pinned={pins.includes(value)} onToggle={() => togglePin(value)} />
                    {sel && <Check size={15} className="picker-check" />}
                  </button>
                )
              })}
            </div>

            <div className="menu-sep" />
            <div className="menu-head">Abbonamenti cloud</div>
            {restricted ? <div className="tiny muted picker-local-hint">Con i permessi cartella attivi scegli un modello locale o API.</div>
              : <div className="cloud-row" onMouseLeave={leaveFly}>
                {providers.map((p) => {
                  const active = cur?.id === p.id
                  return <button type="button" key={p.id} className={`cloud-tab ${active ? 'on' : ''} ${fly?.id === p.id ? 'hover' : ''} ${p.installed ? '' : 'off'}`}
                    aria-haspopup={p.installed ? 'menu' : undefined} aria-expanded={fly?.id === p.id}
                    data-tip={p.installed ? undefined : 'CLI non installata · clic per configurarla'}
                    onMouseEnter={(e) => p.installed ? showFly(p, e.currentTarget) : setFly(null)}
                    onFocus={(e) => p.installed && showFly(p, e.currentTarget)}
                    onClick={(e) => { if (!p.installed) { close(); nav('/settings') } else if (fly?.id === p.id) setFly(null); else showFly(p, e.currentTarget) }}>
                    <ProviderIcon id={p.id} size={18} />
                    <span className="cloud-tab-text">
                      <span>{cloudName(p)}</span>
                      {active && <span className="cloud-tab-model ellipsis">{cliChoice(options, p).entry?.label}</span>}
                    </span>
                  </button>
                })}
              </div>}

            <div className="menu-sep" />
            <div className="menu-head">Connessioni API</div>
            {endpoints.map((endpoint) => (
              <div key={endpoint.id}>
                <div className="picker-group" title={endpoint.base_url}><Plug size={14} /> <span className="ellipsis">{endpoint.name}</span></div>
                {endpoint.models.map((modelId) => {
                  const value = `api:${endpoint.id}:${modelId}`
                  const caps = apiCapabilities(endpoint, modelId)
                  return (
                    <button key={modelId} type="button" className={`menu-item picker-item picker-sub ${current === value ? 'sel' : ''}`}
                      onClick={() => { close(); setOptions({ model: value }) }}>
                      <span className="grow ellipsis">{modelId}</span>
                      {caps.vision && <span className="badge blue" aria-hidden="true">Visione</span>}
                      <PinButton pinned={pins.includes(value)} onToggle={() => togglePin(value)} />
                      {current === value && <Check size={15} className="picker-check" />}
                    </button>
                  )
                })}
              </div>
            ))}
            <button type="button" className="menu-item picker-link" onClick={() => { close(); nav('/settings') }}>
              <Plug size={15} /> {endpoints.length ? 'Gestisci connessioni API' : 'Aggiungi una connessione API'}
            </button>
            <div className="menu-sep" />
            <div className="picker-foot">
              <button type="button" className="menu-item picker-link" onClick={() => { close(); nav(eid === 'strata' ? '/models/strata' : '/models') }}>
                <Boxes size={15} /> Libreria modelli</button>
              <button type="button" className="menu-item picker-link" onClick={() => { close(); nav(`/engine/${selected?.modelId || engine.model_id || ''}`) }}>
                <SlidersHorizontal size={15} /> Engine e tuning</button>
            </div>
          </div>
          {flyProvider && <div className="cloud-fly popover" role="menu" style={{ left: fly.left, bottom: fly.bottom, width: fly.width }}
            onMouseEnter={keepFly} onMouseLeave={leaveFly}>
            <div className="menu-head">{flyProvider.name} · {flyProvider.vendor}</div>
            {cliModels(flyProvider).map((m) => {
              const key = `cli:${flyProvider.id}:${m.id}`
              const sel = cliSelected(flyProvider, m.id)
              return <button type="button" key={m.id || 'default'} role="menuitem" className={`menu-item picker-item picker-row ${sel ? 'sel' : ''}`}
                onClick={() => pickCli(flyProvider, m.id)}>
                <span className="grow ellipsis">{m.label}</span>
                {m.efforts?.length > 0 && <span className="tiny faint">{m.efforts.length} livelli</span>}
                {m.id && <PinButton pinned={pins.includes(key)} onToggle={() => togglePin(key)} />}
                {sel && <Check size={15} className="picker-check" />}
              </button>
            })}
            <div className="tiny faint" style={{ padding: '4px 10px 4px' }}>Usa il tuo abbonamento tramite la CLI ufficiale.</div>
          </div>}
        </div>
      </Popover>
    </div>
  )
}
