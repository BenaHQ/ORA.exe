import { useEffect, useState } from 'react'
import { Boxes, Download, ExternalLink, Gauge, Heart, HardDrive, Image as ImageIcon, LoaderCircle, Mic, Pause, Play, RefreshCw, Search, SlidersHorizontal, Power } from 'lucide-react'
import { useApp } from './store'
import { api, fmtBytes, fmtDiskGb, fmtNum, timeAgo } from './api'
import { loadModel, unloadModel } from './ModelPicker'
import Markdown from './Markdown'
import { Loading } from './ui'
import { LoadProgress, MemoryEstimate } from './ModelInfo'
import { chooseLocalModel, isChatModel } from './localModels'
import AudioTranscriptionDialog from './AudioTranscriptionDialog'
import ImageGenerationDialog from './ImageGenerationDialog'
import ModelComparison from './ModelComparison'

function fmtCtx(n) { return n >= 1024 ? `${Math.round(n / 1024)}k` : `${n || '—'}` }

function LocalModels({ setTab }) {
  const app = useApp()
  const { models, engine, nav, loaded } = app
  const [transcriber, setTranscriber] = useState(null)
  const [imageModel, setImageModel] = useState(null)
  if (!loaded.models) return <Loading text="Lettura dei modelli locali…" />
  if (!models.length) return (
    <div className="empty"><Boxes size={34} /><div style={{ fontWeight: 600, color: 'var(--fg)' }}>Nessun modello locale</div>
      <div className="small" style={{ margin: '4px 0 14px' }}>Cerca un GGUF su Hugging Face e scaricalo con un clic.</div>
      <button className="btn primary" onClick={() => setTab('hub')}><Search size={15} /> Esplora l'hub</button></div>
  )
  return (
    <><div className="grid cols-2">
      {models.map((m, i) => {
        const loaded = engine.model_id === m.id && engine.status !== 'idle'
        const meta = m.meta || {}
        const audio = m.kind === 'transcription' || m.kind === 'audio'
        const image = m.kind === 'image'
        const embedding = m.kind === 'embedding'
        return (
          <div key={m.id} className={`card model-card ${loaded ? 'loaded' : ''}`} style={{ animationDelay: `${i * 30}ms` }}>
            <div className="row" style={{ alignItems: 'flex-start' }}>
              <div className="grow">
                <div className="model-name">{m.name}</div>
                <div className="model-repo ellipsis">{m.repo}</div>
              </div>
              <span className="badge blue">GGUF</span>
            </div>
            <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
              {m.quant && <span className="badge outline">{m.quant}</span>}
              {m.is_moe && <span className="badge violet">MoE · {meta.experts}×</span>}
              {m.mmproj && <span className="badge blue">Visione</span>}
              {audio && <span className="badge blue">{m.kind === 'transcription' ? 'Trascrizione audio' : 'Audio'}</span>}
              {image && <span className="badge blue">Generazione immagini</span>}
              {embedding && <span className="badge blue">Embedding</span>}
              {m.projector_needs_choice && <span className="badge outline">Proiettore da configurare</span>}
              {m.shards && <span className={`badge ${m.load_error ? 'yellow' : 'outline'}`}>
                Parti {m.shards.present}/{m.shards.expected}
              </span>}
              {m.drafts?.map((d) => <span key={d.path} className="badge green">{d.type.replace('draft-', '').toUpperCase()}</span>)}
              {!image && !meta.architecture && !m.load_error && <span className="badge yellow">Architettura assente</span>}
              {m.recommended && <span className="badge outline" title={`Parametri ${m.recommended.label}`}>Parametri consigliati</span>}
            </div>
            {m.load_error && <div className="small muted">{m.load_error}</div>}
            {loaded && engine.status === 'starting' ? <LoadProgress engine={engine} /> : isChatModel(m) && <MemoryEstimate est={m.estimate} />}
            {audio || image || embedding
              ? <div className="small muted">
                {fmtBytes(m.size)}{m.kind === 'transcription' && m.transcription_available ? ' · audio.cpp' : ''}
                {image && (m.image_missing?.length
                  ? <div>Componenti mancanti · {m.image_missing.join(', ')}</div>
                  : <div>Encoder di testo e VAE disponibili</div>)}
              </div>
              : <div className="spec-grid">
              <div className="spec"><span>Dimensione</span><b>{fmtBytes(m.size)}</b></div>
              <div className="spec"><span>Parametri</span><b>{meta.size_label || '—'}</b></div>
              <div className="spec"><span>Contesto</span><b>{fmtCtx(meta.context_length)}</b></div>
              <div className="spec"><span>Layer</span><b>{meta.layers || '—'}</b></div>
              </div>}
            <div className="row">
              {image ? <button className="btn sm primary" disabled={!m.image_available} onClick={() => setImageModel(m)}>
                <ImageIcon size={14} /> Genera
              </button> : embedding ? (meta.architecture === 'gemma-embedding2' &&
                <button className="btn sm" onClick={() => nav('/knowledge')}>Apri Conoscenza</button>
              ) : audio ? (m.kind === 'transcription' && <button className="btn sm primary" disabled={!m.transcription_available}
                title={!m.transcription_available ? 'Motore audio.cpp non disponibile' : undefined}
                onClick={() => setTranscriber(m)}><Mic size={14} /> Trascrivi</button>) : <>
                {loaded
                  ? <button className="btn sm" onClick={() => unloadModel(app)}><Power size={14} /> Scarica</button>
                  : <button className="btn sm primary" disabled={!isChatModel(m)} onClick={() => loadModel(app, m)}><Play size={14} /> Carica</button>}
                <button className="btn sm" onClick={() => nav(`/engine/${m.id}`)}><SlidersHorizontal size={14} /> Tuning</button>
              </>}
              <div className="grow" />
              {loaded && engine.status === 'ready' && <span className="tiny" style={{ color: 'var(--primary)' }}>● in esecuzione</span>}
              {loaded && engine.status === 'starting' && <span className="tiny muted row"><LoaderCircle size={12} className="spin" /> avvio</span>}
            </div>
          </div>
        )
      })}
    </div>
      {transcriber && <AudioTranscriptionDialog model={transcriber} onClose={() => setTranscriber(null)} />}
      {imageModel && <ImageGenerationDialog model={imageModel} onClose={() => setImageModel(null)} />}
    </>
  )
}

