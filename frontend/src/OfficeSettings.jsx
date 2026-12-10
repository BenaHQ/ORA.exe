import { useEffect, useRef, useState } from 'react'
import { Briefcase, Check, ImageUp, Trash2, X } from 'lucide-react'
import { api } from './api'
import { useApp } from './store'
import { Field, Seg } from './ui'

const THEMES = [
  { value: '', label: 'Automatico' }, { value: 'chiaro', label: 'Chiaro' }, { value: 'aziendale', label: 'Aziendale' },
  { value: 'scuro', label: 'Scuro' }, { value: 'caldo', label: 'Caldo' }, { value: 'verde', label: 'Verde' },
]
const FONTS = ['Calibri', 'Aptos', 'Arial', 'Segoe UI', 'Georgia', 'Garamond', 'Verdana']

/** Stile aziendale applicato a Word, Excel e PowerPoint creati dal modello, più lo stato di Office per i PDF. */
export default function OfficeSettings({ initial, onSave }) {
  const { toast } = useApp()
  const [office, setOffice] = useState(initial || {})
  const [status, setStatus] = useState(null)
  const [logoKey, setLogoKey] = useState(0)
  const fileInput = useRef(null)
  useEffect(() => { api.get('/api/office/status').then(setStatus).catch(() => setStatus({})) }, [])
  const save = async (patch) => {
    try {
      const s = await api.put('/api/settings', { office: patch })
      setOffice(s.office)
      onSave?.(s)
      toast('Stile dei documenti salvato')
    } catch (e) { toast(e.message, 'error') }
  }
  const uploadLogo = async (file) => {
    if (!file) return
    const fd = new FormData()
    fd.append('file', file)
    try {
      setOffice(await api.form('/api/office/logo', fd))
      setLogoKey((n) => n + 1)
      toast('Logo caricato')
    } catch (e) { toast(e.message, 'error') }
  }
  const removeLogo = async () => {
    try { setOffice(await api.del('/api/office/logo')); setLogoKey((n) => n + 1) } catch (e) { toast(e.message, 'error') }
  }
  const accent = /^#?[0-9a-f]{6}$/i.test(office.accent || '') ? `#${office.accent.replace('#', '')}` : '#1f3a5f'
  const apps = status ? [['word', 'Word'], ['excel', 'Excel'], ['powerpoint', 'PowerPoint']] : []
  return <>
    <div className="section-title"><Briefcase size={15} /> Documenti Office</div>
    <div className="small muted" style={{ marginBottom: 10 }}>
      Il modello crea documenti Word, fogli Excel e presentazioni PowerPoint con questo stile: colore, carattere, logo e piè di pagina.
      Lascia vuoto per lo stile predefinito.
    </div>
    <div className="card pad grid" style={{ gap: 14 }}>
      <div className="row" style={{ gap: 14, alignItems: 'flex-start', flexWrap: 'wrap' }}>
        <Field label="Nome dell’azienda o dell’ufficio" hint="Compare nell’intestazione dei documenti Word e nelle proprietà.">
          <input className="input" defaultValue={office.company} placeholder="Es. Studio Rossi" maxLength={120}
            onBlur={(e) => e.target.value !== (office.company || '') && save({ company: e.target.value })} /></Field>
        <Field label="Colore principale" hint="Titoli, intestazioni delle tabelle, diapositive.">
          <div className="row" style={{ gap: 8 }}>
            <input type="color" className="color-input" value={accent} aria-label="Colore principale"
              onChange={(e) => setOffice((o) => ({ ...o, accent: e.target.value.slice(1).toUpperCase() }))}
              onBlur={(e) => save({ accent: e.target.value.slice(1).toUpperCase() })} />
            {office.accent && <button className="btn sm ghost" onClick={() => save({ accent: '' })}><X size={13} /> Predefinito</button>}
          </div>
        </Field>
      </div>
      <Field label="Carattere">
        <Seg value={office.font || ''} onChange={(v) => save({ font: v })}
          options={[{ value: '', label: 'Predefinito' }, ...FONTS.slice(1).map((f) => ({ value: f, label: f }))]} /></Field>
      <Field label="Tema delle presentazioni" hint="Il modello può comunque sceglierne un altro se glielo chiedi.">
        <Seg value={office.theme || ''} onChange={(v) => save({ theme: v })} options={THEMES} /></Field>
      <Field label="Piè di pagina" hint="Per esempio ragione sociale, indirizzo o «Riservato». Compare in Word e nelle diapositive.">
        <input className="input" defaultValue={office.footer} placeholder="Facoltativo" maxLength={200}
          onBlur={(e) => e.target.value !== (office.footer || '') && save({ footer: e.target.value })} /></Field>
      <Field label="Logo" hint="PNG o JPG, meno di 4 MB. In alto a destra nelle diapositive e nell’intestazione di Word.">
        <div className="row" style={{ gap: 10 }}>
          {office.logo
            ? <img key={logoKey} className="office-logo" src={`/api/office/logo?v=${logoKey}`} alt="Logo attuale" />
            : <span className="tiny muted">Nessun logo</span>}
          <input ref={fileInput} type="file" accept=".png,.jpg,.jpeg" hidden onChange={(e) => { uploadLogo(e.target.files?.[0]); e.target.value = '' }} />
          <button className="btn sm" onClick={() => fileInput.current?.click()}><ImageUp size={13} /> {office.logo ? 'Cambia' : 'Carica'}</button>
          {office.logo && <button className="btn sm ghost" onClick={removeLogo}><Trash2 size={13} /> Rimuovi</button>}
        </div>
      </Field>
      {status && <div className="tiny muted row" style={{ gap: 10, flexWrap: 'wrap' }}>
        Esportazione in PDF con Office:
        {apps.map(([key, label]) => <span key={key} className={`badge ${status[key] ? 'green' : 'outline'}`}>
          {status[key] ? <Check size={11} /> : <X size={11} />} {label}</span>)}
      </div>}
    </div>
  </>
}
