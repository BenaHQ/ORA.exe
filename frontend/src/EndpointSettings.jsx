import { useId, useState } from 'react'
import { Plug, Plus, Search, Trash2 } from 'lucide-react'
import { api } from './api'
import { Modal } from './ui'
import { useApp } from './store'
import { modelOverrides } from './endpoints'
import EndpointModelProfiles, { catalogDescription } from './EndpointModelProfiles'

const EMPTY = {
  name: '', base_url: '', key_env: '', models: [], context_tokens: 0,
  protocol: 'openai', max_output_tokens: 0, tools: true, vision: false, include_usage: false,
  model_overrides: {}, output_token_parameter: 'max_tokens',
}

const PROTOCOLS = {
  openai: { label: 'Compatibile con OpenAI', url: '', key: '', placeholder: 'http://127.0.0.1:1234/v1' },
  anthropic: { label: 'Anthropic Messages', url: 'https://api.anthropic.com/v1', key: 'ANTHROPIC_API_KEY' },
  gemini: { label: 'Gemini GenerateContent', url: 'https://generativelanguage.googleapis.com/v1beta', key: 'GEMINI_API_KEY' },
  ollama: { label: 'Ollama', url: 'http://127.0.0.1:11434', key: '' },
}

function EndpointForm({ entry, onClose, onSave }) {
  const id = useId()
  const { id: endpointId, ...initial } = entry || EMPTY
  const [draft, setDraft] = useState({ ...EMPTY, ...initial })
  const [ids, setIds] = useState(initial.models.join('\n'))
  const [found, setFound] = useState(null)
  const [query, setQuery] = useState('')
  const [profileModel, setProfileModel] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const update = (key, value) => setDraft((d) => ({ ...d, [key]: value }))
  const modelIds = [...new Set(ids.split(/\r?\n/).map((m) => m.trim()).filter(Boolean))]
  const activeModel = modelIds.includes(profileModel) ? profileModel : modelIds[0]
  const config = { ...draft, models: modelIds, model_overrides: Object.fromEntries(
    Object.entries(draft.model_overrides).filter(([model]) => modelIds.includes(model)),
  ) }
  const term = query.trim().toLocaleLowerCase()
  const matches = found?.filter((item) => !term || item.id.toLocaleLowerCase().includes(term) || item.label?.toLocaleLowerCase().includes(term))
  const updateProfile = (patch, modelId = activeModel) => setDraft((d) => {
    const body = Object.fromEntries(Object.entries(d.model_overrides).filter(([id]) => id !== modelId))
    const current = modelOverrides(d, modelId)
    if (patch != null) {
      const profile = Object.fromEntries(Object.entries({ ...current, ...patch }).filter(([, value]) => value != null))
      if (Object.keys(profile).length) return { ...d, model_overrides: { ...body, [modelId]: profile } }
    }
    return { ...d, model_overrides: body }
  })
  const ready = Boolean(draft.name.trim() && draft.base_url.trim())
  const preset = PROTOCOLS[draft.protocol]

  const submit = async (e) => {
    e.preventDefault()
    setBusy('save'); setError('')
    try {
      const saved = endpointId
        ? await api.put(`/api/endpoints/${endpointId}`, config)
        : await api.post('/api/endpoints', config)
      onSave(saved)
    } catch (e) { setError(e.message) }
    finally { setBusy('') }
  }
  const discover = async () => {
    setBusy('discover'); setError(''); setFound(null); setQuery('')
    try {
      const result = await api.post('/api/endpoints/discover?details=true', { ...config, models: [], model_overrides: {} })
      setFound(result.catalog || result.models.map((id) => ({ id })))
    }
    catch (e) { setError(e.message) }
    finally { setBusy('') }
  }
  const connectionField = (key, value) => {
    update(key, value)
    setFound(null)
  }
  const chooseProtocol = (protocol) => {
    const next = PROTOCOLS[protocol]
    setDraft((d) => ({
      ...d, protocol, key_env: next.key, base_url: next.url, max_output_tokens: 0, output_token_parameter: 'max_tokens',
      name: d.name || (protocol === 'ollama' ? next.label : ''),
    }))
    setFound(null)
    setError('')
  }

  return (
    <Modal title={endpointId ? 'Modifica connessione API' : 'Aggiungi connessione API'}
      onClose={() => { if (!busy) onClose() }} width={670} className="modal-fixed-actions"
      footer={<>
        <button type="button" className="btn" onClick={onClose} disabled={Boolean(busy)}>Annulla</button>
        <button type="submit" form={id} className="btn primary" disabled={!ready || !modelIds.length || Boolean(busy)}>
          {busy === 'save' ? 'Salvataggio…' : 'Salva connessione'}
        </button>
      </>}>
      <form id={id} className="grid" style={{ gap: 14 }} onSubmit={submit}>
        <label className="col">Tipo di API
          <select className="input" value={draft.protocol} onChange={(e) => chooseProtocol(e.target.value)}>
            {Object.entries(PROTOCOLS).map(([key, p]) => <option key={key} value={key}>{p.label}</option>)}
          </select>
        </label>
        <label className="col">Nome della connessione
          <input className="input" required maxLength={80} value={draft.name} onChange={(e) => update('name', e.target.value)} />
        </label>
        <label className="col">URL di base
          <input className="input mono" type="url" required value={draft.base_url}
            placeholder={preset.placeholder || preset.url} onChange={(e) => connectionField('base_url', e.target.value)} />
        </label>
        <label className="col">Variabile d’ambiente della chiave
          <input className="input mono" value={draft.key_env} placeholder={preset.key || 'OPENAI_API_KEY'}
            onChange={(e) => connectionField('key_env', e.target.value)} />
          <span className="tiny muted">Inserisci il nome della variabile disponibile a Lumen. Lascia vuoto per un server senza autenticazione.</span>
        </label>
        <label className="col">ID dei modelli, uno per riga
          <textarea className="textarea mono" rows={3} value={ids} onChange={(e) => setIds(e.target.value)} />
        </label>
        <div>
          <button type="button" className="btn sm" onClick={discover} disabled={!ready || Boolean(busy)}>
            <Search size={14} /> {busy === 'discover' ? 'Ricerca…' : 'Cerca modelli sul server'}
          </button>
          {found?.length === 0 && <p className="small muted">Il server ha restituito un catalogo vuoto.</p>}
          {found?.length > 0 && <div className="col api-catalog">
            <input className="input" aria-label="Filtra catalogo modelli" placeholder="Filtra per nome o ID"
              value={query} onChange={(e) => setQuery(e.target.value)} />
            {matches.length === 0 && <span className="small muted">Nessun modello corrispondente.</span>}
            <div className="api-catalog-list">
              {matches.slice(0, 40).map((m) => {
                const exists = modelIds.includes(m.id)
                return <button type="button" className="menu-item" key={m.id}
                  aria-label={`${exists ? 'Configura' : 'Aggiungi'} ${m.id}`}
                  onClick={() => {
                    if (!exists) {
                      setIds([...modelIds, m.id].join('\n'))
                      if (draft.protocol === 'ollama' && m.profile && !modelOverrides(draft, m.id)) updateProfile(m.profile, m.id)
                    }
                    setProfileModel(m.id)
                  }}>
                  {!exists && <Plus size={14} />}
                  <span className="col grow api-model-catalog-label">
                    <span className="ellipsis">{m.label && m.label !== m.id ? `${m.label} · ${m.id}` : m.id}</span>
                    {catalogDescription(m.profile) && <small className="muted">{catalogDescription(m.profile)}</small>}
                  </span>
                </button>
              })}
            </div>
            {matches.length > 40 && <span className="tiny muted">Mostrati 40 di {matches.length}. Usa il filtro per restringere la ricerca.</span>}
          </div>}
        </div>
        <fieldset className="card pad col api-model-profiles">
        <legend>Predefiniti della connessione</legend>
        <label className="col">Finestra di contesto in token
          <input className="input" type="number" min={0} max={10000000} value={draft.context_tokens || ''}
            placeholder="Sconosciuta" onChange={(e) => update('context_tokens', Number(e.target.value))} />
          <span className="tiny muted">Impostala per attivare la compattazione automatica.</span>
        </label>
        <label className="col">Budget di generazione in token
          <input className="input" type="number" min={0} max={1000000} value={draft.max_output_tokens || ''}
            placeholder={draft.protocol === 'anthropic' ? '4096' : 'Predefinito del modello'}
            onChange={(e) => update('max_output_tokens', Number(e.target.value))} />
        </label>
        {draft.protocol === 'openai' && <label className="col">Parametro inviato per il budget
          <select className="select" value={draft.output_token_parameter} onChange={(e) => update('output_token_parameter', e.target.value)}>
            <option value="max_tokens">max_tokens · compatibilità</option>
            <option value="max_completion_tokens">max_completion_tokens · OpenAI</option>
          </select>
        </label>}
        {[
          ['tools', 'Chiamate agli strumenti'],
          ['vision', 'Input immagini'],
          ...(draft.protocol === 'openai' ? [['include_usage', 'Statistiche token nello stream']] : []),
        ].map(([key, text]) => (
          <label key={key} className="row">
            <input type="checkbox" checked={draft[key]} onChange={(e) => update(key, e.target.checked)} /> {text}
          </label>
        ))}
        </fieldset>
        <EndpointModelProfiles models={modelIds} selected={activeModel} onSelect={setProfileModel} endpoint={draft}
          catalogModel={found?.find((item) => item.id === activeModel)} onChange={updateProfile} />
        {error && <div role="alert" className="small">{error}</div>}
      </form>
    </Modal>
  )
}

