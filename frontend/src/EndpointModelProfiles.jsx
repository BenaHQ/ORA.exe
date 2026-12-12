import { modelOverrides } from './endpoints'
import { ollamaThinkingLabel } from './effort'

const yesNo = (value) => value ? 'Sì' : 'No'
const tokens = (value) => value ? value.toLocaleString('it-IT') : 'predefinito'

function BooleanOverride({ label, value, inherited, onChange }) {
  return <label className="col">{label}
    <select className="select" value={value == null ? '' : String(value)}
      onChange={(e) => onChange(e.target.value === '' ? null : e.target.value === 'true')}>
      <option value="">Come la connessione ({yesNo(inherited)})</option>
      <option value="true">Sì</option>
      <option value="false">No</option>
    </select>
  </label>
}

export function catalogDescription(profile) {
  const parts = []
  if (profile?.context_tokens) parts.push(`${tokens(profile.context_tokens)} token di contesto`)
  if (profile?.max_output_tokens) parts.push(`${tokens(profile.max_output_tokens)} token in uscita`)
  if (typeof profile?.vision === 'boolean') parts.push(profile.vision ? 'immagini' : 'senza immagini')
  if (typeof profile?.tools === 'boolean') parts.push(profile.tools ? 'strumenti' : 'senza strumenti')
  if (profile?.thinking_values?.length) parts.push(`ragionamento · ${profile.thinking_values.map(ollamaThinkingLabel).join(', ')}`)
  return parts.join(' · ')
}

export default function EndpointModelProfiles({ models, selected, onSelect, endpoint, catalogModel, onChange }) {
  if (!selected) return null
  const overrides = modelOverrides(endpoint, selected) || {}
  const hasProfile = Object.values(overrides).some((value) => value != null)
  const source = catalogModel?.profile
  const catalogAvailable = source && Object.values(source).some((value) => value != null)
  const catalogChanged = catalogAvailable && Object.entries(source).some(([key, value]) => value != null
    && (Array.isArray(value) ? JSON.stringify(overrides[key]) !== JSON.stringify(value) : overrides[key] !== value))
  return <fieldset className="card pad col api-model-profiles">
    <legend>Impostazioni per modello</legend>
    <label className="col">Modello da configurare
      <select className="select" value={selected} onChange={(e) => onSelect(e.target.value)}>
        {models.map((model) => <option value={model} key={model}>{model}</option>)}
      </select>
    </label>
    {catalogAvailable && <div className="col">
      {catalogDescription(source) && <div className="tiny muted">Catalogo · {catalogDescription(source)}</div>}
      <div><button type="button" className="btn sm" disabled={!catalogChanged}
        onClick={() => onChange(source)}>Applica dati del catalogo</button></div>
    </div>}
    <div className="api-profile-fields">
      <label className="col">Finestra di contesto del modello
        <input className="input" type="number" min={0} max={10000000} value={overrides.context_tokens ?? ''}
          placeholder={`Eredita · ${tokens(endpoint.context_tokens)}`}
          onChange={(e) => onChange({ context_tokens: e.target.value === '' ? null : Number(e.target.value) })} />
      </label>
      <label className="col">Budget di generazione del modello
        <input className="input" type="number" min={0} max={1000000} value={overrides.max_output_tokens ?? ''}
          placeholder={`Eredita · ${tokens(endpoint.max_output_tokens)}`}
          onChange={(e) => onChange({ max_output_tokens: e.target.value === '' ? null : Number(e.target.value) })} />
      </label>
      <BooleanOverride label="Chiamate agli strumenti del modello" value={overrides.tools} inherited={endpoint.tools}
        onChange={(tools) => onChange({ tools })} />
      <BooleanOverride label="Input immagini del modello" value={overrides.vision} inherited={endpoint.vision}
        onChange={(vision) => onChange({ vision })} />
      {endpoint.protocol === 'openai' && <BooleanOverride label="Statistiche token del modello" value={overrides.include_usage}
        inherited={endpoint.include_usage} onChange={(include_usage) => onChange({ include_usage })} />}
    </div>
    {endpoint.protocol === 'ollama' && overrides.thinking_values?.length > 0 && <span className="tiny muted">
      Livelli di ragionamento in chat · {overrides.thinking_values.map(ollamaThinkingLabel).join(', ')}
    </span>}
    <span className="tiny muted">Un campo numerico vuoto eredita la connessione. Zero usa il comportamento predefinito.</span>
    {hasProfile && <div><button type="button" className="btn sm ghost" onClick={() => onChange(null)}>Usa predefiniti</button></div>}
  </fieldset>
}