function HuggingFaceHub() {
  const { toast, refreshModels } = useApp()
  const [q, setQ] = useState('unsloth GGUF')
  const [results, setResults] = useState([])
  const [busy, setBusy] = useState(false)
  const [sel, setSel] = useState(null)
  const [files, setFiles] = useState(null)
  const [showCard, setShowCard] = useState(false)

  const search = async (query = q) => {
    setBusy(true)
    try { setResults(await api.get(`/api/hub/search?q=${encodeURIComponent(query)}`)) } catch (e) { toast(e.message, 'error') }
    setBusy(false)
  }
  useEffect(() => { search() }, []) // eslint-disable-line
  const open = (repo) => {
    if (repo === sel) return
    setSel(repo); setFiles(null); setShowCard(false)
  }
  useEffect(() => {
    if (!sel) return
    const request = new AbortController()
    api.get(`/api/hub/files?repo=${encodeURIComponent(sel)}`, { signal: request.signal })
      .then((listing) => { if (!request.signal.aborted) setFiles(listing) })
      .catch((e) => { if (!request.signal.aborted) toast(e.message, 'error') })
    return () => request.abort()
  }, [sel, toast])
  const download = async (v) => {
    const selected = v.projector ? [...v.files, v.projector] : v.files
    try {
      await api.post('/api/hub/download', { repo: sel, files: selected })
      toast(`Download avviato per ${v.name}`)
      setTimeout(refreshModels, 1500)
    } catch (e) { toast(e.message, 'error') }
  }

  return (
    <div className="hub-columns">
      <div className="card" style={{ overflow: 'hidden' }}>
        <div style={{ padding: 12, borderBottom: '1px solid var(--border)' }}>
          <div className="sb-search" style={{ marginTop: 0 }}>
            <Search size={14} />
            <input className="input" style={{ paddingLeft: 32 }} value={q} placeholder="Cerca modelli GGUF su Hugging Face"
              onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') search() }} />
          </div>
          <div className="row" style={{ marginTop: 8, flexWrap: 'wrap', gap: 6 }}>
            {['unsloth', 'Qwen', 'gemma', 'Inkling', 'coder', 'vision'].map((s) =>
              <button key={s} className="chip" style={{ height: 26 }} onClick={() => { setQ(s); search(s) }}>{s}</button>)}
          </div>
        </div>
        <div style={{ maxHeight: '62vh', overflowY: 'auto' }}>
          {busy && <div className="row muted small" style={{ padding: 14 }}><LoaderCircle size={14} className="spin" /> Ricerca…</div>}
          {!busy && results.map((r) => (
            <div key={r.repo} className={`hub-row ${sel === r.repo ? 'sel' : ''}`} onClick={() => open(r.repo)}>
              <div className="grow">
                <div className="ellipsis" style={{ fontWeight: 500 }}>{r.repo.split('/')[1]}</div>
                <div className="tiny muted">{r.repo.split('/')[0]} · {r.updated ? timeAgo(new Date(r.updated).getTime() / 1000) : ''}</div>
              </div>
              <span className="tiny muted row" style={{ gap: 4 }}><Download size={12} />{fmtNum(r.downloads)}</span>
              <span className="tiny muted row" style={{ gap: 4 }}><Heart size={12} />{fmtNum(r.likes)}</span>
            </div>
          ))}
        </div>
      </div>
      <div className="card pad" style={{ minHeight: 300 }}>
        {!sel && <div className="empty" style={{ border: 0 }}><HardDrive size={30} /><div>Scegli un repository per vedere le quantizzazioni disponibili.</div></div>}
        {sel && <>
          <div className="row" style={{ marginBottom: 12 }}>
            <div className="grow"><div style={{ fontWeight: 600, fontSize: 16 }}>{sel.split('/')[1]}</div><div className="small muted">{sel.split('/')[0]}</div></div>
            <a className="btn sm" href={`https://huggingface.co/${sel}`} target="_blank" rel="noreferrer"><ExternalLink size={13} /> Hugging Face</a>
          </div>
          {!files && <div className="row muted small"><LoaderCircle size={14} className="spin" /> Lettura dei file…</div>}
          {files && <>
            <div className="small muted" style={{ marginBottom: 8 }}>{files.variants.length} quantizzazioni · il badge indica se entrano nella tua VRAM</div>
            <div className="card" style={{ overflow: 'hidden' }}>
              {files.variants.map((v) => (
                <div key={v.id} className="list-row">
                  <div className="grow">
                    <div className="small ellipsis" style={{ fontWeight: 500 }}>{v.name}</div>
                    <div className="tiny muted">
                      {v.expected_parts ? `Parti ${v.files.length}/${v.expected_parts} · ` : ''}{v.ngram_ssd > 0 ? fmtDiskGb(v.size) : fmtBytes(v.size)}
                      {v.projector && ' · Proiettore incluso'}
                    </div>
                    {v.ngram_ssd > 0 && <div className="tiny muted">
                      Pesi {fmtDiskGb(v.weight_bytes)} · N-gram su SSD {fmtDiskGb(v.ngram_ssd)}
                    </div>}
                    {!v.ngram_ssd && v.ngram_bytes > 0 && <div className="tiny muted">
                      N-gram inclusa nella stima RAM/VRAM · {fmtDiskGb(v.ngram_bytes)}
                    </div>}
                    {v.local_tok_s > 0 && <div className="tiny muted">{v.local_tok_s.toFixed(1)} tok/s misurati su questo PC</div>}
                  </div>
                  {v.quant && <span className="badge outline">{v.quant}</span>}
                  <span className={`badge ${v.fit.level === 'gpu' ? 'green' : v.fit.level === 'hybrid' ? 'yellow' : 'red'}`}>{v.fit.label}</span>
                  <button className="btn sm" disabled={Boolean(v.missing_parts.length)} onClick={() => download(v)}>
                    <Download size={13} /> Scarica
                  </button>
                </div>
              ))}
              {files.variants.length === 0 && <div className="small muted" style={{ padding: 14 }}>Nessun file GGUF in questo repository.</div>}
            </div>
            {files.aux?.length > 0 && <div className="tiny muted" style={{ marginTop: 8 }}>
              File accessori: {files.aux.map((a) => a.file.split('/').pop()).join(', ')}</div>}
            {files.card && <>
              <button className="btn sm ghost" style={{ marginTop: 12 }} onClick={() => setShowCard(!showCard)}>{showCard ? 'Nascondi' : 'Mostra'} scheda del modello</button>
              {showCard && <div style={{ marginTop: 10, maxHeight: 420, overflow: 'auto' }}><Markdown text={files.card.replace(/^---[\s\S]*?---/, '')} /></div>}
            </>}
          </>}
        </>}
      </div>
    </div>
  )
}