export default function EndpointSettings() {
  const { endpoints, setEndpoints, toast } = useApp()
  const [editing, setEditing] = useState(null)
  const save = (endpoint) => {
    setEndpoints((previous) => previous.some((item) => item.id === endpoint.id)
      ? previous.map((item) => item.id === endpoint.id ? endpoint : item)
      : [...previous, endpoint])
    setEditing(null)
    toast('Connessione API salvata')
  }
  const remove = async (item) => {
    if (!confirm(`Rimuovere la connessione “${item.name}” dal selettore dei modelli?`)) return
    try {
      await api.del(`/api/endpoints/${item.id}`)
      setEndpoints((previous) => previous.filter((e) => e.id !== item.id))
      toast('Connessione API rimossa')
    } catch (e) { toast(e.message, 'error') }
  }
  return (
    <section>
      <div className="section-title"><Plug size={15} /> Connessioni API</div>
      <p className="small muted">Quando selezioni uno di questi modelli, Lumen invia il contesto della chat e i risultati degli strumenti al server indicato.</p>
      {endpoints.length > 0 && <div className="card">
        {endpoints.map((item) => (
          <div className="list-row" key={item.id}>
            <div className="grow">
              <div>{item.name} <span className="tiny muted">· {PROTOCOLS[item.protocol || 'openai'].label}</span></div>
              <div className="tiny muted mono ellipsis">{item.base_url}</div>
              <div className="tiny muted">{item.models.length} {item.models.length === 1 ? 'modello' : 'modelli'}</div>
            </div>
            <button type="button" className="btn sm" onClick={() => setEditing(item)}>Modifica</button>
            <button type="button" className="icon-btn sm" title={`Rimuovi ${item.name}`} onClick={() => remove(item)}><Trash2 size={14} /></button>
          </div>
        ))}
      </div>}
      <button type="button" className="btn sm" style={{ marginTop: 8 }} onClick={() => setEditing(EMPTY)}><Plus size={14} /> Aggiungi connessione API</button>
      {editing && <EndpointForm entry={editing} onClose={() => setEditing(null)} onSave={save} />}
    </section>
  )
}
