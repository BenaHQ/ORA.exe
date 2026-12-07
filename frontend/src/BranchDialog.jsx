import { useState } from 'react'
import { GitBranch } from 'lucide-react'
import { api } from './api'
import { useApp } from './store'
import { Modal } from './ui'

export default function BranchDialog({ chat, message, onClose }) {
  const { nav, toast, refreshChats, refreshProjects } = useApp()
  const [title, setTitle] = useState(`Ramo di ${chat.title || 'Nuova chat'}`.slice(0, 120))
  const [copyWorkspace, setCopyWorkspace] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const submit = async () => {
    setBusy(true); setError('')
    try {
      const branch = await api.post(`/api/chats/${chat.id}/branch`, {
        message_id: message?.id || null, title: title.trim(), copy_workspace: copyWorkspace,
      })
      refreshChats()
      if (branch.project_id) refreshProjects()
      onClose()
      nav(`/c/${branch.id}`)
      toast('Ramo creato')
    } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  return (
    <Modal title="Crea ramo" onClose={() => { if (!busy) onClose() }} width={520}
      footer={<><button className="btn" disabled={busy} onClick={onClose}>Annulla</button>
        <button className="btn primary" disabled={busy} onClick={submit}><GitBranch size={15} />{busy ? 'Creazione…' : 'Crea ramo'}</button></>}>
      <div className="small muted">
        {message ? 'La nuova chat include la conversazione fino a questo messaggio.' : 'La nuova chat include tutta la conversazione.'}
        {' '}Puoi continuare a lavorare in entrambe.
      </div>
      {message?.content && <div className="card pad small branch-excerpt">{message.content}</div>}
      <label className="col">Nome della nuova chat
        <input autoFocus className="input" maxLength={120} value={title} onChange={(e) => setTitle(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && !busy) submit() }} disabled={busy} />
      </label>
      {chat.project_id ? <div className="small muted">Le due chat usano la stessa cartella di lavoro del progetto.</div>
        : <label className="col">
          <span className="row"><input type="checkbox" checked={copyWorkspace} disabled={busy} onChange={(e) => setCopyWorkspace(e.target.checked)} />
            Copia i file correnti della cartella di lavoro</span>
          <span className="tiny muted">Il ramo avrà una cartella separata. La copia usa le stesse esclusioni della vista File.</span>
        </label>}
      {error && <div role="alert" className="small">{error}</div>}
    </Modal>
  )
}