const strataFit = {
  resident: ['green', 'Gira in VRAM', 'È il profilo più veloce previsto da Strata.'],
  unified: ['green', 'Gira in memoria unificata', 'La velocità dipende dalla banda della memoria condivisa.'],
  hybrid: ['yellow', 'Gira in GPU + RAM', 'La parte dei pesi letta dalla RAM riduce la velocità rispetto al caricamento in VRAM.'],
  fits: ['yellow', 'Pesi entro GPU + RAM', 'La velocità dipende da quanti pesi rimangono sulla GPU.'],
  drive: ['yellow', 'Gira con streaming da SSD', 'Strata prevede letture di pesi dal disco oltre alla tabella di lookup, con una velocità inferiore.'],
  slower: ['yellow', 'Memoria limitata', 'Strata prevede un avvio più lento con i pesi fuori memoria.'],
  unsupported: ['red', 'Non utilizzabile con questo profilo', 'Strata segnala un limite della GPU o della memoria.'],
  unknown: ['outline', 'Compatibilità hardware da verificare', 'Strata non ha fornito un profilo per questo PC.'],
}

const qwen4Tiers = {
  Compact: ['La quantizzazione più piccola. Riduce l’occupazione dei pesi con una perdita di fedeltà maggiore.', '12–16 GB di VRAM consigliati'],
  Balanced: ['La quantizzazione intermedia. Mantiene una fedeltà vicina a Ultra con pesi più piccoli.', '24 GB di VRAM consigliati'],
  Ultra: ['La quantizzazione più fedele al modello originale fra le tre.', '32 GB di VRAM o più consigliati'],
}

