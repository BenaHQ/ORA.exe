import { useEffect, useState } from 'react'
import { BookOpen, Cable, ExternalLink, FolderOpen, GitBranch, KeyRound, LoaderCircle, LogIn, Mail, Power, RefreshCw, Trash2 } from 'lucide-react'
import { api } from './api'
import { useApp } from './store'
import { Field, Loading, Modal, Switch } from './ui'

const ICONS = { microsoft365: Mail, google: Mail, notion: BookOpen, github: GitBranch, folders: FolderOpen }
const STATUS = {
  ready: ['green', 'Connesso'], connected: ['green', 'Connesso'], running: ['green', 'Connesso'],
  starting: ['yellow', 'Avvio in corso'], error: ['red', 'Errore'], failed: ['red', 'Errore'],
  disabled: ['gray', 'Disattivato'], stopped: ['gray', 'Fermo'],
}
const RUNTIME = { node: 'Node.js (npx)', uv: 'uv (uvx)' }

function ConnectorForm({ connector, busy, onClose, onSave }) {
  const [values, setValues] = useState(() => Object.fromEntries(connector.fields.map((f) => [f.key, f.type === 'bool' ? Boolean(f.default) : ''])))
  const set = (key, value) => setValues((v) => ({ ...v, [key]: value }))
  const missing = connector.fields.some((f) => f.required && f.type !== 'bool' && !String(values[f.key] || '').trim())
  return <Modal title={`${connector.installed ? 'Modifica' : 'Collega'} ${connector.name}`} onClose={onClose} width={520}
    footer={<>
      <button className="btn" onClick={onClose}>Annulla</button>
      <button className="btn primary" disabled={busy || missing} onClick={() => onSave(values)}>
        {busy && <LoaderCircle size={14} className="spin" />} {connector.installed ? 'Salva' : 'Collega'}</button>
    </>}>
    <p className="small muted" style={{ marginTop: 0 }}>{connector.setup}</p>
    {connector.fields.map((f) => f.type === 'bool'
      ? <label key={f.key} className="row" style={{ gap: 10, alignItems: 'flex-start', margin: '10px 0' }}>
        <Switch on={values[f.key]} onChange={(on) => set(f.key, on)} />
        <span><span style={{ fontWeight: 500 }}>{f.label}</span>{f.hint && <span className="tiny muted" style={{ display: 'block' }}>{f.hint}</span>}</span>
      </label>
      : <Field key={f.key} label={f.label + (f.required ? '' : ' (facoltativo)')} hint={f.hint}>
        {f.type === 'folders'
          ? <textarea className="textarea mono" rows={3} aria-label={f.label} placeholder={f.placeholder}
            value={values[f.key]} onChange={(e) => set(f.key, e.target.value)} />
          : <input className="input" aria-label={f.label} type={f.type === 'secret' ? 'password' : f.type === 'email' ? 'email' : 'text'}
            autoComplete="off" spellCheck={false} placeholder={f.placeholder}
            value={values[f.key]} onChange={(e) => set(f.key, e.target.value)} />}
      </Field>)}
    {connector.installed && connector.fields.some((f) => f.type === 'secret') &&
      <p className="tiny muted">Per sicurezza i valori salvati non vengono mostrati: inseriscili di nuovo per aggiornarli.</p>}
    <p className="tiny muted" style={{ marginBottom: 0 }}>
      {connector.fields.some((f) => f.type === 'secret') && 'Le credenziali restano su questo PC nel file mcp.json di Lumen. '}
      Ogni chiamata del modello a un connettore chiede conferma.
      {' '}<a href={connector.docs} target="_blank" rel="noreferrer">Documentazione <ExternalLink size={11} /></a></p>
  </Modal>
}

