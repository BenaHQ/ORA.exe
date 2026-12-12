import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { LoaderCircle, Minimize2, RotateCcw, X } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import { api } from './api'
import { useApp } from './store'
import { Meter, Modal, uiZoom } from './ui'
import { engineLabel, isChatModel, localSelection, localValue } from './localModels'
import { apiSelection } from './endpoints'
import { contextInput, formatContextNumber } from './contextUsage'

const COMPONENTS = {
  instructions: 'Istruzioni',
  history: 'Cronologia e richiesta',
  summary: 'Riassunto',
  memory: 'Memoria richiamata',
  attachments: 'Estratti recuperati dagli allegati',
  tools: 'Definizioni degli strumenti',
  tool_results: 'Risultati degli strumenti',
}

function ContextUsage({ context, selectedModel }) {
  const input = contextInput(context)
  const measured = context?.inputTokens != null
  const limit = context?.limit
  return <section className="card pad col context-usage" aria-label="Utilizzo del contesto">
    <div className="row context-usage-heading">
      <strong className="grow">{context?.pending ? 'Richiesta in corso' : 'Ultima richiesta al modello'}</strong>
      {context?.round > 1 && <span className="tiny muted">Passaggio {context.round}</span>}
    </div>
    {context?.model && <div className="small muted">{context.model}</div>}
    {context?.previous_model && <div className="small">Contesto ripreso da <strong>{context.previous_model}</strong></div>}
    {context?.history_tool_references > 0 && <div className="tiny muted">
      {context.history_tool_references === 1 ? '1 risultato precedente incluso come riferimento'
        : `${formatContextNumber(context.history_tool_references)} risultati precedenti inclusi come riferimenti`}
    </div>}
    {context?.cli ? <>
      {context.handoff_chars != null && <div className="small">{formatContextNumber(context.handoff_chars)} caratteri preparati da Lumen
        {' · '}{context.session_reused ? 'Sessione ripresa' : 'Nuova sessione'}</div>}
      <div className="tiny muted">La finestra e il conteggio dei token sono gestiti dalla CLI.</div>
    </> : input != null ? <>
      <div className="row context-usage-heading">
        <div className="grow small"><strong>{formatContextNumber(input)} token in ingresso</strong>{limit ? ` su ${formatContextNumber(limit)}` : ''}</div>
        <span className="tiny muted">{measured ? 'Conteggio del modello' : 'Stima Lumen'}</span>
      </div>
      {limit > 0 && <Meter value={input} max={limit} />}
      {context.outputTokens != null && <div className="tiny muted">{formatContextNumber(context.outputTokens)} token in uscita</div>}
    </> : <div className="small muted">Dati di utilizzo ancora non disponibili.</div>}
    {context?.parts && <details className="context-parts">
      <summary>Stima per componente</summary>
      <dl>
        {Object.entries(COMPONENTS).filter(([key]) => context.parts[key] > 0).map(([key, label]) => (
          <div className="row" key={key}><dt className="grow">{label}</dt><dd>{formatContextNumber(context.parts[key])}</dd></div>
        ))}
        <div className="row context-parts-total"><dt className="grow">Totale stimato in ingresso</dt><dd>{formatContextNumber(context.estimated_input)}</dd></div>
      </dl>
    </details>}
    {selectedModel && <div className="small context-selected-model">
      <strong>Modello selezionato</strong>
      <div className="muted">{selectedModel.name} · finestra di {formatContextNumber(selectedModel.limit)} token</div>
    </div>}
  </section>
}

/** Scheda ancorata sopra il pulsante del contesto: si chiude con Esc o cliccando fuori. */
function AnchoredSheet({ anchor, title, footer, onClose, children }) {
  const ref = useRef(null)
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') onClose() }
    const h = (e) => {
      if (ref.current?.contains(e.target) || e.target.closest?.('.ctx-mini')) return
      onClose()
    }
    window.addEventListener('keydown', k)
    document.addEventListener('mousedown', h)
    return () => { window.removeEventListener('keydown', k); document.removeEventListener('mousedown', h) }
  }, [onClose])
  const z = uiZoom()
  const vw = window.innerWidth / z, vh = window.innerHeight / z, top = anchor.top / z
  const width = Math.min(460, vw - 24)
  const left = Math.max(12, Math.min(anchor.right / z - width, vw - width - 12))
  const bottom = vh - top + 8
  return createPortal(
    <div ref={ref} className="ctx-sheet" role="dialog" aria-label={title}
      style={{ left, bottom, width, maxHeight: Math.max(240, top - 24) }}>
      <div className="ctx-sheet-head">
        <strong className="grow">{title}</strong>
        <button className="icon-btn" aria-label="Chiudi" onClick={onClose}><X size={15} /></button>
      </div>
      <div className="ctx-sheet-body">{children}</div>
      {footer && <div className="ctx-sheet-foot">{footer}</div>}
    </div>, document.body)
}

