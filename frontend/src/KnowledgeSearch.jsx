import { useEffect, useRef, useState } from 'react'
import { LoaderCircle, Search } from 'lucide-react'
import { api } from './api'
import { originalDocumentUrl, sourceLocation } from './chatSources'
import DocumentMedia from './DocumentMedia'
import { useApp } from './store'

const reasons = {
  missing_model: 'EmbeddingGemma 2 non è installato.',
  missing_engine: 'llama.cpp non è disponibile.',
  missing_projector: 'Per cercare con un file di riferimento serve il proiettore multimodale di EmbeddingGemma 2.',
  empty_index: 'Non ci sono ancora estratti indicizzati per questo filtro.',
  encoder_unavailable: 'L’encoder locale è temporaneamente indisponibile.',
  unsupported_image: 'L’encoder locale non ha accettato questa immagine.',
  unsupported_clip: 'L’encoder locale non ha accettato questa clip.',
}
const methods = {
  lexical: 'Ricerca per parole',
  hybrid: 'Ricerca ibrida · parole e significato',
  image: 'Ricerca per somiglianza con l’immagine',
  audio: 'Ricerca per somiglianza con l’audio',
  video: 'Ricerca per somiglianza con il video',
}
const filters = { all: 'Tutti i contenuti', text: 'Documenti di testo', image: 'Immagini', audio: 'Audio', video: 'Video' }
const tracks = { audio: 'File audio', visual: 'Immagini del video', soundtrack: 'Audio del video' }

function clipTime(milliseconds) {
  const minutes = Math.floor(milliseconds / 60000)
  const seconds = new Intl.NumberFormat('it', { minimumIntegerDigits: 2, maximumFractionDigits: 3 })
    .format((milliseconds % 60000) / 1000)
  return `${minutes}:${seconds}`
}

function indexLabel(status) {
  if (!status.available) return reasons[status.reason] || 'La ricerca per parole è disponibile.'
  if (status.retrying) return 'Encoder in attesa di riprovare. La ricerca per parole è disponibile.'
  if (status.probing || status.indexed + status.skipped < status.total) {
    return `Indice semantico in aggiornamento · ${status.indexed} di ${status.total}`
  }
  const media = status.clips ? 'testo, immagini, audio e video' : status.images ? 'testo e immagini' : 'testo'
  return `EmbeddingGemma 2 configurato · ${media}${status.skipped ? ` · ${status.skipped} estratti da verificare` : ''}`
}

