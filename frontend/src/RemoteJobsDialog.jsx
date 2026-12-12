import { useEffect, useState } from 'react'
import { Copy, RefreshCw, Server } from 'lucide-react'
import { api } from './api'
import Markdown from './Markdown'
import QuestionCard from './QuestionCard'
import RemoteArtifacts from './RemoteArtifacts'
import ToolApproval from './ToolApproval'
import { Modal } from './ui'

const labels = {
  unconfirmed: 'Invio da verificare', waiting: 'In attesa di avvio', running: 'In corso',
  interrupted: 'Da riprendere', stopped: 'Fermata', error: 'Errore', done: 'Completata',
}

export default function RemoteJobsDialog({ chatId, initialPrompt, onClose, onOpenFile }) {
  const endpoint = `/api/chats/${encodeURIComponent(chatId)}/remote-jobs`
  const [jobs, setJobs] = useState([])
  const [selectedId, setSelectedId] = useState('')
  const [target, setTarget] = useState({ host: '', port: 8890 })
  const [connection, setConnection] = useState(null)
  const [project, setProject] = useState('')
  const [model, setModel] = useState('')
  const [prompt, setPrompt] = useState(initialPrompt)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const selected = jobs.find((job) => job.id === selectedId)
  const pending = selected?.status === 'running'

  useEffect(() => {
    const controller = new AbortController()
    api.get(endpoint, { signal: controller.signal }).then((rows) => {
      if (controller.signal.aborted) return
      setJobs(rows)
      setSelectedId(rows[0]?.id || '')
      if (rows[0]) setTarget(rows[0].target)
    }).catch((failure) => { if (!controller.signal.aborted) setError(failure.message) })
    return () => controller.abort()
  }, [endpoint])

  useEffect(() => {
    if (!selectedId || busy || !pending) return
    const controller = new AbortController()
    let timer
    const check = () => api.get(`${endpoint}/${selectedId}`, { signal: controller.signal }).then((value) => {
      if (controller.signal.aborted) return
      setJobs((rows) => rows.map((row) => row.id === value.id ? value : row))
      if (value.status === 'running') timer = setTimeout(check, 3500)
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(failure.message)
    })
    timer = setTimeout(check, 3500)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [endpoint, selectedId, busy, pending])

  const perform = async (label, action) => {
    setError('')
    setBusy(label)
    try { await action() }
    catch (failure) { setError(failure.message) }
    finally { setBusy('') }
  }
  const updateTarget = (patch) => {
    setConnection(null)
    setTarget((previous) => ({ ...previous, ...patch }))
  }
  const connect = (event) => {
    event.preventDefault()
    perform('connection', async () => {
      const info = await api.post(`${endpoint}/connect`, { ...target, host: target.host.trim() })
      setConnection(info)
      setProject('')
      setModel(info.models[0]?.id || '')
    })
  }
  const save = (job) => {
    setJobs((rows) => rows.some((row) => row.id === job.id)
      ? rows.map((row) => row.id === job.id ? job : row) : [job, ...rows])
    setSelectedId(job.id)
  }
  const launch = () => perform('launch', async () => {
    const id = crypto.randomUUID().replaceAll('-', '')
    try {
      save(await api.put(`${endpoint}/${id}`, {
        target: { ...target, host: target.host.trim() }, instance_id: connection.instance_id,
        work: { project_id: project || null, model, prompt: prompt.trim() },
      }))
      setPrompt('')
    } catch (failure) {
      const rows = await api.get(endpoint).catch(() => null)
      const recorded = rows?.find((row) => row.id === id)
      if (recorded) {
        save(recorded)
        setPrompt('')
      }
      throw failure
    }
  })
  const refresh = (id) => perform('refresh', async () => save(await api.get(`${endpoint}/${id}`)))
  const act = (body) => perform(body.action, async () => save(await api.post(`${endpoint}/${selectedId}`, body)))

  return <Modal title="Attività remote" width={720} className="modal-fixed-actions" onClose={onClose}
    footer={<button className="btn" onClick={onClose}>Chiudi</button>}>
    <details className="remote-new" open={jobs.length === 0 || Boolean(prompt) ? true : undefined}>
      <summary>Nuova attività</summary>
      <form className="remote-connect" onSubmit={connect}>
        <label className="col"><span className="small">Host o alias SSH</span>
          <input className="input" value={target.host} required maxLength={180} placeholder="utente@computer" disabled={Boolean(busy)}
            onChange={(event) => updateTarget({ host: event.target.value })} /></label>
        <label className="col"><span className="small">Porta di Lumen</span>
          <input className="input" type="number" min={1} max={65535} value={target.port} required disabled={Boolean(busy)}
            onChange={(event) => updateTarget({ port: event.target.value === '' ? '' : Number(event.target.value) })} /></label>
        <button className="btn" disabled={Boolean(busy)}><Server size={14} /> {busy === 'connection' ? 'Connessione…' : 'Connetti'}</button>
      </form>
      {connection && <div className="col remote-task-form">
        <div className="remote-task-select">
          <label className="col"><span className="small">Progetto remoto</span>
            <select className="input" value={project} disabled={Boolean(busy)} onChange={(event) => setProject(event.target.value)}>
              <option value="">Cartella isolata per questa attività</option>
              {connection.projects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select></label>
          <label className="col"><span className="small">Modello remoto</span>
            <select className="input" value={model} disabled={Boolean(busy)} onChange={(event) => setModel(event.target.value)}>
              {connection.models.length === 0 && <option value="">Nessun modello disponibile</option>}
              {connection.models.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
            </select></label>
        </div>
        <label className="col"><span className="small">Richiesta da inviare</span>
          <textarea className="textarea" rows={4} maxLength={80000} value={prompt} disabled={Boolean(busy)}
            onChange={(event) => setPrompt(event.target.value)} />
        </label>
        <div className="row remote-actions">
          <span className="small muted grow">Il turno userà il progetto e i permessi dell’istanza remota.</span>
          <button className="btn primary" disabled={!prompt.trim() || !model || Boolean(busy)} onClick={launch}>
            {busy === 'launch' ? 'Invio…' : 'Avvia sul remoto'}
          </button>
        </div>
      </div>}
    </details>
    {error && <div className="small" role="alert">{error}</div>}
    {jobs.length > 0 && <label className="col remote-picker"><span className="small">Attività di questa chat</span>
      <select className="input" value={selectedId} disabled={Boolean(busy)} onChange={(event) => {
        setSelectedId(event.target.value)
        setCopied(false)
        setError('')
      }}>
        {jobs.map((job) => <option key={job.id} value={job.id}>
          {job.work.prompt.replace(/\s+/g, ' ').slice(0, 76)} · {labels[job.status]}
        </option>)}
      </select>
    </label>}
    {selected && <div className="col remote-result">
      <div className="row remote-actions">
        <span className="grow small" role="status">{labels[selected.status]}{selected.message ? ` · ${selected.message}` : ''}</span>
        <button className="btn sm" disabled={Boolean(busy)} onClick={() => refresh(selected.id)}>
          <RefreshCw size={13} /> Aggiorna
        </button>
        {selected.status === 'running' && <button className="btn sm danger" disabled={Boolean(busy)} onClick={() => act({ action: 'stop' })}>Interrompi</button>}
        {['interrupted', 'waiting', 'unconfirmed'].includes(selected.status) &&
          <button className="btn sm primary" disabled={Boolean(busy)} onClick={() => act({ action: 'resume' })}>
            {selected.status === 'unconfirmed' ? 'Verifica e avvia' : 'Riprendi'}
          </button>}
      </div>
      {selected.error && <div className="small" role="alert">{selected.error}</div>}
      {selected.approval && <ToolApproval ap={selected.approval} once disabled={Boolean(busy)}
        onDecide={(action) => act({ action, approval_id: selected.approval.id })} />}
      {selected.input && <QuestionCard key={selected.input.id} input={selected.input}
        onReply={(id, answers) => act({ action: 'reply', reply: { id, answers } })} />}
      {selected.text && <div className="remote-answer">
        <Markdown text={selected.text} />
        <button className="btn sm ghost" onClick={() => navigator.clipboard.writeText(selected.text)
          .then(() => setCopied(true)).catch((failure) => setError(failure.message))}>
          <Copy size={13} /> {copied ? 'Copiata' : 'Copia risposta'}
        </button>
      </div>}
      {!pending && selected.files?.length > 0 && <RemoteArtifacts key={selected.id} paths={selected.files}
        endpoint={`${endpoint}/${selected.id}/artifacts`} onOpenFile={onOpenFile} />}
    </div>}
  </Modal>
}