export default function ChatContextDialog({ chat, messages, context, running, anchor, onClose, onChanged }) {
  const { engine, endpoints, models, strataModels, extensaModels, options, toast } = useApp()
  const current = options.model || 'local'
  const active = ['ready', 'starting'].includes(engine.status)
    ? localValue(engine.engine, engine.model_id) : ''
  const [selected, setSelected] = useState(current === 'local' ? active : current.startsWith('cli:') ? '' : current)
  const [working, setWorking] = useState('')
  const [error, setError] = useState('')
  const local = new Map()
  if (active && engine.model_name) local.set(active, `${engine.model_name} · ${engineLabel(engine.engine)}`)
  for (const model of models) {
    if (isChatModel(model)) local.set(localValue('llamacpp', model.id), `${model.name} · llama.cpp`)
  }
  for (const model of strataModels) local.set(localValue('strata', model.id), `${model.name} · Strata`)
  for (const model of extensaModels) local.set(localValue('extensa', model.id), `${model.name} · Extensa`)
  const pinned = localSelection(current)
  if (pinned && !local.has(current)) {
    const model = models.find((item) => item.id === pinned.modelId)
    if (model) local.set(current, `${model.name} · ${engineLabel(pinned.engine)}`)
  }
  const external = endpoints.flatMap((endpoint) => endpoint.models.map((model) => ({
    value: `api:${endpoint.id}:${model}`, label: `${endpoint.name} · ${model}`, endpoint: endpoint.name,
  })))
  const destination = external.find((m) => m.value === selected)
  const currentSelection = current === 'local' ? active || current : current
  const currentRemote = apiSelection(current, endpoints)
  const activeLimit = currentSelection === active ? engine.n_ctx : null
  const selectedLimit = currentRemote?.capabilities?.context_tokens || activeLimit
  const selectedLabel = external.find((item) => item.value === current)?.label || local.get(currentSelection) || engine.model_name || currentSelection
  const selectedModel = selectedLimit > 0 && (context?.selection !== currentSelection || context?.limit !== selectedLimit) ? {
    limit: selectedLimit, name: selectedLabel,
  } : null
  const compacted = messages.filter((m) => m.compacted).length
  const disabled = Boolean(running || working)

  const change = async (action) => {
    setWorking(action)
    setError('')
    try {
      const path = `/api/chats/${chat.id}/compact`
      if (action === 'expand') {
        await api.del(path)
        toast('Contesto integrale ripristinato')
      } else {
        const result = await api.post(path, { model: selected })
        toast(result.summary ? 'Conversazione compattata' : 'Niente da compattare')
      }
      onChanged()
    } catch (e) { setError(e.message) }
    finally { setWorking('') }
  }
  const close = () => { if (!working) onClose() }
  const Shell = anchor ? AnchoredSheet : Modal
  return (
    <Shell title="Gestisci contesto" width={640} className="modal-fixed-actions" anchor={anchor} onClose={close}
      footer={<><button className="btn" disabled={Boolean(working)} onClick={close}>Chiudi</button>
        <button className="btn primary" disabled={disabled || !(local.has(selected) || destination)}
          onClick={() => change('compact')}>
          {working === 'compact' ? <LoaderCircle size={15} className="spin" /> : <Minimize2 size={15} />}
          {working === 'compact' ? 'Compattazione…' : 'Compatta'}
        </button></>}>
      <ContextUsage context={context} selectedModel={selectedModel} />
      <label className="col">Modello per la compattazione
        <select className="select" value={selected} onChange={(e) => setSelected(e.target.value)} disabled={disabled}>
          <option value="">Scegli un modello</option>
          {local.size > 0 && <optgroup label="Modelli locali">
            {[...local].map(([value, name]) => <option value={value} key={value}>{name}</option>)}
          </optgroup>}
          {external.length > 0 && <optgroup label="Connessioni API">
            {external.map((m) => <option value={m.value} key={m.value}>{m.label}</option>)}
          </optgroup>}
        </select>
      </label>
      {destination && <div className="small muted">La cronologia da compattare sarà inviata a {destination.endpoint}.</div>}
      {running && <div className="small muted">Attendi la fine del turno per modificare il contesto.</div>}
      <div className="col">
        <div className="row"><strong className="grow">Riassunto in uso</strong>
          {compacted > 0 && <span className="tiny muted">{compacted} messaggi compattati</span>}
        </div>
        {chat.summary ? <div className="card pad small context-summary">
          <ReactMarkdown allowedElements={['p', 'ul', 'ol', 'li', 'strong', 'em', 'code', 'pre', 'blockquote', 'h2', 'h3', 'h4']}
            unwrapDisallowed>{chat.summary}</ReactMarkdown>
        </div>
          : <p className="small muted">Il contesto contiene la cronologia integrale.</p>}
      </div>
      {(chat.summary || compacted > 0) && <div className="col">
        <div><button className="btn sm" disabled={disabled} onClick={() => change('expand')}>
          <RotateCcw size={14} /> {working === 'expand' ? 'Ripristino…' : 'Ripristina contesto integrale'}
        </button></div>
        <span className="tiny muted">La soglia in Impostazioni continua a valere per la compattazione automatica.</span>
      </div>}
      {error && <div role="alert" className="small">{error}</div>}
    </Shell>
  )
}