function StrataRepository({ model }) {
  const [card, setCard] = useState(null)
  const [error, setError] = useState('')
  const repo = model.repo
  useEffect(() => {
    if (!repo) return
    const request = new AbortController()
    api.get(`/api/hub/card?${new URLSearchParams({ repo })}`, { signal: request.signal })
      .then(({ card }) => { if (!request.signal.aborted) setCard(card) })
      .catch((e) => { if (!request.signal.aborted) setError(e.message) })
    return () => request.abort()
  }, [repo])

  if (!repo) return <div className="small muted">Strata non indica un repository pubblico per questa variante.</div>
  return <section className="col" style={{ gap: 8 }}>
    <div className="row" style={{ flexWrap: 'wrap' }}>
      <strong className="grow small">{repo}</strong>
      <a className="btn sm" href={`https://huggingface.co/${repo}`} target="_blank" rel="noreferrer">
        <ExternalLink size={13} /> Hugging Face
      </a>
    </div>
    {card && <details open>
      <summary className="small">Scheda del repository</summary>
      <div className="hub-repository"><Markdown skipHtml text={card.replace(/^---[\s\S]*?---/, '')} /></div>
    </details>}
    {error && <span className="tiny muted">Scheda del repository non raggiungibile.</span>}
    {card === null && !error && <span className="tiny muted">Lettura della scheda del repository…</span>}
  </section>
}

