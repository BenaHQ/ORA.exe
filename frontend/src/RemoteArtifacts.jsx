import { useState } from 'react'
import { Download, FileText, FolderDown } from 'lucide-react'
import { Diff } from './ActivityPanel'
import { api } from './api'

const kinds = { added: 'Creato', modified: 'Modificato', deleted: 'Eliminato' }

async function saveDownload(url, name) {
  const response = await fetch(url)
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(typeof body.detail === 'string' ? body.detail : `Download non riuscito (HTTP ${response.status}).`)
  }
  const address = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = address
  link.download = name
  document.body.append(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(address), 1000)
}

export default function RemoteArtifacts({ endpoint, paths, onOpenFile }) {
  const [inventory, setInventory] = useState(null)
  const [active, setActive] = useState(null)
  const [preview, setPreview] = useState(null)
  const [copies, setCopies] = useState({})
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')

  const run = async (operation) => {
    setError('')
    setWorking(true)
    try { await operation() }
    catch (failure) { setError(failure.message) }
    finally { setWorking(false) }
  }
  const open = (file) => {
    setPreview(null)
    setActive(active === file.id ? null : file.id)
    if (active !== file.id) run(async () => setPreview(await api.get(`${endpoint}/${file.id}`)))
    else setError('')
  }
  const importCopy = (file) => run(async () => {
    const result = await api.post(`${endpoint}/${file.id}/import`)
    setCopies((value) => ({ ...value, [file.id]: result }))
  })

  return <section className="remote-changes small" aria-label="File interessati sul remoto">
    <div className="row remote-actions">
      <strong className="grow">File interessati sul remoto</strong>
      <button className="btn sm" disabled={working} onClick={() => run(async () => {
        setActive(null)
        setPreview(null)
        setInventory(await api.get(endpoint))
      })}>
        <FileText size={13} /> {inventory ? 'Aggiorna elenco' : 'Esamina file'}
      </button>
    </div>
    {!inventory && <ul>{paths.map((path) => <li key={path}><code>{path}</code></li>)}</ul>}
    {inventory?.files.length === 0 && <p className="muted">Nessun file consultabile nel progetto remoto.</p>}
    {inventory?.files.map((file) => {
      const current = active === file.id
      const copy = copies[file.id]
      return <div className="change" key={file.id}>
        <button className="change-head" aria-expanded={current} disabled={working} onClick={() => open(file)}>
          <span className="mono small grow">{file.path}</span>
          <span className="badge outline">{kinds[file.kind]}</span>
        </button>
        {current && <div className="remote-file-preview">
          {preview?.diff ? <Diff text={preview.diff} />
            : preview && <div className="tiny muted">{preview.binary ? 'Confronto testuale non disponibile.' : 'Nessuna differenza testuale.'}</div>}
          {preview && !file.transferable && file.kind !== 'deleted' &&
            <div className="small muted">Versione trasferibile non disponibile.</div>}
          {preview && file.transferable && <div className="row remote-actions">
            <button className="btn sm" disabled={working} onClick={() => run(() => saveDownload(
              `${endpoint}/${file.id}/download`, file.path.split('/').pop(),
            ))}><Download size={13} /> Scarica</button>
            <button className="btn sm" disabled={working} onClick={() => importCopy(file)}>
              <FolderDown size={13} /> Importa negli allegati
            </button>
          </div>}
          {copy && <div className="row remote-actions" role="status">
            <code className="small">{copy.path}</code>
            {onOpenFile && <button className="btn sm ghost" onClick={() => onOpenFile({
              path: copy.path, name: copy.path.split('/').pop(),
            })}>Apri copia locale</button>}
          </div>}
        </div>}
      </div>
    })}
    {inventory?.truncated && <div className="tiny muted">Mostro i primi file registrati.</div>}
    {working && <div className="tiny muted" role="status">Attendi…</div>}
    {error && <div className="small" role="alert">{error}</div>}
  </section>
}
