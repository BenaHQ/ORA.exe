import { useEffect, useState } from 'react'
import { ExternalLink } from 'lucide-react'
import { api } from './api'
import { Modal } from './ui'

const severity = { alta: 'red', media: 'yellow', bassa: 'blue' }

export default function GitHubReviewDialog({ chatId, onClose }) {
  const endpoint = `/api/chats/${encodeURIComponent(chatId)}/git/github-review`
  const [draft, setDraft] = useState(null)
  const [url, setUrl] = useState('')
  const [selected, setSelected] = useState([])
  const [working, setWorking] = useState('')
  const [error, setError] = useState('')
  const loading = draft === null
  const pending = ['running', 'publishing'].includes(draft?.status)

  useEffect(() => {
    if (working || (!loading && !pending)) return
    const controller = new AbortController()
    const load = () => api.get(endpoint, { signal: controller.signal }).then((value) => {
      if (controller.signal.aborted) return
      setDraft(value)
      setUrl((text) => text || value.url || '')
    }).catch((failure) => {
      if (controller.signal.aborted) return
      setError(failure.message)
      setDraft({})
    })
    load()
    const timer = pending ? setInterval(load, 2500) : null
    return () => { controller.abort(); clearInterval(timer) }
  }, [endpoint, loading, pending, working])

  const run = async (event) => {
    event.preventDefault()
    setError('')
    setSelected([])
    setWorking('running')
    try { setDraft(await api.post(endpoint, { url: url.trim() })) }
    catch (failure) { setError(failure.message) }
    finally { setWorking('') }
  }
  const publish = async () => {
    if (!window.confirm(`Pubblicare ${selected.length === 1 ? '1 commento' : `${selected.length} commenti`} sulla pull request #${draft.number}?`)) return
    setError('')
    setWorking('publishing')
    try { setDraft(await api.post(`${endpoint}/publish`, { draft_id: draft.id, indices: selected })) }
    catch (failure) { setError(failure.message) }
    finally { setWorking('') }
  }
  const busy = pending || Boolean(working)
  const canPublish = draft?.status === 'ready' && draft.state === 'open'
  const findings = draft?.findings || []
  const reviewedUrl = draft?.head ? draft.url : null

  return <Modal title="Revisione pull request GitHub" onClose={onClose} className="modal-fixed-actions" width={690}
    footer={<>
      <button className="btn ghost" onClick={onClose}>Chiudi</button>
      {canPublish && <button className="btn primary" disabled={busy || !selected.length} onClick={publish}>
        {working === 'publishing' ? 'Pubblicazione…' : `Pubblica su GitHub${selected.length ? ` (${selected.length})` : ''}`}
      </button>}
    </>}>
    <form className="github-review-form row" onSubmit={run}>
      <label className="col grow">
        <span className="small">Indirizzo della pull request</span>
        <input className="input" type="url" required maxLength={400} value={url}
          placeholder="https://github.com/utente/repository/pull/42" disabled={busy}
          onChange={(event) => setUrl(event.target.value)} />
      </label>
      <button className="btn" disabled={busy || !url.trim()}>{working === 'running' || draft?.status === 'running' ? 'Revisione in corso…' : 'Rivedi'}</button>
    </form>
    {draft === null && <div className="small muted" role="status">Caricamento…</div>}
    {(error || draft?.error) && <div className="small" role="alert">{error || draft.error}</div>}
    {reviewedUrl && <>
      <a className="act-source-link" href={draft.review_url || reviewedUrl} target="_blank" rel="noopener noreferrer">
        <span>#{draft.number} · {draft.title}</span><ExternalLink size={14} />
      </a>
      <div className="tiny muted">{draft.model} · <span className="mono" title={draft.head}>{draft.head.slice(0, 7)}</span>
        {' · '}{draft.reviewed} di {draft.files} file analizzati</div>
      {draft.status === 'published' && <p className="small" role="status">Revisione pubblicata su GitHub.</p>}
      {draft.summary && <p className="small">{draft.summary}</p>}
      {findings.length === 0 && <p className="small muted">Nessuna segnalazione nei file analizzati.</p>}
      {canPublish && findings.some((finding) => finding.publishable) &&
        <p className="small muted">Seleziona le segnalazioni che vuoi pubblicare come commenti nel diff.</p>}
      {findings.map((finding, index) => {
        const checked = selected.includes(index)
        const duplicate = selected.some((item) => item !== index && findings[item]?.path === finding.path &&
          findings[item]?.line === finding.line)
        return <label className="review-finding github-review-finding" key={index}>
          {canPublish && finding.publishable && <input type="checkbox" checked={checked} disabled={busy || duplicate}
            onChange={(event) => setSelected(event.target.checked ? [...selected, index] : selected.filter((item) => item !== index))} />}
          <span className={`badge ${severity[finding.severity]}`}>{finding.severity}</span>
          <span className="grow col">
            <span className="mono tiny muted">{finding.path}{finding.line ? `:${finding.line}` : ''}</span>
            <span className="small">{finding.text}</span>
            {!finding.publishable && <span className="tiny muted">Posizione fuori dalle righe aggiunte del diff.</span>}
          </span>
        </label>
      })}
    </>}
  </Modal>
}