function StrataHub() {
  const app = useApp()
  const { engine, setEngine, toast } = app
  const [catalog, setCatalog] = useState(null)
  const [issue, setIssue] = useState('')
  const [query, setQuery] = useState('')
  const [selection, setSelection] = useState(null)
  const [plan, setPlan] = useState(null)
  const [planIssue, setPlanIssue] = useState('')
  const [working, setWorking] = useState(false)
  const [pendingUpdate, setPendingUpdate] = useState(null)
  const [benchBusy, setBenchBusy] = useState(false)
  const [benchmark, setBenchmark] = useState(null)
  const [revision, setRevision] = useState(0)
  const selected = catalog?.find((row) => row.id === selection)
  const family = selected?.family
  const variant = selected?.variant
  const resetPlan = () => { setPlan(null); setPlanIssue(''); setBenchmark(null) }
  useEffect(() => {
    const updated = () => {
      setPlan(null)
      setPlanIssue('')
      setRevision((n) => n + 1)
    }
    window.addEventListener('lumen:engine-updated', updated)
    return () => window.removeEventListener('lumen:engine-updated', updated)
  }, [])
  useEffect(() => {
    const request = new AbortController()
    api.get('/api/hub/strata', { signal: request.signal })
      .then(({ models }) => { setCatalog(models); setIssue('') })
      .catch((e) => { if (!request.signal.aborted) setIssue(e.message) })
    return () => request.abort()
  }, [revision])
  useEffect(() => {
    if (!family) return
    const request = new AbortController()
    const qs = new URLSearchParams({ family, variant })
    api.get(`/api/hub/strata/plan?${qs}`, { signal: request.signal })
      .then((result) => { if (!request.signal.aborted) setPlan(result) })
      .catch((e) => { if (!request.signal.aborted) setPlanIssue(e.message) })
    return () => request.abort()
  }, [family, variant, revision])
  useEffect(() => {
    if (!pendingUpdate) return
    const timer = setInterval(async () => {
      try {
        const { jobs } = await api.get('/api/engines/updates')
        if (['done', 'error'].includes(jobs[pendingUpdate]?.status)) setPendingUpdate(null)
      } catch { /* retry on the next poll */ }
    }, 2000)
    return () => clearInterval(timer)
  }, [pendingUpdate])

  const start = async () => {
    setWorking(true)
    try {
      if (plan.engine_ready) {
        const result = await api.post('/api/hub/strata/load', { family, variant })
        setEngine(result)
        chooseLocalModel(app, { id: result.model_id }, 'strata')
      } else {
        await api.post('/api/engines/updates', { ...plan.engine_offer, family, variant })
        setPendingUpdate(plan.engine_offer.component)
        window.dispatchEvent(new Event('lumen:engine-update-started'))
      }
    } catch (e) { toast(e.message, 'error') }
    finally { setWorking(false) }
  }
  const matches = (catalog || []).filter((row) =>
    `${row.family_title} ${row.variant} ${row.repo || ''}`.toLowerCase().includes(query.trim().toLowerCase()))
  const tier = family === 'qwen4-35b-a3b' ? qwen4Tiers[variant] : null
  const [fitColor, fitLabel, speed] = strataFit[selected?.fit] || strataFit.unknown
  const currentBenchmark = benchmark?.id === selected?.id ? benchmark?.data || selected?.benchmark : selected?.benchmark
  const [activeFamily, activeVariant] = engine.catalog || [engine.params?.family, engine.params?.model]
  const canMeasure = engine.status === 'ready' && engine.engine === 'strata' &&
    activeFamily === family && activeVariant === variant
  const measure = async () => {
    setBenchBusy(true)
    try {
      const data = await api.post(`/api/engine/bench?${new URLSearchParams({ family, variant })}`)
      setBenchmark({ id: selected.id, data })
      if (!data.gen) toast('Strata non ha restituito una velocità misurata per questo test.', 'error')
    } catch (e) { toast(e.message, 'error') }
    finally { setBenchBusy(false) }
  }

  return <div className="hub-columns"><div className="card col pad">
    <div className="row" style={{ flexWrap: 'wrap' }}>
      <input className="input grow" aria-label="Cerca nel catalogo Strata" placeholder="Cerca un modello o una variante"
        value={query} onChange={(e) => setQuery(e.target.value)} />
      <button className="btn sm" onClick={() => { setIssue(''); setCatalog(null); resetPlan(); setRevision((n) => n + 1) }}>
        <RefreshCw size={14} /> Aggiorna catalogo
      </button>
    </div>
    {issue && <div role="alert" className="card pad small">{issue}</div>}
    {!catalog && !issue && <Loading text="Lettura del catalogo Strata…" />}
    {matches.length > 0 && <div className="strata-hub-list">
      {matches.map((row) => <button type="button" className={`hub-row ${selected?.id === row.id ? 'sel' : ''}`}
        key={row.id} aria-pressed={selected?.id === row.id} onClick={() => {
          if (selected?.id !== row.id) { resetPlan(); setSelection(row.id) }
        }}>
        <div className="grow">
          <div className="small" style={{ fontWeight: 600 }}>{row.family_title}</div>
          <div className="tiny muted">{row.variant} · {row.gb} GB{row.experimental ? ' · Sperimentale' : ''}</div>
        </div>
        {row.installed && <span className="badge green">Installato</span>}
      </button>)}
    </div>}
    {catalog && !matches.length && <div className="small muted">Nessuna variante corrispondente.</div>}
  </div>
    <div className="card pad col">
    {!selected && <div className="empty" style={{ border: 0 }}><HardDrive size={30} />Scegli una variante per vedere il repository e la stima su questo PC.</div>}
    {selected && <>
      <strong>{selected.family_title} · {selected.variant}</strong>
      {tier && <div className="small muted">Formato nativo .strata. {tier[0]} {tier[1]} dal produttore.</div>}
      <div className="col" style={{ gap: 6 }}>
        <div><span className={`badge ${fitColor}`}>{fitLabel}</span></div>
        <div className="small muted">{speed}{selected.context ? ` Stima a ${fmtCtx(selected.context)} token.` : ''}</div>
        {selected.weight_bytes > 0 && <div className="small">Pesi del modello · {fmtDiskGb(selected.weight_bytes)}</div>}
        {selected.ngram_bytes > 0 && <div className="small muted">
          Tabella N-gram / PLE · {fmtDiskGb(selected.ngram_bytes)} su disco, separata dai pesi.
          {selected.weights_fit === true ? ' I pesi rientrano nella capacità combinata di GPU e RAM.'
            : selected.weights_fit === false ? ' I pesi superano la capacità combinata di GPU e RAM.' : ''}
        </div>}
        {currentBenchmark?.gen > 0 ? <div className="small">
          <b>{currentBenchmark.gen.toFixed(1)} tok/s</b> misurati su questo PC
          {currentBenchmark.prefill > 0 && ` · Prefill ${currentBenchmark.prefill.toFixed(0)} tok/s`}
        </div> : <div className="tiny muted">Velocità in tok/s da misurare su questo PC.</div>}
        {canMeasure && <div><button className="btn sm" onClick={measure} disabled={benchBusy}>
          {benchBusy ? 'Misurazione…' : 'Misura velocità'}
        </button></div>}
      </div>
      {planIssue && <div role="alert" className="small">{planIssue}</div>}
      {!plan && !planIssue && <Loading text="Verifica dei file e del motore…" />}
      {plan && <>
        <div className="small muted">
          {plan.download_gb > 0 ? `File del modello da scaricare · ${plan.download_gb} GB stimati` : 'File del modello disponibili'}
        </div>
        {plan.engine_error && <div role="alert" className="small">{plan.engine_error}</div>}
        {!plan.engine_ready && !plan.engine_offer && !plan.engine_error &&
          <div className="small">Il feed di Strata non offre il motore richiesto per questo PC.</div>}
        {plan.engine_offer && <div className="small">
          {plan.engine_offer.title} · {plan.engine_offer.version} · {fmtBytes(plan.engine_offer.bytes)}
        </div>}
        <div className="row">
          {(plan.engine_ready || plan.engine_offer) && <button className="btn sm primary"
            disabled={working || Boolean(pendingUpdate) || engine.status === 'starting'} onClick={start}>
            {working || pendingUpdate ? 'Operazione in corso…' : !plan.engine_ready
              ? 'Scarica motore' : plan.download_gb > 0 ? 'Scarica modello e avvia' : 'Avvia con Strata'}
          </button>}
        </div>
      </>}
      <StrataRepository key={selected.repo || selected.id} model={selected} />
    </>}
    {engine.engine === 'strata' && engine.status !== 'idle' && <LoadProgress engine={engine} />}
    {engine.engine === 'strata' && engine.status === 'error' && <div className="card pad small" role="alert">{engine.error}</div>}
  </div></div>
}

