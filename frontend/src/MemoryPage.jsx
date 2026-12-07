import { useEffect, useState } from 'react'
import { Brain, LoaderCircle, Pencil, Pin, PinOff, Plus, Search, Trash2 } from 'lucide-react'
import { api, timeAgo } from './api'
import { useApp } from './store'
import { Loading, Modal } from './ui'

function ScopePicker({ value, onChange, projects, filter = false }) {
  const missing = value && value !== '*' && !projects.some((p) => p.id === value)
  return (
    <select className="input" value={value} onChange={(e) => onChange(e.target.value)}
      aria-label={filter ? 'Filtra per ambito' : 'Ambito del ricordo'}>
      {filter && <option value="*">Tutti gli ambiti</option>}
      <option value="">Memoria globale</option>
      {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
      {missing && <option value={value}>Progetto eliminato</option>}
    </select>
  )
}

function MemoryEditor({ entry, projects, onClose, onSaved }) {
  const [text, setText] = useState(entry.content)
  const [project, setProject] = useState(entry.project_id || '')
  const [pinned, setPinned] = useState(Boolean(entry.pinned))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const save = async () => {
    setBusy(true); setError('')
    const body = { content: text, pinned }
    if (!entry.id || project !== (entry.project_id || '')) body.project_id = project || null
    try {
      if (entry.id) await api.put(`/api/memories/${entry.id}`, body)
      else await api.post('/api/memories', body)
      onSaved()
    } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  return (
    <Modal title={entry.id ? 'Modifica ricordo' : 'Nuovo ricordo'} onClose={() => { if (!busy) onClose() }} width={620}
      footer={<><button className="btn" onClick={onClose} disabled={busy}>Annulla</button>
        <button className="btn primary" onClick={save} disabled={!text.trim() || busy}>Salva ricordo</button></>}>
      <label className="col">Ricordo
        <textarea className="textarea" autoFocus rows={5} maxLength={4000} value={text} onChange={(e) => setText(e.target.value)} />
      </label>
      <label className="col">Ambito
        <ScopePicker value={project} onChange={setProject} projects={projects} />
      </label>
      <label className="row"><input type="checkbox" checked={pinned} onChange={(e) => setPinned(e.target.checked)} />
        Dai priorità a questo ricordo nel contesto della chat
      </label>
      {error && <div role="alert" className="small">{error}</div>}
    </Modal>
  )
}

export default function MemoryPage({ projectId, selectedId }) {
  const { projects, toast, nav } = useApp()
  const [entries, setEntries] = useState(null)
  const [scope, setScope] = useState(projectId || '*')
  const [query, setQuery] = useState('')
  const [editing, setEditing] = useState(null)
  const selected = editing || entries?.find((item) => item.id === selectedId)
  const closeEditor = () => {
    if (selectedId) nav(projectId ? `/memory/${encodeURIComponent(projectId)}` : '/memory')
    else setEditing(null)
  }
  const [results, setResults] = useState(null)
  const [searching, setSearching] = useState(false)
  const load = () => api.get('/api/memories').then((items) => {
    setEntries(items)
    setResults(null)
  }).catch((e) => toast(e.message, 'error'))
  useEffect(() => { load() }, []) // eslint-disable-line
  const term = query.trim()
  const byScope = entries?.filter((item) => scope === '*' || (item.project_id || '') === scope)
  const literal = byScope?.filter((item) => item.content.toLocaleLowerCase().includes(term.toLocaleLowerCase()))
  const submitted = results?.scope === scope && results?.term === term ? results.matches : null
  const byId = submitted && new Map(byScope?.map((item) => [item.id, item]))
  const shown = submitted ? [
    ...submitted.filter((item) => byId.has(item.id)).map((item) => ({ ...byId.get(item.id), semantic: item.semantic })),
    ...literal.filter((item) => !submitted.some((match) => match.id === item.id)),
  ] : literal
  const search = async (e) => {
    e.preventDefault()
    if (!term || searching) return
    setSearching(true)
    try {
      const params = new URLSearchParams({ q: term, scope })
      const matches = await api.get(`/api/memories/search?${params}`)
      setResults({ term, scope, matches })
    } catch (error) {
      toast(error.message, 'error')
    } finally { setSearching(false) }
  }
  const update = async (item, remove) => {
    try {
      const path = `/api/memories/${item.id}`
      if (remove) {
        if (!confirm('Eliminare questo ricordo?')) return
        await api.del(path)
      } else {
        await api.put(path, { pinned: !item.pinned })
      }
      load()
    } catch (e) { toast(e.message, 'error') }
  }
  return (
    <div className="page"><div className="page-inner" style={{ maxWidth: 860 }}>
      <div className="row"><h1 className="page-h1 grow">Memoria</h1>
        <button className="btn primary" onClick={() => setEditing({ content: '', project_id: scope === '*' ? '' : scope })}>
          <Plus size={15} /> Nuovo ricordo
        </button>
      </div>
      <p className="page-sub">I ricordi globali sono disponibili in tutte le chat. Quelli di progetto sono disponibili soltanto nelle chat del progetto.</p>
      <form className="row" style={{ marginBottom: 18, flexWrap: 'wrap' }} onSubmit={search}>
        <ScopePicker filter value={scope} onChange={setScope} projects={projects} />
        <input className="input grow" type="search" maxLength={4000} aria-label="Cerca ricordi"
          placeholder="Cerca ricordi…" value={query} onChange={(e) => setQuery(e.target.value)} />
        <button type="submit" className="btn" disabled={!term || searching || !entries}>
          {searching ? <LoaderCircle size={14} className="spin" /> : <Search size={14} />} Cerca per significato
        </button>
      </form>
      {!entries && <Loading />}
      {shown?.length === 0 && <div className="empty"><Brain size={30} />Nessun ricordo in questa vista.</div>}
      {shown?.length > 0 && <div className="card">
        {shown.map((item) => (
          <div className="list-row" key={item.id}>
            <div className="grow" style={{ minWidth: 0 }}>
              <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{item.content}</div>
              <div className="tiny muted row" style={{ gap: 8, flexWrap: 'wrap', marginTop: 6 }}>
                <span>{item.project_name || (item.project_id ? 'Progetto eliminato' : 'Globale')}</span>
                <span>{item.source === 'assistant' ? 'Dal modello' : 'Da te'}</span>
                {item.semantic && <span className="badge outline">Per significato</span>}
                <span>{timeAgo(item.created)}</span>
                {item.source_chat_id && <button className="btn sm ghost" onClick={() => nav(`/c/${item.source_chat_id}`)}>{item.source_chat_title || 'Apri chat di origine'}</button>}
              </div>
            </div>
            <div className="row">
              <button className={`icon-btn sm ${item.pinned ? 'on' : ''}`} title={item.pinned ? 'Togli priorità' : 'Dai priorità'} onClick={() => update(item, false)}>
                {item.pinned ? <PinOff size={14} /> : <Pin size={14} />}
              </button>
              <button className="icon-btn sm" title="Modifica ricordo" onClick={() => setEditing(item)}><Pencil size={14} /></button>
              <button className="icon-btn sm" title="Elimina ricordo" onClick={() => update(item, true)}><Trash2 size={14} /></button>
            </div>
          </div>
        ))}
      </div>}
      {selected && <MemoryEditor entry={selected} projects={projects} onClose={closeEditor}
        onSaved={() => { closeEditor(); if (!selectedId) load(); toast('Ricordo salvato') }} />}
    </div></div>
  )
}
