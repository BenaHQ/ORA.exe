import { useCallback, useEffect, useRef, useState } from 'react'
import { FileArchive, FolderInput, Plug, Puzzle, Sparkles, SquareSlash, Trash2, Download } from 'lucide-react'
import { api, timeAgo } from './api'
import { useApp } from './store'
import { Modal, Switch } from './ui'

const ORIGIN = (o = '') => o === 'claude' ? 'Claude' : o.startsWith('zip:') ? o.slice(4) : o.startsWith('cartella:') ? 'Cartella' : o

function Parts({ p, slugs }) {
  return (
    <div className="row plugin-parts">
      {(p.skills || []).map((s, i) => <span key={`s${s.name}`} className="chip static" title={s.description}><Sparkles size={12} /> /{slugs?.skill_slugs?.[i] || s.name}</span>)}
      {(p.commands || []).map((c, i) => <span key={`c${c.name}`} className="chip static" title={c.description}><SquareSlash size={12} /> /{slugs?.command_slugs?.[i] || c.name}{c.argument_hint ? ` ${c.argument_hint}` : ''}</span>)}
    </div>
  )
}

function FolderDialog({ onClose, onInstall }) {
  const [path, setPath] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e) => {
    e.preventDefault()
    if (!path.trim() || busy) return
    setBusy(true)
    try { await onInstall(path.trim()); onClose() } catch { /* errore già mostrato */ } finally { setBusy(false) }
  }
  return (
    <Modal title="Installa da una cartella" onClose={() => { if (!busy) onClose() }} className="modal-fixed-actions"
      footer={<><button className="btn" disabled={busy} onClick={onClose}>Annulla</button>
        <button className="btn primary" form="plugin-folder" disabled={busy || !path.trim()}>Installa</button></>}>
      <form id="plugin-folder" className="col" onSubmit={submit}>
        <p className="small muted">La cartella deve contenere <span className="mono">.claude-plugin/plugin.json</span>, come i plugin di Claude Code e Cowork.</p>
        <input className="input mono" autoFocus value={path} placeholder="C:\percorso\del\plugin" aria-label="Cartella del plugin" onChange={(e) => setPath(e.target.value)} />
      </form>
    </Modal>
  )
}