function Hub({ initialSource }) {
  const [source, setSource] = useState(initialSource)
  return <>
    <div className="tabs" style={{ marginBottom: 14 }}>
      <button className={source === 'hf' ? 'on' : ''} onClick={() => setSource('hf')}>Hugging Face</button>
      <button className={source === 'strata' ? 'on' : ''} onClick={() => setSource('strata')}>Compatibili con Strata</button>
    </div>
    {source === 'hf' ? <HuggingFaceHub /> : <StrataHub />}
  </>
}

function Downloads() {
  const { refreshModels, toast } = useApp()
  const [items, setItems] = useState([])
  const [updating, setUpdating] = useState(null)
  useEffect(() => {
    const request = new AbortController()
    let prev = ''
    const tick = async () => {
      try {
        const d = await api.get('/api/hub/downloads', { signal: request.signal })
        if (request.signal.aborted) return
        setItems(d)
        const sig = d.filter((x) => x.status === 'done').map((x) => `${x.id}@${x.revision}`).join()
        if (sig !== prev) { prev = sig; refreshModels() }
      } catch { /* Il prossimo aggiornamento riprova. */ }
    }
    tick()
    const iv = setInterval(tick, 1000)
    return () => { request.abort(); clearInterval(iv) }
  }, [refreshModels])
  const change = async (id, action) => {
    setUpdating(id)
    try {
      const item = await api.post(`/api/hub/downloads/${id}/${action}`)
      setItems((current) => current.map((d) => d.id === id ? item : d))
    } catch (e) { toast(e.message, 'error') }
    finally { setUpdating(null) }
  }
  if (!items.length) return <div className="empty"><Download size={30} /><div>Nessun download in corso.</div></div>
  return (
    <div className="card" style={{ overflow: 'hidden' }}>
      {items.map((d) => {
        const pct = d.total ? Math.min(100, (d.done / d.total) * 100) : 0
        return (
          <div key={d.id} className="list-row" style={{ display: 'grid', gap: 8 }}>
            <div className="row">
              <div className="grow"><div style={{ fontWeight: 500 }} className="ellipsis">{d.files[0].split('/').pop()}</div>
                <div className="tiny muted">{d.repo}</div></div>
              <span className={`badge ${d.status === 'done' ? 'green' : d.status === 'error' ? 'red' : d.status === 'cancelled' ? 'outline' : 'blue'}`}>
                {{ running: 'In corso', done: 'Completato', error: 'Errore', cancelled: 'Annullato', paused: 'In pausa' }[d.status]}</span>
              {d.status === 'running' && <button className="btn sm ghost" disabled={updating === d.id} onClick={() => change(d.id, 'pause')}>
                <Pause size={14} /> Pausa
              </button>}
              {['paused', 'cancelled', 'error'].includes(d.status) && <button className="btn sm" disabled={updating === d.id}
                onClick={() => change(d.id, 'resume')}>
                <Play size={14} /> {d.status === 'error' ? 'Riprova' : 'Riprendi'}
              </button>}
            </div>
            <div className="progress"><i style={{ width: `${pct}%` }} /></div>
            <div className="tiny muted row"><span>{fmtBytes(d.done)} / {fmtBytes(d.total)}</span>
              {d.status === 'running' && d.speed > 0 && <span>· {fmtBytes(d.speed)}/s · {Math.round((d.total - d.done) / d.speed / 60)} min</span>}
              {d.error && <span style={{ color: 'var(--danger)' }}>{d.error}</span>}</div>
          </div>
        )
      })}
    </div>
  )
}