/** Connettori ai servizi d'ufficio (posta, calendario, archivi), come in Cowork e ChatGPT Work. */
export default function ConnectorsPage() {
  const { toast } = useApp()
  const [items, setItems] = useState(null)
  const [editing, setEditing] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const load = () => api.get('/api/connectors').then((r) => { setItems(r); setError('') }).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])
  const run = async (key, action, success) => {
    setBusy(key)
    try {
      const r = await action()
      if (Array.isArray(r)) setItems(r)
      else await load()
      if (success) toast(success)
      return true
    } catch (e) {
      toast(e.message, 'error')
      return false
    } finally { setBusy('') }
  }
  if (error) return <div className="page"><div className="page-inner col"><div role="alert">{error}</div>
    <div><button className="btn" onClick={load}>Riprova</button></div></div></div>
  if (!items) return <div className="page"><div className="page-inner"><Loading text="Caricamento connettori…" /></div></div>
  return (
    <div className="page"><div className="page-inner" style={{ maxWidth: 980 }}>
      <div className="row"><div className="page-h1 grow">Connettori</div>
        <button className="icon-btn" title="Aggiorna lo stato" aria-label="Aggiorna lo stato" onClick={load}><RefreshCw size={15} /></button></div>
      <p className="page-sub">Collega posta, calendario e archivi: il modello li usa in chat quando attivi gli strumenti MCP. Ogni azione richiede la tua conferma.</p>
      <div className="connector-grid">
        {items.map((c) => {
          const Icon = ICONS[c.id] || Cable
          const [color, label] = c.installed ? (STATUS[c.status] || ['yellow', 'Configurato']) : ['gray', 'Non collegato']
          return (
            <div key={c.id} className={`card pad connector-card ${c.installed ? 'on' : ''}`}>
              <div className="row" style={{ gap: 10 }}>
                <span className="connector-icon"><Icon size={18} /></span>
                <div className="grow"><div style={{ fontWeight: 600 }}>{c.name}</div>
                  <div className="row tiny muted" style={{ gap: 6 }}><span className={`dot ${color}`} />{label}
                    {c.installed && c.tools > 0 && ` · ${c.tools} strumenti`}</div></div>
              </div>
              <div className="small muted" style={{ margin: '10px 0 8px' }}>{c.summary}</div>
              <div className="connector-services">{c.services.map((s) => <span key={s} className="badge outline">{s}</span>)}</div>
              {c.error && <div className="tiny" role="alert" style={{ color: 'var(--danger)', marginTop: 8, overflowWrap: 'anywhere' }}>{c.error}</div>}
              {!c.runtime_ok && <div className="tiny" style={{ color: 'var(--warning)', marginTop: 8 }}>
                Serve {RUNTIME[c.requires]} installato sul PC.</div>}
              <div className="row" style={{ gap: 6, marginTop: 12, flexWrap: 'wrap' }}>
                {!c.installed
                  ? <button className="btn sm primary" disabled={!c.runtime_ok || Boolean(busy)} onClick={() => setEditing(c)}>
                    <KeyRound size={13} /> Collega</button>
                  : <>
                    {c.login && <button className="btn sm primary" disabled={Boolean(busy)}
                      onClick={() => run(c.id, () => api.post(`/api/connectors/${c.id}/login`), 'Completa l’accesso nella finestra che si è aperta, poi aggiorna lo stato.')}>
                      <LogIn size={13} /> Accedi</button>}
                    <button className="btn sm" disabled={Boolean(busy)} onClick={() => setEditing(c)}>Modifica</button>
                    <button className="btn sm" disabled={Boolean(busy)}
                      onClick={() => run(c.id, () => api.post('/api/mcp/servers', { name: c.server, disabled: !c.disabled }),
                        c.disabled ? 'Connettore attivato' : 'Connettore disattivato')}>
                      <Power size={13} /> {c.disabled ? 'Attiva' : 'Disattiva'}</button>
                    <button className="icon-btn sm" title={`Rimuovi ${c.name}`} aria-label={`Rimuovi ${c.name}`} disabled={Boolean(busy)}
                      onClick={() => window.confirm(`Rimuovere il connettore ${c.name}? Le credenziali salvate verranno cancellate.`) &&
                        run(c.id, () => api.del(`/api/connectors/${c.id}`), 'Connettore rimosso')}>
                      <Trash2 size={13} /></button>
                  </>}
                {busy === c.id && <LoaderCircle size={14} className="spin" />}
              </div>
            </div>
          )
        })}
      </div>
      <p className="small muted" style={{ marginTop: 16 }}>Altri servizi si collegano come server MCP in <a href="#/tools">Tool e MCP</a>.</p>
      {editing && <ConnectorForm connector={editing} busy={busy === editing.id} onClose={() => setEditing(null)}
        onSave={async (values) => {
          if (await run(editing.id, () => api.post(`/api/connectors/${editing.id}`, { values }),
            editing.login && !editing.installed ? 'Connettore aggiunto: ora premi «Accedi».' : 'Connettore salvato')) setEditing(null)
        }} />}
    </div></div>
  )
}
