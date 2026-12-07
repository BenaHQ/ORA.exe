import { Plus, Shield, X } from 'lucide-react'

function AccessSelect({ value, onChange, label }) {
  return <select className="select" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
    <option value="none">Nessun accesso</option>
    <option value="read">Sola lettura</option>
    <option value="write">Lettura e scrittura</option>
  </select>
}

export default function FolderPermissions({ policy, onChange }) {
  const updateRule = (index, patch) => onChange({
    ...policy, rules: policy.rules.map((rule, i) => i === index ? { ...rule, ...patch } : rule),
  })
  return <div className="card pad col folder-permissions">
    <label className="row">
      <input type="checkbox" checked={Boolean(policy)}
        onChange={(e) => onChange(e.target.checked ? { default_access: 'read', rules: [] } : null)} />
      <Shield size={15} /> Applica permessi cartella
    </label>
    {policy && <>
      <label className="col">Accesso predefinito dell’assistente
        <AccessSelect label="Accesso predefinito dell’assistente" value={policy.default_access}
          onChange={(value) => onChange({ ...policy, default_access: value })} />
      </label>
      {policy.rules.map((rule, index) => <div className="folder-rule" key={index}>
        <input className="input mono" aria-label={`Sottocartella ${index + 1}`} value={rule.path}
          placeholder="es. risultati/bozze" maxLength={500}
          onChange={(e) => updateRule(index, { path: e.target.value })} />
        <AccessSelect label={`Accesso sottocartella ${index + 1}`} value={rule.access}
          onChange={(access) => updateRule(index, { access })} />
        <button type="button" className="icon-btn sm" aria-label={`Rimuovi regola ${index + 1}`}
          onClick={() => onChange({ ...policy, rules: policy.rules.filter((_, i) => i !== index) })}><X size={15} /></button>
      </div>)}
      <div>
        <button type="button" className="btn sm" disabled={policy.rules.length >= 80}
          onClick={() => onChange({ ...policy, rules: [...policy.rules, { path: '', access: 'write' }] })}>
          <Plus size={14} /> Aggiungi sottocartella
        </button>
      </div>
      <small className="muted">Vale la regola più specifica. Per usare gli allegati, consenti la lettura di <code>allegati</code>.</small>
      <small className="muted">Scegli un modello locale o API. Python, browser integrato e MCP sono disattivati per l’assistente in questo progetto.</small>
      <small className="muted">La cronologia conserva i contenuti già acquisiti.</small>
    </>}
  </div>
}
