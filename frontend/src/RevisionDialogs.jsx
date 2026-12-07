import { useEffect, useState } from 'react'
import { History, Pencil } from 'lucide-react'
import { api } from './api'
import { Loading, Modal } from './ui'

export function EditMessageDialog({ draft, onChange, onClose, onSubmit, busy }) {
  const { message, content } = draft
  const attachments = (message.meta?.attachments || []).some((file) => file.how === 'allegato')
    || Boolean(message.meta?.images?.length)
  const canSend = (content.trim() || attachments) && content !== message.content
  const close = () => { if (!busy) onClose() }
  return (
    <Modal title="Modifica messaggio" width={620} onClose={close}
      footer={<><button className="btn" disabled={busy} onClick={close}>Annulla</button>
        <button className="btn primary" disabled={!canSend || busy} onClick={onSubmit}>
          <Pencil size={15} />{busy ? 'Invio…' : 'Invia modifica'}
        </button></>}>
      <label className="col">Messaggio
        <textarea autoFocus className="input revision-editor" rows={6} disabled={busy} value={content}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && canSend && !busy) {
              e.preventDefault()
              onSubmit()
            }
          }} />
      </label>
      <p className="small muted">La chat riparte da qui. Dopo la risposta, puoi recuperare i messaggi successivi dalle versioni della chat.</p>
      {attachments && <p className="small muted">Gli allegati e le immagini restano nel messaggio.</p>}
    </Modal>
  )
}

const LABELS = {
  edit: 'Prima della modifica',
  regenerate: 'Prima della rigenerazione',
  truncate: 'Prima della rimozione',
  restore: 'Prima del ripristino',
}
const dateFormat = new Intl.DateTimeFormat('it-IT', { dateStyle: 'medium', timeStyle: 'short' })

export function ChatVersionsDialog({ chatId, running, onClose, onRestored }) {
  const [versions, setVersions] = useState(null)
  const [selected, setSelected] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const url = `/api/chats/${chatId}/versions`
  useEffect(() => {
    let active = true
    api.get(url).then(
      (data) => { if (active) setVersions(data) },
      (err) => { if (active) setError(err.message) },
    )
    return () => { active = false }
  }, [running, url])

  const close = () => { if (!busy) onClose() }
  const restore = async () => {
    setBusy(true)
    setError('')
    try {
      await api.post(`${url}/${selected.id}/restore`)
      onRestored()
    } catch (e) {
      setError(e.message)
      setBusy(false)
    }
  }
  return (
    <Modal title="Versioni della chat" width={620} onClose={close}
      footer={<><button className="btn" disabled={busy} onClick={() => selected ? setSelected(null) : close()}>
          {selected ? 'Indietro' : 'Chiudi'}
        </button>
        {selected && <button className="btn primary" disabled={busy || running} onClick={restore}>
          <History size={15} />{busy ? 'Ripristino…' : 'Ripristina versione'}
        </button>}</>}>
      {selected ? <>
        <div className="card pad col">
          <strong>{LABELS[selected.kind]}</strong>
          <span className="small muted">{dateFormat.format(selected.created * 1000)}</span>
          {selected.excerpt && <span className="small">{selected.excerpt}</span>}
        </div>
        <p className="small muted">La versione corrente sarà salvata nell’elenco. Per recuperare i file usa la scheda Modifiche.</p>
      </> : versions?.length ? (
        <ul className="chat-versions">
          {versions.map((version) => <li className="card pad row" key={version.id}>
            <div className="col grow chat-version-info">
              <strong>{LABELS[version.kind]}</strong>
              <span className="tiny muted">{dateFormat.format(version.created * 1000)}</span>
              {version.excerpt && <span className="small chat-version-excerpt">{version.excerpt}</span>}
            </div>
            <button className="btn sm" onClick={() => setSelected(version)}>Seleziona</button>
          </li>)}
        </ul>
      ) : versions ? <p className="small muted">Le versioni precedenti compariranno dopo una modifica o una rigenerazione.</p>
        : !error && <Loading text="Caricamento delle versioni…" />}
      {running && <p className="small muted">Attendi la fine della risposta per ripristinare una versione.</p>}
      {error && <div role="alert" className="small">{error}</div>}
    </Modal>
  )
}
