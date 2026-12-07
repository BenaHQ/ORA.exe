import { useCallback, useEffect, useState } from 'react'
import { Braces, ChevronLeft, ChevronRight, Plus, Save, Trash2, X } from 'lucide-react'
import { api } from './api'
import { useApp } from './store'
import { Modal } from './ui'

const PAGE = 50
const FORMAT_LABEL = { chatml: 'Chat (messages)', sharegpt: 'ShareGPT (conversations)', alpaca: 'Istruzione / risposta', text: 'Testo', raw: 'Altro' }

function format(row) {
  if (!row || typeof row !== 'object' || Array.isArray(row)) return 'raw'
  if (Array.isArray(row.messages)) return 'chatml'
  if (Array.isArray(row.conversations)) return 'sharegpt'
  if ('instruction' in row && 'output' in row) return 'alpaca'
  if (typeof row.text === 'string') return 'text'
  return 'raw'
}

function template(fmt) {
  if (fmt === 'sharegpt') return { conversations: [{ from: 'human', value: '' }, { from: 'gpt', value: '' }] }
  if (fmt === 'alpaca') return { instruction: '', input: '', output: '' }
  if (fmt === 'text') return { text: '' }
  return { messages: [{ role: 'user', content: '' }, { role: 'assistant', content: '' }] }
}

function summary(row) {
  const f = format(row)
  if (f === 'chatml') return row.messages.find((m) => m.role === 'user')?.content || row.messages[0]?.content || ''
  if (f === 'sharegpt') return row.conversations.find((m) => m.from === 'human')?.value || row.conversations[0]?.value || ''
  if (f === 'alpaca') return row.instruction
  if (f === 'text') return row.text
  return JSON.stringify(row)
}

const ROLES = { chatml: ['system', 'user', 'assistant'], sharegpt: ['system', 'human', 'gpt'] }
const ROLE_LABEL = { system: 'Sistema', user: 'Utente', human: 'Utente', assistant: 'Assistente', gpt: 'Assistente' }

