import { useState } from 'react'
import { Globe } from 'lucide-react'
import { api } from './api'
import { useApp } from './store'

const REGIONS = {
  'it-it': 'Italia · Italiano',
  'us-en': 'Stati Uniti · Inglese',
  'uk-en': 'Regno Unito · Inglese',
  'de-de': 'Germania · Tedesco',
  'fr-fr': 'Francia · Francese',
  'es-es': 'Spagna · Spagnolo',
}

export default function SearchSettings({ initial, onSave }) {
  const { toast } = useApp()
  const [form, setForm] = useState({
    provider: initial?.provider === 'brave' ? 'brave' : 'ddgs',
    region: initial?.region || 'it-it',
    max_results: initial?.max_results || 6,
    brave_key_env: initial?.brave_key_env || 'BRAVE_SEARCH_API_KEY',
  })
  const [busy, setBusy] = useState(false)
  const update = (key, value) => setForm((f) => ({ ...f, [key]: value }))
  const save = async (e) => {
    e.preventDefault()
    setBusy(true)
    try {
      onSave(await api.put('/api/search/settings', form))
      toast('Impostazioni di ricerca salvate')
    } catch (e) { toast(e.message, 'error') }
    finally { setBusy(false) }
  }
  return (
    <section>
      <div className="section-title"><Globe size={15} /> Ricerca web</div>
      <form className="card pad grid" onSubmit={save} style={{ gap: 14 }}>
        <label className="col">Motore di ricerca
          <select className="input" value={form.provider} onChange={(e) => update('provider', e.target.value)}>
            <option value="ddgs">DDGS · ricerca automatica</option>
            <option value="brave">Brave Search API</option>
          </select>
        </label>
        {form.provider === 'brave' && <label className="col">Variabile d’ambiente della chiave Brave
          <input className="input mono" required pattern="[a-zA-Z_][a-zA-Z_0-9]*" maxLength={120}
            value={form.brave_key_env} onChange={(e) => update('brave_key_env', e.target.value)} />
          <span className="tiny muted">Inserisci il nome della variabile disponibile a Lumen.</span>
        </label>}
        <label className="col">Regione e lingua
          <select className="input" value={form.region} onChange={(e) => update('region', e.target.value)}>
            {Object.entries(REGIONS).map(([v, label]) => <option value={v} key={v}>{label}</option>)}
          </select>
        </label>
        <label className="col">Numero predefinito di risultati
          <input className="input" required type="number" min={1} max={10} style={{ width: 120 }}
            value={form.max_results} onChange={(e) => update('max_results', Number(e.target.value))} />
        </label>
        <div><button className="btn sm" type="submit" disabled={busy}>Salva ricerca</button></div>
      </form>
    </section>
  )
}