export default function KnowledgeSearch() {
  const { toast } = useApp()
  const [query, setQuery] = useState('')
  const [reference, setReference] = useState(null)
  const [method, setMethod] = useState('hybrid')
  const [media, setMedia] = useState('all')
  const [report, setReport] = useState(null)
  const [status, setStatus] = useState(null)
  const [searching, setSearching] = useState(false)
  const [start, setStart] = useState('0')
  const [duration, setDuration] = useState('8')
  const [track, setTrack] = useState('visual')
  const [previewUrl, setPreviewUrl] = useState('')
  const [previewReady, setPreviewReady] = useState(false)
  const previewRef = useRef(null)
  const clipMode = method === 'clip'

  useEffect(() => {
    const request = new AbortController()
    let timer
    async function refresh() {
      try {
        const next = await api.get('/api/documents/semantic', { signal: request.signal })
        if (!request.signal.aborted) setStatus(next)
      } catch {
        if (!request.signal.aborted) setStatus(null)
      }
      if (!request.signal.aborted) timer = setTimeout(refresh, 4000)
    }
    refresh()
    return () => { request.abort(); clearTimeout(timer) }
  }, [])

  useEffect(() => {
    if (!clipMode || !reference) return
    const url = URL.createObjectURL(reference)
    setPreviewUrl(url)
    return () => URL.revokeObjectURL(url)
  }, [clipMode, reference])

  const imageMode = method === 'image'
  const fileMode = imageMode || clipMode
  const isVideo = /\.(mp4|webm)$/i.test(reference?.name || '')
  const maxDuration = isVideo && track === 'visual' ? 12 : 20
  const validInterval = start !== '' && Number(start) >= 0 && Number(start) < 21600 &&
    Number(duration) >= 1 && Number(duration) <= maxDuration
  const readyToSearch = fileMode ? !!reference && (!clipMode || validInterval) : !!query.trim()

  const changeReference = (file) => {
    setReference(file)
    setStart('0')
    setDuration('8')
    setTrack('visual')
    setPreviewUrl('')
    setPreviewReady(false)
    setReport(null)
  }

  const search = async (event) => {
    event.preventDefault()
    if (!readyToSearch || searching) return
    setSearching(true)
    setReport(null)
    try {
      if (fileMode) {
        const data = new FormData()
        data.append('file', reference)
        const params = new URLSearchParams({ media })
        if (clipMode) {
          params.set('start_ms', String(Math.round(Number(start) * 1000)))
          params.set('duration_ms', String(Math.round(Number(duration) * 1000)))
          params.set('track', isVideo ? track : 'visual')
        }
        setReport(await api.form(`/api/documents/search/${clipMode ? 'clip' : 'image'}?${params}`, data))
      } else {
        const params = new URLSearchParams({ q: query.trim(), mode: method, media, report: 'true' })
        setReport(await api.get(`/api/documents/search?${params}`))
      }
    } catch (error) { toast(error.message, 'error') }
    finally { setSearching(false) }
  }

  return <>
    <div className="section-title"><Search size={15} /> Cerca nella raccolta</div>
    <form className="col knowledge-search" onSubmit={search}>
      <div className="knowledge-search-options">
        <label className="col small">Metodo
          <select className="select" value={method} disabled={searching} onChange={(event) => {
            setMethod(event.target.value)
            changeReference(null)
          }}>
            <option value="hybrid">Parole e significato</option>
            <option value="lexical">Solo parole</option>
            <option value="image">Immagine di riferimento</option>
            <option value="clip">Clip audio o video di riferimento</option>
          </select>
        </label>
        <label className="col small">Tipo di contenuto
          <select className="select" value={media} disabled={searching} onChange={(event) => {
            setMedia(event.target.value)
            setReport(null)
          }}>
            {Object.entries(filters).map(([id, label]) => <option value={id} key={id}>{label}</option>)}
          </select>
        </label>
      </div>
      {clipMode && <div className="col knowledge-clip-reference">
        <label className="col small">File audio o video di riferimento (fino a 64 MiB)
          <input className="input knowledge-file" type="file" accept=".wav,.mp3,.flac,.m4a,.ogg,.mp4,.webm"
            disabled={searching} onChange={(event) => changeReference(event.target.files?.[0] || null)} />
        </label>
        {reference && <>
          {previewUrl && (isVideo
            ? <video key={previewUrl} ref={previewRef} src={previewUrl} controls preload="metadata"
              onLoadedMetadata={() => setPreviewReady(true)} onError={() => setPreviewReady(false)} />
            : <audio key={previewUrl} ref={previewRef} src={previewUrl} controls preload="metadata"
              onLoadedMetadata={() => setPreviewReady(true)} onError={() => setPreviewReady(false)} />)}
          {isVideo && <label className="col small">Traccia di riferimento
            <select className="select" value={track} disabled={searching} onChange={(event) => {
              const nextTrack = event.target.value
              setTrack(nextTrack)
              if (nextTrack === 'visual' && Number(duration) > 12) setDuration('12')
              setReport(null)
            }}>
              <option value="visual">{tracks.visual}</option>
              <option value="soundtrack">{tracks.soundtrack}</option>
            </select>
          </label>}
          <div className="knowledge-search-options">
            <label className="col small">Inizio (secondi)
              <input className="input" type="number" min="0" max="21599.999" step="0.001" value={start}
                disabled={searching} onChange={(event) => { setStart(event.target.value); setReport(null) }} />
            </label>
            <label className="col small">Durata (1–{maxDuration} secondi)
              <input className="input" type="number" min="1" max={maxDuration} step="0.001" value={duration}
                disabled={searching} onChange={(event) => { setDuration(event.target.value); setReport(null) }} />
            </label>
          </div>
          {previewReady && <button type="button" className="btn ghost sm knowledge-clip-position" disabled={searching}
            onClick={() => {
              const player = previewRef.current
              if (!player || !Number.isFinite(player.currentTime)) return
              const position = Math.min(player.currentTime, player.duration - 0.001)
              setStart(String(Number(Math.max(0, position).toFixed(3))))
              setReport(null)
            }}>
            Usa la posizione del player come inizio
          </button>}
        </>}
      </div>}
      <div className="row knowledge-search-query">
        {imageMode ? <label className="grow col small">
          Immagine di riferimento
          <input className="input knowledge-file" type="file" accept=".png,.jpg,.jpeg,.webp" disabled={searching}
            onChange={(event) => changeReference(event.target.files?.[0] || null)} />
        </label> : !clipMode && <input className="input grow" type="search" aria-label="Cerca nella raccolta" value={query} disabled={searching}
          placeholder="Cosa vuoi trovare nella raccolta?" onChange={(event) => setQuery(event.target.value)} />}
        <button type="submit" className="btn" disabled={searching || !readyToSearch}>
          {searching && <LoaderCircle size={14} className="spin" />} Cerca
        </button>
      </div>
    </form>
    {status && <div className="tiny muted knowledge-search-index" role="status">{indexLabel(status)}</div>}
    {status?.model_file && <details className="tiny knowledge-search-index">
      <summary>Encoder e indice</summary>
      <dl className="knowledge-encoder-details">
        <div><dt>Modello</dt><dd>{status.model_file}</dd></div>
        {status.projector_file && <div><dt>Proiettore</dt><dd>{status.projector_file}</dd></div>}
        <div><dt>Dimensioni del vettore</dt><dd>{status.dimensions}</dd></div>
      </dl>
    </details>}
    {report && <div className="col knowledge-search-results" role="region" aria-label="Risultati della ricerca">
      <div className="small" role="status">{methods[report.method]}
        {reasons[report.semantic] && <span className="muted"> · {reasons[report.semantic]}</span>}
      </div>
      {report.query_clip && <div className="tiny muted">
        {tracks[report.query_clip.track]} · {clipTime(report.query_clip.start_ms)}–{clipTime(report.query_clip.end_ms)}
      </div>}
      {report.hits.length === 0 && <div className="small muted">Nessun risultato.</div>}
      {report.hits.map((hit) => <div key={`${hit.doc_id}-${hit.ordinal}`} className="card pad small">
        <div className="row knowledge-search-hit"><strong className="grow">{hit.name}</strong>
          <span className="badge outline">{sourceLocation(hit)}</span>
          {hit.similarity != null && <span className="badge outline">
            {report.method === 'hybrid' ? hit.score === 0 ? 'Per significato' : 'Parole e significato' : 'Per somiglianza'}
          </span>}
        </div>
        {hit.media_type ? <DocumentMedia source={hit} /> : <div className="muted knowledge-excerpt">{hit.text}</div>}
        {hit.has_original && !hit.media_type?.startsWith('image/') && <a className="btn ghost sm"
          href={originalDocumentUrl(hit.doc_id, { page: hit.page, startMs: hit.start_ms, endMs: hit.end_ms })}
          target="_blank" rel="noopener noreferrer">
          {hit.page ? `Apri pagina ${hit.page}` : hit.start_ms == null ? 'Apri originale' : 'Apri al punto'}
        </a>}
      </div>)}
    </div>}
  </>
}
