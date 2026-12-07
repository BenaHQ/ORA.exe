import { useState } from 'react'
import { Pencil, X } from 'lucide-react'
import { api } from './api'
import { Modal } from './ui'

export default function QueuedTurnsDialog({ chatId, items, onClose }) {
  const [draft, setDraft] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const requestUrl = (id) => `/api/chats/${chatId}/queue/${id}`

  const perform = async (operation) => {
    setBusy(true)
    setError(null)
    try { await operation() }
    catch (e) { setError(e) }
    finally { setBusy(false) }
  }
  const openEditor = (id) => perform(async () => {
    const saved = await api.get(requestUrl(id))
    setDraft({ id, original: saved.content, content: saved.content, version: saved.version })
  })
  const closeEditor = () => { setError(null); setDraft(null) }
  const item = draft && items.find((entry) => entry.id === draft.id)
  const stale = error?.status === 409
  const canSave = Boolean(item && !busy && !stale && draft.content !== draft.original && (draft.content.trim() || item.attachments))
  const save = () => perform(async () => {
    await api.put(requestUrl(draft.id), { content: draft.content, version: draft.version })
    closeEditor()
  })

  return (
    <Modal title={draft ? 'Modifica messaggio in coda' : 'Messaggi in coda'} width={620} className="modal-fixed-actions"
      onClose={() => { if (!busy) onClose() }}
      footer={draft && <>
        <button className="btn" disabled={busy} onClick={closeEditor}>Torna alla coda</button>
        <button className="btn primary" disabled={!canSave} onClick={save}>Salva modifica</button>
      </>}>
      {draft ? <>
        <label className="col">Messaggio
          <textarea autoFocus className="input revision-editor" rows={6} value={draft.content} readOnly={busy}
            onChange={(e) => setDraft((current) => ({ ...current, content: e.target.value }))}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && canSave) { e.preventDefault(); save() }
            }} />
        </label>
        {!item && !error && <div role="status" className="small muted">Il messaggio non è più in coda.</div>}
        {stale && item && <button className="btn sm" disabled={busy} onClick={() => openEditor(draft.id)}>Ricarica il testo salvato</button>}
      </> : items.length ? <ol className="queued-turns-list" aria-label="Ordine di invio">
        {items.map(({ id, preview, attachments, planning }, index) => <li key={id}>
          <div className="queued-turn-preview">{preview || 'Messaggio con allegati'}</div>
          <div className="row queued-turn-actions">
            <span className="small muted grow">{[planning && 'Piano', attachments > 0 && (attachments === 1 ? '1 allegato' : `${attachments} allegati`)].filter(Boolean).join(' · ')}</span>
            <button autoFocus={index === 0} className="btn sm" aria-label={`Modifica messaggio ${index + 1}`} disabled={busy} onClick={() => openEditor(id)}>
              <Pencil size={14} /> Modifica
            </button>
            <button className="btn sm ghost" aria-label={`Rimuovi dalla coda il messaggio ${index + 1}`} disabled={busy}
              onClick={() => perform(() => api.del(requestUrl(id)))}><X size={14} /> Rimuovi</button>
          </div>
        </li>)}
      </ol> : <div className="small muted" role="status">Non ci sono messaggi in coda.</div>}
      {error && <div className="small queued-turn-error" role="alert">{error.message}</div>}
    </Modal>
  )
}
