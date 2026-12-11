import { useEffect, useState } from 'react'
import { History, Monitor, Plus, Trash2 } from 'lucide-react'
import { api } from './api'
import { useApp } from './store'
import { Seg, Switch } from './ui'

const SITE = [{ value: 'allow', label: 'Consenti' }, { value: 'ask', label: 'Chiedi' }, { value: 'block', label: 'Blocca' }]
const ROWS = [
  { key: 'actions', title: 'Azioni', desc: 'Accessi, invio di moduli, invio di messaggi, acquisti ed eliminazioni.',
    options: [{ value: 'ask', label: 'Chiedi' }, { value: 'allow', label: 'Consenti' }] },
  { key: 'downloads', title: 'Download', desc: 'File scaricati dalle pagine (salvati in data/downloads).', options: SITE },
  { key: 'unlabelled_clicks', title: 'Clic senza etichetta', desc: 'Clic su aree senza un controllo con nome, come canvas e mappe.', options: SITE },
  { key: 'history', title: 'Cronologia', desc: 'Il modello può leggere la cronologia del browser integrato.',
    options: [{ value: 'ask', label: 'Chiedi' }, { value: 'allow', label: 'Consenti' }, { value: 'never', label: 'Mai' }] },
  { key: 'scripts', title: 'Script', desc: 'JavaScript eseguito dal modello nella pagina: viene sempre mostrato prima di partire.',
    options: [{ value: 'ask', label: 'Chiedi ogni volta' }, { value: 'never', label: 'Mai' }] },
]

export const DEFAULT_HOME = 'https://duckduckgo.com/'

/** Pagina iniziale delle nuove schede: si salva uscendo dal campo o con Invio. */
function HomePageRow({ value, onSave }) {
  const [text, setText] = useState(value ?? DEFAULT_HOME)
  useEffect(() => { setText(value ?? DEFAULT_HOME) }, [value])
  const commit = () => { if (text.trim() !== (value ?? DEFAULT_HOME)) onSave(text.trim()) }
  return (
    <div className="list-row">
      <div className="grow"><div style={{ fontWeight: 500 }}>Pagina iniziale</div>
        <div className="tiny muted">Si apre in ogni nuova scheda. Lascia vuoto per una scheda bianca.</div></div>
      <input className="input" style={{ width: 260 }} value={text} placeholder="Scheda vuota" onChange={(e) => setText(e.target.value)}
        onBlur={commit} onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur() }} />
      {(value ?? DEFAULT_HOME) !== DEFAULT_HOME && <button className="btn sm" onClick={() => onSave(DEFAULT_HOME)}>DuckDuckGo</button>}
    </div>
  )
}

export default function BrowserSettings() {
  const { toast } = useApp()
  const [cfg, setCfg] = useState(null)
  const [domain, setDomain] = useState('')
  const [rule, setRule] = useState('block')
  useEffect(() => { api.get('/api/browser/settings').then(setCfg).catch((e) => toast(e.message, 'error')) }, [toast])
  const save = async (patch) => {
    try { setCfg(await api.put('/api/browser/settings', patch)) } catch (e) { toast(e.message, 'error') }
  }
  if (!cfg) return null
  const sites = cfg.sites || { default: 'allow', exceptions: {} }
  const exceptions = Object.entries(sites.exceptions || {})
  const setSites = (next) => save({ sites: { ...sites, ...next } })
  const addException = async () => {
    if (!domain.trim()) return
    await setSites({ exceptions: { ...sites.exceptions, [domain.trim()]: rule } })
    setDomain('')
  }
  const clearHistory = async () => {
    if (!window.confirm('Cancellare tutta la cronologia del browser integrato?')) return
    try { await api.del('/api/browser/history'); toast('Cronologia cancellata') } catch (e) { toast(e.message, 'error') }
  }
  return (
    <>
      <div className="section-title"><Monitor size={15} /> Browser · permessi dell’agente</div>
      <div className="card" style={{ overflow: 'hidden' }}>
        <HomePageRow value={cfg.home_page} onSave={(home_page) => save({ home_page })} />
        <div className="list-row">
          <div className="grow"><div style={{ fontWeight: 500 }}>Navigazione</div>
            <div className="tiny muted">Siti che il modello può aprire. Localhost, rete privata e file locali restano sempre esclusi.</div></div>
          <Seg value={sites.default} options={SITE} onChange={(v) => setSites({ default: v })} />
        </div>
        <div className="list-row browser-exceptions">
          <div className="grow">
            <div className="small" style={{ fontWeight: 500 }}>Eccezioni per sito</div>
            {exceptions.length === 0 && <div className="tiny muted">Nessuna eccezione: vale la regola generale.</div>}
            {exceptions.map(([d, v]) => (
              <div key={d} className="row browser-exception">
                <code className="grow">{d}</code>
                <Seg value={v} options={SITE} onChange={(nv) => setSites({ exceptions: { ...sites.exceptions, [d]: nv } })} />
                <button className="icon-btn sm" title="Rimuovi" onClick={() => {
                  const next = { ...sites.exceptions }; delete next[d]; setSites({ exceptions: next })
                }}><Trash2 size={14} /></button>
              </div>))}
            <div className="row" style={{ marginTop: 8 }}>
              <input className="input grow" placeholder="esempio.it" value={domain} onChange={(e) => setDomain(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') addException() }} />
              <select className="select" style={{ width: 120, height: 32 }} value={rule} onChange={(e) => setRule(e.target.value)}>
                {SITE.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
              <button className="btn sm" onClick={addException}><Plus size={14} /> Aggiungi</button>
            </div>
          </div>
        </div>
        {ROWS.map((r) => (
          <div key={r.key} className="list-row">
            <div className="grow"><div style={{ fontWeight: 500 }}>{r.title}</div><div className="tiny muted">{r.desc}</div></div>
            <Seg value={cfg[r.key]} options={r.options} onChange={(v) => save({ [r.key]: v })} />
          </div>))}
        <div className="list-row">
          <div className="grow"><div style={{ fontWeight: 500 }}>Apri i file nel browser</div>
            <div className="tiny muted">PDF, Word, Excel, PowerPoint, testi e immagini allegati si aprono nel pannello accanto alla chat, con «Richiedi modifiche».</div></div>
          <Switch on={cfg.open_files !== false} onChange={(v) => save({ open_files: v })} />
        </div>
        <div className="list-row">
          <div className="grow"><div style={{ fontWeight: 500 }}>Cronologia del browser</div>
            <div className="tiny muted">Pagine visitate nel browser integrato, dal modello o da te.</div></div>
          <button className="btn sm danger" onClick={clearHistory}><History size={14} /> Cancella</button>
        </div>
      </div>
      <p className="tiny muted" style={{ marginTop: 6 }}>Con «Accesso completo» il modello salta le conferme per siti e azioni; siti e download bloccati restano bloccati e gli script chiedono sempre.</p>
    </>
  )
}