export default function PluginsPage() {
  const { toast, nav } = useApp()
  const [data, setData] = useState(null)
  const [busy, setBusy] = useState('')
  const [folderOpen, setFolderOpen] = useState(false)
  const zipRef = useRef(null)
  const load = useCallback(() => api.get('/api/plugins').then(setData).catch((e) => toast(e.message, 'error')), [toast])
  useEffect(() => { load() }, [load])

  const done = (record) => {
    const servers = record.mcp_servers?.length
    toast(`Plugin ${record.name} installato${servers ? ` · ${servers} server MCP da attivare` : ''}`)
    load()
  }
  const installPath = async (path, key = 'folder') => {
    setBusy(key)
    try { done(await api.post('/api/plugins/install', { path })) } catch (e) { toast(e.message, 'error'); throw e } finally { setBusy('') }
  }
  const installZip = async (file) => {
    if (!file) return
    setBusy('zip')
    try {
      const form = new FormData()
      form.append('file', file, file.name)
      done(await api.form('/api/plugins/package', form))
    } catch (e) { toast(e.message, 'error') } finally { setBusy('') }
  }
  const toggle = async (p, enabled) => {
    try { await api.post(`/api/plugins/${p.name}/toggle`, { enabled }); load() } catch (e) { toast(e.message, 'error') }
  }
  const toggleServer = async (name, on) => {
    if (on && !confirm(`Attivare il server MCP “${name}”? Lumen avvierà il comando indicato dal plugin sul tuo PC.`)) return
    try { await api.post('/api/mcp/servers', { name, disabled: !on }); load() } catch (e) { toast(e.message, 'error') }
  }
  const remove = async (p) => {
    if (!confirm(`Rimuovere il plugin “${p.name}”? Vengono eliminate anche le sue skill, i comandi e i server MCP.`)) return
    try { await api.del(`/api/plugins/${p.name}`); toast('Plugin rimosso'); load() } catch (e) { toast(e.message, 'error') }
  }

  const installed = data?.plugins || []
  const available = (data?.discoverable || []).filter((p) => !p.installed)
  return (
    <div className="page"><div className="page-inner">
      <div className="row skill-page-head">
        <div className="grow"><div className="page-h1">Plugin</div></div>
        <input ref={zipRef} type="file" accept=".zip" hidden onChange={(e) => { installZip(e.target.files[0]); e.target.value = '' }} />
        <button className="btn" disabled={Boolean(busy)} onClick={() => zipRef.current?.click()}><FileArchive size={15} /> Importa ZIP</button>
        <button className="btn" disabled={Boolean(busy)} onClick={() => setFolderOpen(true)}><FolderInput size={15} /> Da cartella</button>
      </div>
      <p className="page-sub">Un plugin raccoglie skill, comandi / e server MCP da installare insieme. Lumen usa lo stesso formato di Claude Code e Cowork. I comandi diventano skill che richiami con <b>/</b> nella chat. I server MCP arrivano spenti: li attivi qui o in <button className="btn sm ghost inline-link" onClick={() => nav('/tools')}>Tool e MCP</button>.</p>
      {!data && <div className="tiny muted">Caricamento…</div>}
      {data && installed.length === 0 && <div className="empty"><Puzzle size={30} /><div>Nessun plugin installato.</div></div>}
      <div className="col" style={{ gap: 12 }}>
        {installed.map((p) => (
          <div key={p.name} className={`card pad col plugin-card ${p.enabled ? '' : 'off'}`} style={{ gap: 10 }}>
            <div className="row">
              <Puzzle size={22} style={{ color: 'var(--primary)', flexShrink: 0 }} />
              <div className="grow" style={{ minWidth: 0 }}>
                <div className="ellipsis" style={{ fontWeight: 600 }}>{p.name} {p.version && <span className="tiny muted mono">v{p.version}</span>}</div>
                <div className="tiny muted ellipsis">{[p.author, ORIGIN(p.origin), p.installed && `installato ${timeAgo(p.installed)}`].filter(Boolean).join(' · ')}</div>
              </div>
              <Switch on={p.enabled} onChange={(v) => toggle(p, v)} />
              <button className="icon-btn sm" title="Rimuovi plugin" aria-label={`Rimuovi ${p.name}`} onClick={() => remove(p)}><Trash2 size={14} /></button>
            </div>
            {p.description && <div className="small muted plugin-desc">{p.description}</div>}
            <Parts p={p} slugs={p} />
            {p.missing?.length > 0 && <div className="tiny" style={{ color: 'var(--warning)' }}>Skill rimosse a parte: {p.missing.join(', ')}</div>}
            {p.mcp_status?.length > 0 && <div className="col plugin-mcp">
              {p.mcp_status.map((s) => (
                <div key={s.name} className="row small">
                  <Plug size={14} className="muted" />
                  <span className="grow ellipsis mono" title={p.mcp?.find((m) => m.name === s.name || s.name.endsWith(`-${m.name}`))?.command}>{s.name}</span>
                  {s.present ? <>
                    <span className={`tiny ${s.status === 'running' ? '' : 'muted'}`}>{s.status === 'running' ? 'connesso' : s.status === 'disabled' ? 'spento' : s.status === 'error' ? 'errore' : s.status === 'stopped' ? 'fermo' : 'avvio…'}</span>
                    <Switch on={s.status !== 'disabled'} onChange={(v) => toggleServer(s.name, v)} />
                  </> : <span className="tiny muted">rimosso da Tool e MCP</span>}
                </div>
              ))}
            </div>}
          </div>
        ))}
      </div>
      {available.length > 0 && <>
        <div className="section-title">Dai plugin di Claude su questo PC</div>
        <div className="grid cols-2">
          {available.map((p) => (
            <div key={p.path} className="card pad col" style={{ gap: 8 }}>
              <div className="row">
                <Puzzle size={18} className="muted" />
                <div className="grow ellipsis" style={{ fontWeight: 600 }}>{p.name} {p.version && <span className="tiny muted mono">v{p.version}</span>}</div>
                <button className="btn sm primary" disabled={Boolean(busy)} onClick={() => installPath(p.path, p.path).catch(() => {})}>
                  <Download size={13} /> {busy === p.path ? 'Installo…' : 'Installa'}</button>
              </div>
              {p.description && <div className="small muted plugin-desc">{p.description}</div>}
              <Parts p={p} />
              {p.mcp?.length > 0 && <div className="tiny muted">Server MCP: {p.mcp.map((m) => m.name).join(', ')}</div>}
            </div>
          ))}
        </div>
      </>}
      {folderOpen && <FolderDialog onClose={() => setFolderOpen(false)} onInstall={(path) => installPath(path)} />}
    </div></div>
  )
}
