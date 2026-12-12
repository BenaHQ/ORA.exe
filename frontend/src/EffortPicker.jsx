import { useState } from 'react'
import { Brain, Check, ChevronDown } from 'lucide-react'
import { useApp } from './store'
import { Popover } from './ui'
import { cliChoice, cliEffortItems, cliProvider, localEffort, resolveEffort, localEffortItems, ollamaThinkingLabel } from './effort'
import { findLocalModel, localSelection, localValue } from './localModels'
import { apiSelection } from './endpoints'

const QWEN4_STRATA_REASONING = { efforts: ['low', 'high', 'xhigh'], default: 'high', can_off: true }

/** Chip del composer per scegliere quanto ragiona il modello (locale o cloud). */
export default function EffortPicker() {
  const app = useApp()
  const { options, setOptions, engine, models, providers, endpoints } = app
  const [open, setOpen] = useState(false)
  const provider = cliProvider(options, providers)
  const remote = apiSelection(options.model, endpoints)

  let items, value, pick, title, source
  if (provider) {
    const choice = cliChoice(options, provider)
    if (!choice.entry?.efforts?.length) return null
    items = cliEffortItems(choice.entry)
    value = resolveEffort(items, choice.effort, choice.entry.default_effort)
    title = `${provider.name} · ${choice.entry.label}`
    pick = (effort) => setOptions((o) => ({
      ...o, cli: { ...(o.cli || {}), [provider.id]: { ...((o.cli || {})[provider.id] || {}), model: choice.model, effort } },
    }))
  } else if (remote) {
    const values = remote.endpoint?.protocol === 'ollama' && remote.capabilities?.thinking_values
    if (!values?.length) return null
    items = [...values].sort((a, b) => (b === false) - (a === false)).map((think) => ({
      value: `ollama:${JSON.stringify(think)}`, label: ollamaThinkingLabel(think),
    }))
    value = resolveEffort(items, options.effort, 'ollama:true')
    title = remote.modelId
    source = 'Livelli dichiarati dal modello in Ollama.'
    pick = (effort) => setOptions({ effort, thinking: effort !== 'ollama:false' })
  } else {
    const selection = localSelection(options.model)
    if (!selection && engine.status === 'idle') return null
    const engineId = selection?.engine || engine.engine
    const modelId = selection?.modelId || engine.model_id
    const model = findLocalModel(app, { engine: engineId, modelId }) ?? models.find((m) => m.id === modelId)
    const current = !selection || localValue(engine.engine, engine.model_id) === options.model
    const family = model?.family ?? (current ? engine.catalog?.[0] : null)
    const strataCaps = engineId === 'strata' && family === 'qwen4-35b-a3b' ? QWEN4_STRATA_REASONING : null
    const caps = strataCaps ?? (current ? engine.reasoning : null) ?? model?.meta?.reasoning ?? null
    items = localEffortItems(caps)
    const cur = localEffort(options)
    // vale l'ultima scelta; se questo modello non la accetta, il suo livello predefinito
    value = resolveEffort(items, cur, caps?.default)
    title = model?.name || (current ? engine.model_name : null) || 'Modello locale'
    source = strataCaps ? 'Livelli supportati da Strata per questo modello.'
      : engineId === 'extensa' ? 'Livelli supportati da Extensa.' : 'Livelli letti dal chat template del modello.'
    pick = (effort) => setOptions({ effort, thinking: effort !== 'off' })
  }

  return (
    <div style={{ position: 'relative' }}>
      <button className={`chip ${value !== 'off' && value !== 'ollama:false' ? 'on' : ''}`} title="Livello di ragionamento" onClick={() => setOpen(!open)}>
        <Brain size={14} /> {items.find((item) => item.value === value)?.label || 'Ragionamento'} <ChevronDown size={12} />
      </button>
      <Popover open={open} onClose={() => setOpen(false)} style={{ bottom: 40, left: 0, width: 240, padding: 6 }}>
        <div className="menu-head ellipsis" title={title}>Ragionamento · {title}</div>
        {items.map((i) => (
          <div key={i.value} className="menu-item" style={{ cursor: 'pointer' }} onClick={() => { pick(i.value); setOpen(false) }}>
            <span className="grow">{i.label}</span>
            {i.value === value && <Check size={14} className="muted" />}
          </div>
        ))}
        {source && <div className="tiny faint" style={{ padding: '6px 10px 4px' }}>{source}</div>}
      </Popover>
    </div>
  )
}
