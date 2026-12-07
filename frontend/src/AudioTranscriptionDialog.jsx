import { useEffect, useRef, useState } from 'react'
import { Copy, LoaderCircle, Mic } from 'lucide-react'
import { api } from './api'
import { Modal } from './ui'

export default function AudioTranscriptionDialog({ model, onClose }) {
  const [file, setFile] = useState(null)
  const [running, setRunning] = useState(false)
  const [text, setText] = useState('')
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const active = useRef(null)
  useEffect(() => () => active.current?.abort(), [])

  const transcribe = async () => {
    const request = new AbortController()
    active.current = request
    const form = new FormData()
    form.append('file', file)
    form.append('model_id', model.id)
    setRunning(true); setError(''); setText(''); setCopied(false)
    try {
      const result = await api.form('/api/audio/transcribe', form, { signal: request.signal })
      if (!request.signal.aborted) setText(result.formatted)
    } catch (e) {
      if (!request.signal.aborted) setError(e.message)
    } finally {
      if (!request.signal.aborted) setRunning(false)
    }
  }

  const stop = () => {
    active.current?.abort()
    setRunning(false)
  }

  return <Modal title="Trascrivi audio" onClose={onClose} className="modal-fixed-actions" width={690}
    footer={<>
      {text && <button className="btn" onClick={async () => {
        await navigator.clipboard.writeText(text)
        setCopied(true)
      }}><Copy size={14} /> {copied ? 'Copiato' : 'Copia trascrizione'}</button>}
      {running
        ? <button className="btn primary" onClick={stop}>Interrompi</button>
        : <button className="btn primary" disabled={!file} onClick={transcribe}><Mic size={15} /> Trascrivi</button>}
    </>}>
    <div className="small muted">{model.name} · Trascrizione locale</div>
    <label className="col"><span>File audio</span>
      <input type="file" className="input" accept="audio/*,.wav,.mp3,.flac,.m4a,.aac,.wma" disabled={running}
        onChange={(event) => {
          setFile(event.target.files[0] || null); setText(''); setError(''); setCopied(false)
        }} />
    </label>
    {running && <div className="row small muted" role="status"><LoaderCircle size={16} className="spin" /> Trascrizione in corso…</div>}
    {error && <div className="small" role="alert">{error}</div>}
    {text && <div className="document-excerpt">{text}</div>}
  </Modal>
}
