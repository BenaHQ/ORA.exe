import { useState } from 'react'
import { Download, FileText, Upload } from 'lucide-react'
import { api } from './api'
import { useApp } from './store'
import { Modal } from './ui'

export function ChatExportDialog({ chatId, onClose }) {
  const url = `/api/chats/${encodeURIComponent(chatId)}/export`
  return <Modal title="Esporta chat" onClose={onClose} width={460}>
    <p className="small muted">Esporta i messaggi della versione attiva e i riferimenti alle fonti.</p>
    <a className="btn" href={`${url}?format=markdown`} download><FileText size={15} /> Scarica Markdown</a>
    <a className="btn" href={`${url}?format=json`} download><Download size={15} /> Scarica archivio Lumen</a>
    <a className="btn" href={`${url}?format=zip`} download><Download size={15} /> Scarica ZIP con allegati</a>
  </Modal>
}

export function ChatImportDialog({ onClose }) {
  const { projects, nav, refreshChats, refreshProjects } = useApp()
  const [file, setFile] = useState(null)
  const [project, setProject] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const submit = async () => {
    if (!file || busy) return
    setBusy(true)
    setError('')
    try {
      const body = new FormData()
      body.append('file', file)
      if (project) body.append('project_id', project)
      const { id } = await api.form('/api/chats/import', body)
      refreshChats()
      refreshProjects()
      onClose()
      nav(`/c/${id}`)
    } catch (e) {
      setError(e.message)
    } finally { setBusy(false) }
  }
  return <Modal title="Importa chat" onClose={() => { if (!busy) onClose() }} width={460}
    footer={<><button className="btn" onClick={onClose} disabled={busy}>Annulla</button>
      <button className="btn primary" onClick={submit} disabled={!file || busy}><Upload size={15} /> Importa chat</button></>}>
    <label className="col">Archivio Lumen (.json o .zip)
      <input className="input" type="file" accept=".json,.zip,application/json,application/zip" disabled={busy}
        onChange={(e) => { setFile(e.target.files[0] || null); setError('') }} />
    </label>
    <label className="col">Progetto di destinazione
      <select className="input" value={project} disabled={busy} onChange={(e) => setProject(e.target.value)}>
        <option value="">Nessun progetto</option>
        {projects.map((p) => <option value={p.id} key={p.id}>{p.name}</option>)}
      </select>
    </label>
    {error && <div role="alert" className="small">{error}</div>}
  </Modal>
}