export default function ModelsPage() {
  const { models, refreshModels, route } = useApp()
  const [tab, setTab] = useState(route.id === 'strata' ? 'hub' : 'local')
  return (
    <div className="page"><div className="page-inner">
      <div className="page-h1">Modelli</div>
      <p className="page-sub">I tuoi GGUF locali (inclusi quelli di Unsloth Studio e della cache di Hugging Face) e l'hub per scaricarne di nuovi.</p>
      <div className="row" style={{ marginBottom: 18, flexWrap: 'wrap' }}>
        <div className="tabs grow models-page-tabs">
          <button className={tab === 'local' ? 'on' : ''} onClick={() => setTab('local')}><HardDrive size={15} /> I miei modelli <span className="badge">{models.length}</span></button>
          <button className={tab === 'compare' ? 'on' : ''} onClick={() => setTab('compare')}><Gauge size={15} /> Confronta</button>
          <button className={tab === 'hub' ? 'on' : ''} onClick={() => setTab('hub')}><Search size={15} /> Esplora l'hub</button>
          <button className={tab === 'dl' ? 'on' : ''} onClick={() => setTab('dl')}><Download size={15} /> Download</button>
        </div>
        {tab === 'local' && <button className="btn sm ghost" aria-label="Aggiorna catalogo locale"
          onClick={refreshModels}><RefreshCw size={14} /> Aggiorna</button>}
      </div>
      {tab === 'local' && <LocalModels setTab={setTab} />}
      {tab === 'compare' && <ModelComparison />}
      {tab === 'hub' && <Hub initialSource={route.id === 'strata' ? 'strata' : 'hf'} />}
      {tab === 'dl' && <Downloads />}
    </div></div>
  )
}