function Messages({ row, fmt, onChange }) {
  const key = fmt === 'chatml' ? 'messages' : 'conversations'
  const roleKey = fmt === 'chatml' ? 'role' : 'from'
  const textKey = fmt === 'chatml' ? 'content' : 'value'
  const list = row[key]
  const put = (next) => onChange({ ...row, [key]: next })
  const last = list[list.length - 1]?.[roleKey]
  const nextRole = last === ROLES[fmt][1] ? ROLES[fmt][2] : ROLES[fmt][1]
  return (
    <div className="col" style={{ gap: 8 }}>
      {list.map((m, i) => (
        <div key={i} className="ds-msg">
          <div className="row" style={{ gap: 6 }}>
            <select className="input sm" value={m[roleKey]} aria-label="Ruolo" onChange={(e) => put(list.map((x, j) => j === i ? { ...x, [roleKey]: e.target.value } : x))}>
              {ROLES[fmt].map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
              {!ROLES[fmt].includes(m[roleKey]) && <option value={m[roleKey]}>{m[roleKey]}</option>}
            </select>
            <span className="grow" />
            <button type="button" className="icon-btn sm" title="Togli il messaggio" aria-label="Togli il messaggio" onClick={() => put(list.filter((_, j) => j !== i))}><X size={13} /></button>
          </div>
          <textarea className="input" rows={Math.min(10, Math.max(2, String(m[textKey] ?? '').split('\n').length))} value={typeof m[textKey] === 'string' ? m[textKey] : JSON.stringify(m[textKey])}
            onChange={(e) => put(list.map((x, j) => j === i ? { ...x, [textKey]: e.target.value } : x))} />
        </div>
      ))}
      <button type="button" className="btn sm ghost" style={{ alignSelf: 'flex-start' }} onClick={() => put([...list, { [roleKey]: nextRole, [textKey]: '' }])}>
        <Plus size={13} /> Messaggio</button>
    </div>
  )
}

function RowEditor({ value, onSave, onDelete, busy }) {
  const [row, setRow] = useState(value)
  const [json, setJson] = useState(null)
  const fmt = format(row)
  const dirty = json != null || JSON.stringify(row) !== JSON.stringify(value)
  const save = () => {
    if (json == null) return onSave(row)
    try { onSave(JSON.parse(json)) } catch (e) { alert(`JSON non valido: ${e.message}`) }
  }
  return (
    <div className="ds-editor col" style={{ gap: 10 }}>
      {json != null ? <textarea className="input mono" rows={14} value={json} aria-label="Esempio in JSON" onChange={(e) => setJson(e.target.value)} />
        : fmt === 'chatml' || fmt === 'sharegpt' ? <Messages row={row} fmt={fmt} onChange={setRow} />
          : fmt === 'alpaca' ? ['instruction', 'input', 'output'].map((k) => (
            <label key={k} className="col" style={{ gap: 4 }}>
              <span className="tiny muted">{{ instruction: 'Istruzione', input: 'Input (facoltativo)', output: 'Risposta attesa' }[k]}</span>
              <textarea className="input" rows={k === 'input' ? 2 : 4} value={row[k] ?? ''} onChange={(e) => setRow({ ...row, [k]: e.target.value })} />
            </label>))
            : fmt === 'text' ? <textarea className="input" rows={10} value={row.text} aria-label="Testo" onChange={(e) => setRow({ ...row, text: e.target.value })} />
              : <textarea className="input mono" rows={10} value={json ?? JSON.stringify(row, null, 2)} aria-label="Esempio in JSON" onChange={(e) => setJson(e.target.value)} />}
      <div className="row" style={{ gap: 6 }}>
        <button type="button" className="btn sm ghost" onClick={() => setJson(json == null ? JSON.stringify(row, null, 2) : null)} disabled={json != null && fmt === 'raw'}
          title="Modifica l’esempio come JSON"><Braces size={13} /> {json == null ? 'JSON' : 'Modulo'}</button>
        <span className="grow" />
        <button type="button" className="btn sm ghost" disabled={busy} onClick={onDelete} style={{ color: 'var(--danger)' }}><Trash2 size={13} /> Elimina</button>
        <button type="button" className="btn sm primary" disabled={busy || !dirty} onClick={save}><Save size={13} /> Salva</button>
      </div>
    </div>
  )
}

export default function DatasetEditor({ name, onClose, onChanged }) {
  const { toast } = useApp()
  const [page, setPage] = useState(null)
  const [offset, setOffset] = useState(0)
  const [open, setOpen] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const load = useCallback(async (at) => {
    try { setPage(await api.get(`/api/finetune/datasets/${encodeURIComponent(name)}/rows?offset=${at}&limit=${PAGE}`)); setError('') }
    catch (e) { setError(e.message) }
  }, [name])
  useEffect(() => { load(offset) }, [load, offset])
  const edit = async (changes, after) => {
    setBusy(true)
    try {
      const res = await api.post(`/api/finetune/datasets/${encodeURIComponent(name)}/rows`, changes)
      onChanged?.()
      await after?.(res)
    } catch (e) { toast(e.message, 'error') } finally { setBusy(false) }
  }
  const add = () => edit({ append: [template(page?.format)] }, async (res) => {
    const last = res.total - 1
    const at = Math.floor(last / PAGE) * PAGE
    setOpen(last)
    if (at === offset) await load(at); else setOffset(at)
  })
  const total = page?.total ?? 0
  return (
    <Modal title={`Dataset · ${name}`} width={820} onClose={onClose} footer={
      <div className="row" style={{ gap: 8, width: '100%' }}>
        <span className="small muted grow">{page ? `${total} esempi · ${FORMAT_LABEL[page.format] || page.format}` : ''}</span>
        <button className="btn sm ghost" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} aria-label="Pagina precedente"><ChevronLeft size={14} /></button>
        <span className="tiny muted">{total ? `${offset + 1}–${Math.min(total, offset + PAGE)}` : '0'}</span>
        <button className="btn sm ghost" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)} aria-label="Pagina successiva"><ChevronRight size={14} /></button>
        <button className="btn sm primary" disabled={busy || !page} onClick={add}><Plus size={13} /> Nuovo esempio</button>
      </div>}>
      {error ? <div className="small" role="alert" style={{ color: 'var(--danger)' }}>{error}</div>
        : !page ? <div className="tiny muted">Caricamento…</div>
          : !page.rows.length ? <div className="act-empty"><Braces size={26} /><div>Il dataset è vuoto. Aggiungi il primo esempio: una domanda e la risposta che il modello dovrebbe dare.</div></div>
            : <div className="ds-rows">{page.rows.map((r) => (
              <div key={r.index} className={`ds-row ${open === r.index ? 'open' : ''}`}>
                <button type="button" className="ds-row-head" aria-expanded={open === r.index} onClick={() => setOpen(open === r.index ? null : r.index)}>
                  <span className="tiny faint mono">{r.index + 1}</span>
                  <span className="ellipsis small grow">{summary(r.data) || <i className="faint">vuoto</i>}</span>
                  <span className="badge">{format(r.data)}</span>
                </button>
                {open === r.index && <RowEditor key={JSON.stringify(r.data)} value={r.data} busy={busy}
                  onSave={(row) => edit({ set: { [r.index]: row } }, () => load(offset).then(() => toast('Esempio salvato')))}
                  onDelete={() => { if (confirm(`Eliminare l’esempio ${r.index + 1}?`)) edit({ delete: [r.index] }, () => { setOpen(null); return load(offset) }) }} />}
              </div>))}</div>}
    </Modal>
  )
}
