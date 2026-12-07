import { useEffect, useId, useRef, useState } from 'react'
import { Download, Image as ImageIcon, LoaderCircle } from 'lucide-react'
import { api } from './api'
import { Modal } from './ui'

export default function ImageGenerationDialog({ model, onClose }) {
  const formId = useId()
  const active = useRef(null)
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => () => active.current?.abort(), [])

  const generate = async (event) => {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const request = new AbortController()
    active.current = request
    const seed = form.get('seed')
    setRunning(true); setError(''); setResult(null)
    try {
      const output = await api.post('/api/images/generate', {
        model_id: model.id, prompt: form.get('prompt'),
        width: Number(form.get('width')), height: Number(form.get('height')), steps: Number(form.get('steps')),
        seed: seed === '' ? null : Number(seed),
      }, { signal: request.signal })
      if (!request.signal.aborted) setResult(output)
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

  return <Modal title="Genera immagine" onClose={onClose} className="modal-fixed-actions" width={690}
    footer={<>
      {result && <a className="btn" href={result.image} download={`lumen-${result.seed}.png`}>
        <Download size={15} /> Scarica PNG
      </a>}
      {running
        ? <button className="btn primary" onClick={stop}>Interrompi</button>
        : <button type="submit" form={formId} className="btn primary"><ImageIcon size={15} /> Genera</button>}
    </>}>
    <div className="small muted">{model.name} · Generazione locale</div>
    <form id={formId} className="col" style={{ gap: 12 }} onSubmit={generate}>
      <label className="col">Descrizione dell’immagine
        <textarea name="prompt" className="textarea" rows={3} maxLength={4000} required disabled={running} />
      </label>
      <div className="grid image-generation-options">
        <label className="col">Larghezza
          <input name="width" className="input" type="number" defaultValue={512} min={256} max={1024} step={64} required disabled={running} />
        </label>
        <label className="col">Altezza
          <input name="height" className="input" type="number" defaultValue={512} min={256} max={1024} step={64} required disabled={running} />
        </label>
        <label className="col">Passaggi
          <input name="steps" className="input" type="number" defaultValue={20} min={4} max={50} required disabled={running} />
        </label>
        <label className="col">Seed
          <input name="seed" className="input" type="number" min={0} max={2147483647} placeholder="Casuale" disabled={running} />
        </label>
      </div>
    </form>
    {running && <div className="row small muted" role="status"><LoaderCircle size={16} className="spin" /> Generazione in corso…</div>}
    {error && <div className="small" role="alert">{error}</div>}
    {result && <div className="col" style={{ gap: 6 }}>
      <img className="generated-image" src={result.image} alt="Immagine generata" width={result.width} height={result.height} />
      <div className="tiny muted">PNG · {result.width} × {result.height} · Seed {result.seed}</div>
    </div>}
  </Modal>
}
