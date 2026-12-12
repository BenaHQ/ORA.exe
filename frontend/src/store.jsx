import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { api } from './api'
import { activityChanges, notifyActivity } from './notifications'
import { getAppearance, setAppearance, systemTheme, useAppearance } from './appearance'
import { localValue } from './localModels'

// Dopo una scelta dal selettore il modello si carica da solo, se nel frattempo non parte nessuna richiesta.
export const AUTO_LOAD_MS = 15000

const Ctx = createContext(null)
export const useApp = () => useContext(Ctx)

const DEFAULT_OPTIONS = {
  model: 'local',
  tools: ['web', 'knowledge', 'memory', 'skills'],
  thinking: true,
  system_prompt: '',
  sampling: { temperature: 0.7, top_p: 0.95, top_k: 40, min_p: 0.05, repeat_penalty: 1.0, presence_penalty: 0, max_tokens: 0 },
}

function load(key, fallback) {
  try { const v = localStorage.getItem(key); return v ? { ...fallback, ...JSON.parse(v) } : fallback } catch { return fallback }
}

function parseRoute() {
  const h = window.location.hash.replace(/^#\/?/, '')
  const [path, query] = h.split('?', 2)
  const [page, id] = path.split('/')
  const params = new URLSearchParams(query)
  const messageId = page === 'c' ? params.get('message') : null
  const memoryId = page === 'memory' ? params.get('file') : null
  return { page: page || 'chat', id: id || null, messageId, memoryId }
}

export function AppProvider({ children }) {
  const [route, setRoute] = useState(parseRoute)
  const [engine, setEngine] = useState({ status: 'idle' })
  const [system, setSystem] = useState(null)
  const [models, setModels] = useState([])
  const [chats, setChats] = useState([])
  const [projects, setProjects] = useState([])
  const [providers, setProviders] = useState([])
  const [endpoints, setEndpoints] = useState([])
  const [toasts, setToasts] = useState([])
  const [theme, setThemeState] = useState(() => document.documentElement.dataset.theme || 'dark')
  const [options, setOptionsState] = useState(() => load('lumen-options', DEFAULT_OPTIONS))
  const [running, setRunning] = useState({})
  const [activity, setActivity] = useState(null)
  const [loaded, setLoaded] = useState({})
  const [strataModels, setStrataModels] = useState([])
  const [strataModelsError, setStrataModelsError] = useState('')
  const strataRequest = useRef(null)
  const [extensaModels, setExtensaModels] = useState([])
  const [autoLoad, setAutoLoad] = useState(null)
  const [palette, setPalette] = useState(false)
  const [sidebarOpen, setSidebarOpen] = useState(() => window.innerWidth > 900)
  const toastId = useRef(0)
  const memoryWrites = useRef(new Map())

  useEffect(() => {
    const f = () => setRoute(parseRoute())
    window.addEventListener('hashchange', f)
    return () => window.removeEventListener('hashchange', f)
  }, [])

  const nav = useCallback((path) => {
    if (window.matchMedia('(max-width: 900px)').matches) setSidebarOpen(false)
    if (window.location.hash === `#${path}`) setRoute(parseRoute())
    else window.location.hash = path
  }, [])

  const toast = useCallback((text, kind = 'info') => {
    const id = ++toastId.current
    setToasts((t) => [...t, { id, text, kind }])
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === 'error' ? 6000 : 3200)
  }, [])

  // Scelta esplicita del tema: smette di seguire quello di Windows (Impostazioni > Aspetto).
  const applyTheme = useCallback((t) => {
    document.documentElement.dataset.theme = t
    try { localStorage.setItem('lumen-theme', t) } catch { /* empty */ }
    setThemeState(t)
  }, [])
  const setTheme = useCallback((t) => {
    if (getAppearance().followSystem) setAppearance({ followSystem: false })
    applyTheme(t)
  }, [applyTheme])
  const appearance = useAppearance()
  useEffect(() => {
    if (!appearance.followSystem || !window.matchMedia) return
    const mq = window.matchMedia('(prefers-color-scheme: light)')
    const sync = () => applyTheme(systemTheme())
    sync()
    mq.addEventListener('change', sync)
    return () => mq.removeEventListener('change', sync)
  }, [appearance.followSystem, applyTheme])

  const setOptions = useCallback((patch) => {
    setOptionsState((o) => {
      const n = typeof patch === 'function' ? patch(o) : { ...o, ...patch }
      try { localStorage.setItem('lumen-options', JSON.stringify(n)) } catch { /* empty */ }
      return n
    })
  }, [])

  const setChatMemory = useCallback(async (id, enabled) => {
    const apply = (value) => setOptions((o) => {
      const groups = new Set(o.tools || [])
      if (value) groups.add('memory')
      else groups.delete('memory')
      return { ...o, use_memory: value, tools: [...groups] }
    })
    apply(enabled)
    if (!id) return
    const path = `/api/chats/${id}`
    const before = memoryWrites.current.get(id) || Promise.resolve()
    const write = before.catch(() => {}).then(() => api.put(path, { use_memory: enabled }))
    memoryWrites.current.set(id, write)
    const route = window.location.hash
    try {
      await write
    } catch (e) {
      toast(e.message, 'error')
      let restored = !enabled
      try {
        const saved = (await api.get(path)).chat?.meta?.options
        restored = saved?.use_memory ?? (saved?.tools ? saved.tools.includes('memory') : true)
      } catch { /* conserve the last known setting */ }
      if (memoryWrites.current.get(id) === write && window.location.hash === route) apply(restored)
    } finally {
      if (memoryWrites.current.get(id) === write) memoryWrites.current.delete(id)
    }
  }, [setOptions, toast])

  const mark = useCallback((k) => setLoaded((l) => (l[k] ? l : { ...l, [k]: true })), [])
  const refreshModels = useCallback(async () => { try { setModels(await api.get('/api/models')); mark('models') } catch { /* empty */ } }, [mark])
  const refreshStrataModels = useCallback(() => {
    if (strataRequest.current) return strataRequest.current
    strataRequest.current = api.get('/api/models/strata')
      .then((items) => { setStrataModels(items); setStrataModelsError(''); mark('strataModels') })
      .catch((error) => { setStrataModelsError(error.message); mark('strataModels') })
      .finally(() => { strataRequest.current = null })
    return strataRequest.current
  }, [mark])
  const refreshExtensaModels = useCallback(async () => {
    try { setExtensaModels(await api.get('/api/models/extensa')) } catch { /* empty */ } finally { mark('extensaModels') }
  }, [mark])
  const refreshChats = useCallback(async () => { try { setChats(await api.get('/api/chats')); mark('chats') } catch { /* empty */ } }, [mark])
  // Il vecchio "Prompt di sistema" del pannello chat stava solo in questo browser: diventa l'istruzione globale.
  const legacyPrompt = options.system_prompt
  useEffect(() => {
    if (!legacyPrompt?.trim()) return
    api.get('/api/settings').then(async (s) => {
      if (!(s.chat?.system_prompt || '').trim()) await api.put('/api/settings', { chat: { system_prompt: legacyPrompt } })
      setOptions({ system_prompt: '' })
    }).catch(() => {})
  }, []) // eslint-disable-line
  const refreshProjects = useCallback(async () => { try { setProjects(await api.get('/api/projects')); mark('projects') } catch { /* empty */ } }, [mark])
  const refreshEngine = useCallback(async () => { try { setEngine(await api.get('/api/engine/status')) } catch { /* empty */ } }, [])

  useEffect(() => {
    refreshModels(); refreshExtensaModels(); refreshChats(); refreshProjects()
    // Claude non ha più la voce "Predefinito": si sceglie sempre un modello preciso.
    api.get('/api/providers').then((p) => {
      setProviders(p.map((item) => item.id === 'claude' ? { ...item, models: (item.models || []).filter((m) => m.id) } : item))
      mark('providers')
    }).catch(() => {})
    api.get('/api/endpoints').then((items) => { if (Array.isArray(items)) setEndpoints(items) }).catch(() => {})
  }, [refreshModels, refreshExtensaModels, refreshChats, refreshProjects, mark])

  // Una scelta salvata che non è più nel catalogo della CLI passa al primo modello dell'elenco.
  useEffect(() => {
    setOptions((o) => {
      let changed = false
      const cli = { ...(o.cli || {}) }
      for (const p of providers) {
        const choice = cli[p.id]
        if (!choice || !p.models?.length || p.models.some((m) => m.id === (choice.model || ''))) continue
        cli[p.id] = { ...choice, model: p.models[0].id }
        changed = true
      }
      return changed ? { ...o, cli } : o
    })
  }, [providers, setOptions])

  const strataSelected = options.model?.startsWith('local:strata:')
  const readyStrataId = engine.engine === 'strata' && engine.status === 'ready' ? engine.model_id : null
  useEffect(() => {
    if (strataSelected || readyStrataId) refreshStrataModels()
  }, [strataSelected, readyStrataId, refreshStrataModels])

  const lastActivity = useRef(null)
  const routeRef = useRef(route)
  routeRef.current = route
  useEffect(() => {
    const source = new EventSource('/api/chat-activity/events')
    source.onmessage = ({ data }) => {
      const current = JSON.parse(data)
      for (const change of activityChanges(lastActivity.current, current)) {
        notifyActivity(change, {
          activeChatId: routeRef.current.page === 'c' ? routeRef.current.id : null,
          onOpen: (id) => nav(`/c/${id}`),
        })
      }
      lastActivity.current = current
      setActivity(current)
      refreshChats()
    }
    source.onerror = () => { lastActivity.current = null; setActivity(null) }
    return () => source.close()
  }, [refreshChats, nav])

  const anyRunning = chats.some((c) => c.running) || Object.keys(running).length > 0
  const useActivityFallback = activity === null
  useEffect(() => {
    if (!useActivityFallback || !anyRunning) return
    const iv = setInterval(refreshChats, 4000)
    return () => clearInterval(iv)
  }, [anyRunning, refreshChats, useActivityFallback])

  const chatActivity = useMemo(() => {
    const items = activity ?? chats.filter((chat) => running[chat.id] || chat.running)
      .map(({ id, title }) => ({ id, title, status: 'running', queued: 0 }))
    return Object.fromEntries(items.map((item) => [item.id, item]))
  }, [activity, chats, running])

  useEffect(() => {
    window.addEventListener('focus', refreshChats)
    return () => window.removeEventListener('focus', refreshChats)
  }, [refreshChats])

  useEffect(() => {
    let alive = true
    const tick = async () => {
      try {
        const s = await api.get('/api/system')
        if (!alive) return
        setSystem(s); setEngine(s.engine)
      } catch { /* backend non raggiungibile */ }
    }
    tick()
    const iv = setInterval(tick, 2500)
    return () => { alive = false; clearInterval(iv) }
  }, [])

  // Durante il caricamento di un modello lo stato si aggiorna più spesso, per la barra di avanzamento.
  const starting = engine.status === 'starting'
  useEffect(() => {
    if (!starting) return
    const iv = setInterval(() => { api.get('/api/engine/status').then(setEngine).catch(() => {}) }, 700)
    return () => clearInterval(iv)
  }, [starting])

  // Caricamento automatico dopo la scelta: annullato se la scelta cambia o se un messaggio carica già il modello.
  const scheduleAutoLoad = useCallback((engineId, model) => setAutoLoad({
    value: localValue(engineId, model.id), engine: engineId, modelId: model.id, name: model.name, deadline: Date.now() + AUTO_LOAD_MS,
  }), [])
  const cancelAutoLoad = useCallback(() => setAutoLoad(null), [])
  const engineValue = localValue(engine.engine, engine.model_id)
  const engineActive = engine.status === 'starting' || engine.status === 'ready'
  useEffect(() => {
    if (!autoLoad) return
    if (options.model !== autoLoad.value || (engineActive && engineValue === autoLoad.value)) { setAutoLoad(null); return }
    const t = setTimeout(async () => {
      setAutoLoad(null)
      try {
        setEngine(await api.post('/api/engine/load', { engine: autoLoad.engine, model_id: autoLoad.modelId }))
      } catch (e) {
        // 409: l'engine sta servendo una richiesta, il modello verrà caricato al prossimo messaggio
        if (e.status !== 409) toast(e.message, 'error')
        refreshEngine()
      }
    }, Math.max(0, autoLoad.deadline - Date.now()))
    return () => clearTimeout(t)
  }, [autoLoad, options.model, engineActive, engineValue, refreshEngine, toast])

  // Parametri consigliati: quando si carica un modello diverso, il campionamento prende i suoi valori.
  const applied = useRef(null)
  useEffect(() => {
    if (options.model !== 'local') return
    const mid = engine.model_id
    if (!mid || (engine.status !== 'starting' && engine.status !== 'ready')) return
    // all'apertura dell'app un modello già pronto tiene i parametri attuali
    if (applied.current === null && engine.status === 'ready') { applied.current = mid; return }
    if (applied.current === mid) return
    applied.current = mid
    const m = models.find((x) => x.id === mid)
    if (!m?.recommended || options.auto_sampling === false) return
    setOptions((o) => ({ ...o, sampling: { ...(o.sampling || {}), ...m.recommended.values } }))
    toast(`Parametri consigliati per ${m.name} applicati`)
  }, [engine.model_id, engine.status, models, options.model, options.auto_sampling, setOptions, toast])

  const value = useMemo(() => ({
    route, nav, engine, setEngine, refreshEngine, system, models, refreshModels, strataModels, strataModelsError,
    refreshStrataModels, extensaModels, refreshExtensaModels, autoLoad, scheduleAutoLoad, cancelAutoLoad, chats, refreshChats, projects,
    refreshProjects, providers, setProviders, endpoints, setEndpoints, toast, theme, setTheme, options, setOptions, setChatMemory, chatActivity, setRunning,
    sidebarOpen, setSidebarOpen, loaded, palette, setPalette,
  }), [loaded, palette, route, nav, engine, refreshEngine, system, models, refreshModels, strataModels, strataModelsError,
    refreshStrataModels, extensaModels, refreshExtensaModels, autoLoad, scheduleAutoLoad, cancelAutoLoad, chats, refreshChats, projects, refreshProjects,
    providers, endpoints, toast, theme, setTheme, options, setOptions, setChatMemory, chatActivity, sidebarOpen])

  return (
    <Ctx.Provider value={value}>
      {children}
      <div className="toasts">
        {toasts.map((t) => <div key={t.id} className={`toast ${t.kind}`}>
          <span className={`dot ${t.kind === 'error' ? 'red' : 'green'}`} />{t.text}</div>)}
      </div>
    </Ctx.Provider>
  )
}
