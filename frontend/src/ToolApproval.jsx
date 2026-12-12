import { Check, Shield, ShieldCheck, Trash2, X } from 'lucide-react'
import { GuardOpinion } from './GuardPanel'

function ApprovalArgs({ args }) {
  const body = args.code ?? args.content
  const files = Array.isArray(args.file) ? args.file : null
  const rest = Object.entries(args).filter(([k]) => k !== 'code' && k !== 'content' && (!files || k !== 'file'))
  return (
    <>
      {files?.length > 0 && <ul className="approval-files">{files.map((file, index) => (
        <li key={index}><code>{file}</code></li>
      ))}</ul>}
      {rest.length > 0 && <div className="approval-kv">{rest.map(([k, v]) => (
        <div key={k}><span className="muted">{k}</span> <code>{typeof v === 'string' ? v : JSON.stringify(v)}</code></div>))}</div>}
      {body != null && <pre>{String(body)}</pre>}
    </>
  )
}

export default function ToolApproval({ ap, onDecide, once = false, disabled = false }) {
  const deletion = ap.name === 'delete_file'
  return (
    <div className="approval">
      <div className="row" style={{ fontWeight: 600 }}><Shield size={16} style={{ color: 'var(--warning)' }} />
        {deletion ? 'Eliminare questo file?' : ap.provider === 'codex' ? `Codex · ${ap.label}` : `Il modello vuole usare: ${ap.label}`}</div>
      {deletion ? <code className="approval-path">{ap.args.path}</code> : <ApprovalArgs args={ap.args || {}} />}
      <GuardOpinion g={ap.guard} />
      <div className="row">
        {deletion
          ? <button className="btn sm danger" disabled={disabled} onClick={() => onDecide('allow')}><Trash2 size={14} /> Elimina file</button>
          : <button className="btn primary sm" disabled={disabled} onClick={() => onDecide('allow')}><Check size={14} />
            {once || ap.single_use ? 'Consenti una volta' : 'Consenti'}
          </button>}
        {!once && !ap.single_use && <button className="btn sm" disabled={disabled} onClick={() => onDecide('always')}><ShieldCheck size={14} /> Consenti sempre</button>}
        <button className="btn sm danger" disabled={disabled} onClick={() => onDecide('deny')}><X size={14} /> Nega</button>
      </div>
    </div>
  )
}
