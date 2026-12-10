import { useEffect, useState } from 'react'
import { ExternalLink, FileDown, FolderOpen, Loader2 } from 'lucide-react'
import { api } from './api'
import { useApp } from './store'

export const OFFICE_FILE = /\.(docx|xlsx|xlsm|pptx|eml|ics)$/i

export function officeApp(path) {
  if (/\.docx$/i.test(path)) return 'Word'
  if (/\.(xlsx|xlsm)$/i.test(path)) return 'Excel'
  if (/\.pptx$/i.test(path)) return 'PowerPoint'
  if (/\.eml$/i.test(path)) return 'Posta'
  if (/\.ics$/i.test(path)) return 'Calendario'
  return 'l’app predefinita'
}

/** Pulsanti per aprire il documento in Office, esportarlo in PDF o mostrarlo nella cartella. */
export function OfficeActions({ chatId, path, compact = false, onExported }) {
  const { toast } = useApp()
  const [busy, setBusy] = useState(false)
  const open = (target) => api.post(`/api/chats/${chatId}/workspace/open-file`, { path: target })
    .catch((e) => toast(e.message, 'error'))
  const exportPdf = async () => {
    setBusy(true)
    try {
      const r = await api.post(`/api/chats/${chatId}/workspace/export-pdf`, { path })
      toast(`PDF salvato: ${r.path}`)
      onExported?.(r.path)
    } catch (e) {
      toast(e.message, 'error')
    } finally {
      setBusy(false)
    }
  }
  const cls = compact ? 'icon-btn sm' : 'btn sm ghost'
  return <>
    <button className={cls} title={`Apri in ${officeApp(path)}`} aria-label={`Apri in ${officeApp(path)}`} onClick={() => open(path)}>
      <ExternalLink size={13} />{!compact && ` Apri in ${officeApp(path)}`}</button>
    {!/\.(eml|ics)$/i.test(path) && <button className={cls} title="Esporta in PDF" aria-label="Esporta in PDF" disabled={busy} onClick={exportPdf}>
      {busy ? <Loader2 size={13} className="spin" /> : <FileDown size={13} />}{!compact && ' PDF'}</button>}
    <button className={cls} title="Mostra nella cartella" aria-label="Mostra nella cartella"
      onClick={() => api.post(`/api/chats/${chatId}/workspace/reveal`, { path }).catch((e) => toast(e.message, 'error'))}>
      <FolderOpen size={13} />{!compact && ' Cartella'}</button>
  </>
}

/** Anteprima fedele di Word, Excel e PowerPoint generata dal backend (HTML statico, senza script). */
export default function OfficePreview({ chatId, path, stamp }) {
  const [state, setState] = useState({ key: null })
  const key = `${chatId}\0${path}\0${stamp ?? ''}`
  useEffect(() => {
    let active = true
    api.get(`/api/chats/${chatId}/workspace/office-preview?path=${encodeURIComponent(path)}`)
      .then((r) => { if (active) setState({ key, html: r.html }) })
      .catch((e) => { if (active) setState({ key, error: e.message }) })
    return () => { active = false }
  }, [chatId, path, key])
  if (state.key !== key) return <div className="tiny muted" style={{ padding: 12 }}>Preparazione dell’anteprima…</div>
  if (state.error) return <div className="small" role="alert" style={{ color: 'var(--danger)', padding: 12 }}>{state.error}</div>
  // sandbox vuoto: niente script né accesso a Lumen; i collegamenti interni (#foglio) funzionano comunque.
  return <iframe title={path} className="artifact-frame office-frame" sandbox="" srcDoc={state.html} />
}
