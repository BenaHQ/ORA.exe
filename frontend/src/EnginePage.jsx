import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Box, Brain, ChevronDown, ChevronRight, Download, Gauge, Image, Layers, LoaderCircle, MemoryStick, Play, Power,
  RotateCcw, Ruler, Save, SlidersHorizontal, Terminal, Zap, CircleAlert, Copy, Check, Info, Bookmark, MoreHorizontal, Pencil, Trash2, Plus,
} from 'lucide-react'
import { useApp } from './store'
import { api, fmtBytes } from './api'
import { Modal, Seg, Slider, Switch, ProviderIcon, Popover, ResizeHandle, useStoredSize } from './ui'
import { chooseLocalModel, isChatModel } from './localModels'
import { unloadModel } from './ModelPicker'
import StrataPlanDialog from './StrataPlanDialog'

const GROUP_ICONS = { memory: MemoryStick, layers: Layers, gauge: Gauge, brain: Brain, image: Image, zap: Zap, ruler: Ruler, sliders: SlidersHorizontal, box: Box }

// Qwen4-35B-A3B legge una lookup table n-gram (PLE) accanto ai pesi: le sue voci valgono solo lì.
// Le build .strata di Qwen4 scaricano da sole la tabella scelta con --ple.
const NATIVE_BUILDS = ['Compact', 'Balanced', 'Ultra']
const hasLookupTable = (model) => Boolean(model?.ngram_ssd) || /^qwen4/.test(model?.meta?.architecture || '')

function fmtCtx(n) { return n >= 1024 ? `${Math.round(n / 1024)}k` : `${n}` }

function ParamInput({ f, value, onChange, model }) {
  if (f.type === 'bool') return <div className="row" style={{ justifyContent: 'flex-end' }}><Switch on={!!value} onChange={onChange} /></div>
  if (f.type === 'select') {
    if (model?.strata_catalog) return <select className="select" aria-label={f.label} value={value ?? ''} onChange={(e) => onChange(e.target.value || null)}>
      <option value="">{f.labels?.[''] || 'Default Strata'}</option>
      {f.options.filter(Boolean).map((o) => <option key={o} value={o}>{f.labels?.[o] || o}</option>)}
    </select>
    const short = !f.labels && f.options.length <= 4 && f.options.every((o) => String(o).length <= 9)
    if (short) return <div className="row" style={{ justifyContent: 'flex-end' }}>
      <Seg value={value ?? ''} options={f.options.map((o) => ({ value: o, label: o === '' ? 'default' : o }))} onChange={onChange} /></div>
    return <select className="select" aria-label={f.label} value={value ?? ''} onChange={(e) => onChange(e.target.value)}>
      {f.options.map((o) => <option key={o} value={o}>{f.labels?.[o] || (o === '' ? 'default (dal modello)' : o)}</option>)}</select>
  }
  if ((f.type === 'int' || f.type === 'float') && f.slider) {
    const max = f.key === 'ctx_size' && model?.meta?.context_length ? Math.min(f.max, model.meta.context_length) : f.max
    return <Slider value={value ?? f.default} min={f.min} max={max} step={f.step} onChange={onChange}
      format={f.key === 'ctx_size' ? (v) => (v === 0 ? 'max' : fmtCtx(v)) : undefined} />
  }
  if (f.type === 'int' || f.type === 'float') {
    return <div className="row" style={{ justifyContent: 'flex-end' }}>
      <input className="num-input" style={{ width: 110 }} type="number" aria-label={f.label}
        placeholder={f.default == null ? 'Predefinito' : undefined} min={f.min} max={f.max} step={f.step} value={value ?? ''}
        onChange={(e) => onChange(e.target.value === '' ? f.default : Number(e.target.value))} /></div>
  }
  const listId = `dl-${f.key}`
  const choices = [...(f.choices || [])]
  if (f.key === 'model_draft' && model) model.drafts.forEach((d) => choices.push(d.path))
  if (f.key === 'mmproj' && model?.mmproj) choices.push(model.mmproj)
  return <>
    <input className={`input ${f.type === 'path' ? 'mono' : ''}`} list={choices.length ? listId : undefined} value={value ?? ''}
      placeholder={f.type === 'path' ? 'percorso del file' : ''} onChange={(e) => onChange(e.target.value)} />
    {choices.length > 0 && <datalist id={listId}>{choices.map((c) => <option key={c} value={c} />)}</datalist>}
  </>
}

function PleTableStatus() {
  const { toast } = useApp()
  const [st, setSt] = useState(null)
  const [confirm, setConfirm] = useState(false)
  const running = st?.download?.status === 'running'
  useEffect(() => {
    let alive = true
    const tick = () => api.get('/api/strata/ple-table').then((s) => { if (alive) setSt(s) }).catch(() => {})
    tick()
    const iv = running ? setInterval(tick, 2000) : null
    return () => { alive = false; if (iv) clearInterval(iv) }
  }, [running])
  if (!st) return null
  const d = st.download
  const act = async (fn) => { try { setSt({ ...st, download: await fn() }) } catch (e) { toast(e.message, 'error') } }
  return (
    <div className="param-info" style={{ marginTop: 0 }}>
      {st.present ? <span><Check size={13} /> Tabella Q8_0 presente: <span className="mono">{st.path}</span></span> : <>
        <div>La tabella Q8_0 non è ancora sul computer: senza, il modello non si avvia con questa scelta.</div>
        {d && d.status !== 'done' && <div className="row" style={{ gap: 8, marginTop: 8 }}>
          <span className="mono">{fmtBytes(d.done)} / {fmtBytes(d.total || st.size)}</span>
          {running && d.speed > 0 && <span>· {fmtBytes(d.speed)}/s</span>}
          {d.error && <span style={{ color: 'var(--danger)' }}>{d.error}</span>}
        </div>}
        <div className="row" style={{ gap: 8, marginTop: 8 }}>
          {!d || ['cancelled', 'error', 'done'].includes(d.status)
            ? <button type="button" className="btn sm" onClick={() => setConfirm(true)}><Download size={13} /> Scarica tabella Q8_0 ({fmtBytes(st.size)})</button>
            : running ? <button type="button" className="btn sm" onClick={() => act(() => api.post(`/api/hub/downloads/${d.id}/pause`))}>Pausa</button>
              : <button type="button" className="btn sm" onClick={() => act(() => api.post(`/api/hub/downloads/${d.id}/resume`))}>Riprendi</button>}
        </div>
      </>}
      {confirm && <Modal title="Scaricare la tabella Q8_0?" onClose={() => setConfirm(false)}
        footer={<><button className="btn" onClick={() => setConfirm(false)}>Annulla</button>
          <button className="btn primary" onClick={() => { setConfirm(false); act(() => api.post('/api/strata/ple-table/download')) }}>Scarica</button></>}>
        <div className="small">File <span className="mono">Qwen4-35B-A3B-PLE-Q8_0.gguf</span>, {fmtBytes(st.size)}, dal repository ufficiale di Strata
          su Hugging Face (<span className="mono">strata-engine/Qwen4-35B-A3B-Strata</span>). Il download si può mettere in pausa e
          riprendere; alla fine viene verificato con l'impronta SHA-256.</div>
      </Modal>}
    </div>
  )
}

function InfoButton({ f, open, toggle }) {
  if (!f.info) return null
  return <button type="button" className={`param-info-btn ${open ? 'on' : ''}`} onClick={toggle}
    aria-expanded={open} aria-label={`Cosa fa: ${f.label}`} title="Cosa fa questa impostazione"><Info size={13} /></button>
}

function Group({ g, fields, params, defaults, set, model, open, toggle }) {
  const Icon = GROUP_ICONS[g.icon] || SlidersHorizontal
  const [info, setInfo] = useState(null)
  const changed = fields.filter((f) => JSON.stringify(params[f.key]) !== JSON.stringify(defaults[f.key])).length
  return (
    <div className="card param-group">
      <div className="pg-head" onClick={toggle}>
        <div className="pg-icon"><Icon size={15} /></div>
        <h4>{g.title}</h4>
        {changed > 0 && <span className="badge green">{changed} modificat{changed === 1 ? 'o' : 'i'}</span>}
        {g.advanced && <span className="badge outline">avanzate</span>}
        {open ? <ChevronDown size={16} className="muted" /> : <ChevronRight size={16} className="muted" />}
      </div>
      {open && <div className="pg-body">
        {fields.map((f) => {
          if (f.requires === 'ngram' && !hasLookupTable(model)) return null
          if (f.when) {
            const [k, op, v] = f.when
            const cur = params[k]
            if (op === '!=' ? cur === v : cur !== v) return null
          }
          const isChanged = JSON.stringify(params[f.key]) !== JSON.stringify(defaults[f.key])
          return (
            <div key={f.key} className={`param ${isChanged ? 'changed' : ''}`}>
              <div>
                <div className="param-label">{f.label}
                  <InfoButton f={f} open={info === f.key} toggle={() => setInfo(info === f.key ? null : f.key)} />
                  {f.flag && <span className="param-flag">{f.flag}</span>}
                  {f.set_key && <span className="param-flag">--set {f.set_key}</span>}</div>
                {f.help && <div className="param-help">{f.help}</div>}
                {model?.strata_catalog && f.type !== 'select' && (params[f.key] == null
                  ? <span className="tiny muted">Default Strata</span>
                  : <button type="button" className="btn ghost sm" onClick={() => set(f.key, null)}>Usa default Strata</button>)}
              </div>
              <ParamInput f={f} value={params[f.key]} model={model} onChange={(v) => set(f.key, v)} />
              {info === f.key && <div className="param-info" role="note">{f.info}</div>}
              {f.key === 'ple_table' && params[f.key] === 'q8' && !NATIVE_BUILDS.includes(model?.variant) && <PleTableStatus />}
            </div>
          )
        })}
        {g.id === 'spec' && model?.drafts?.length > 0 && (
          <div className="row" style={{ padding: '10px 0 4px', flexWrap: 'wrap' }}>
            <span className="small muted">Draft trovati accanto al modello:</span>
            {model.drafts.map((d) => <button key={d.path} className="btn sm" onClick={() => { set('spec_type', d.type); set('model_draft', d.path) }}>
              <Zap size={13} /> Usa {d.type.replace('draft-', '').toUpperCase()}</button>)}
          </div>
        )}
      </div>}
    </div>
  )
}

function StrataInstall({ onDone }) {
  const { toast } = useApp()
  const [st, setSt] = useState(null)
  const [confirm, setConfirm] = useState(false)
  useEffect(() => {
    if (st?.status !== 'running') return
    const iv = setInterval(async () => {
      const s = await api.get('/api/engines/strata/install')
      setSt(s)
      if (s.status !== 'running') { clearInterval(iv); if (s.binary) { toast('Strata installato'); onDone() } }
    }, 1500)
    return () => clearInterval(iv)
  }, [st?.status, onDone, toast])
  return (
    <div className="card pad" style={{ marginBottom: 18 }}>
      <div className="row" style={{ alignItems: 'flex-start', gap: 12 }}>
        <CircleAlert size={18} style={{ color: 'var(--warning)', marginTop: 2 }} />
        <div className="grow">
          <div style={{ fontWeight: 600 }}>Strata non è installato</div>
          <div className="small muted" style={{ margin: '4px 0 12px' }}>
            Lumen usa l'installer ufficiale del progetto (github.com/Niko1221/Strata, licenza MIT): nessun permesso di amministratore,
            installazione nella tua cartella utente. Puoi anche scegliere un binario già presente in Impostazioni.
          </div>
          <button className="btn primary sm" disabled={st?.status === 'running'} onClick={() => setConfirm(true)}>
            {st?.status === 'running' ? <><LoaderCircle size={13} className="spin" /> Installazione…</> : <><Download size={13} /> Installa Strata</>}
          </button>
          {st?.lines?.length > 0 && <div className="logs" style={{ height: 160, marginTop: 12 }}>{st.lines.join('\n')}</div>}
        </div>
      </div>
      {confirm && <Modal title="Installare Strata?" onClose={() => setConfirm(false)}
        footer={<><button className="btn" onClick={() => setConfirm(false)}>Annulla</button>
          <button className="btn primary" onClick={async () => { setConfirm(false); setSt(await api.post('/api/engines/strata/install')) }}>Scarica e installa</button></>}>
        <div className="small">Verrà eseguito lo script ufficiale:</div>
        <div className="cmd-preview">irm https://github.com/Niko1221/Strata/releases/latest/download/install.ps1 | iex</div>
        <div className="small muted">Scarica il terminale di Strata e, al primo avvio, il motore per la tua GPU (CUDA). Serve qualche centinaio di MB.</div>
      </Modal>}
    </div>
  )
}

function paramSummary(p) {
  if (!p) return ''
  const out = []
  if (p.ctx_size != null) out.push(`ctx ${fmtCtx(p.ctx_size)}`)
  if (p.context) out.push(`ctx ${p.context}`)
  if (p.ubatch_size) out.push(`ub ${p.ubatch_size}`)
  if (p.cpu_moe) out.push('cmoe')
  if (p.n_cpu_moe) out.push(`ncmoe ${p.n_cpu_moe}`)
  if (p.moe_cache_mib) out.push(`moe-cache ${p.moe_cache_mib}`)
  if (p.cache_type_k) out.push(`kv ${p.cache_type_k}`)
  if (p.kv) out.push(`kv ${p.kv}`)
  if (p.spec_type && p.spec_type !== 'none') out.push(p.spec_type)
  if (p.ctx) out.push(`ctx ${fmtCtx(Number(p.ctx))}`)
  if (p.dflash) out.push('DFlash2')
  if (p.vram_headroom != null) out.push(`headroom ${p.vram_headroom} MiB`)
  if (p.idle_sleep) out.push(`riposo ${p.idle_sleep} s`)
  if (p.mtp) out.push('MTP')
  if (p.ram_keep_gib != null) out.push(`ram-keep ${p.ram_keep_gib}`)
  return out.join(' · ')
}

// Controlli mostrati nella vista Essenziale: i più usati per ciascun engine.
const ESSENTIAL = {
  llamacpp: ['ctx_size', 'n_gpu_layers', 'flash_attn', 'n_cpu_moe', 'cache_type_k', 'cache_type_v'],
  strata: ['context', 'kv', 'mtp', 'ram_keep_gib', 'expert_cache'],
  extensa: ['ctx', 'dflash', 'vram_headroom', 'idle_sleep'],
}

function stable(value) {
  if (Array.isArray(value)) return `[${value.map(stable).join(',')}]`
  if (value && typeof value === 'object') return `{${Object.keys(value).sort().filter((k) => value[k] !== undefined).map((k) => `${JSON.stringify(k)}:${stable(value[k])}`).join(',')}}`
  return JSON.stringify(value ?? null)
}
const sameParams = (a, b) => Boolean(a && b) && stable(a) === stable(b)

function ago(t) {
  if (!t) return ''
  const days = Math.floor((Date.now() / 1000 - t) / 86400)
  if (days <= 0) return 'Usato oggi'
  if (days === 1) return 'Usato ieri'
  if (days < 30) return `Usato ${days} giorni fa`
  return `Usato il ${new Date(t * 1000).toLocaleDateString('it-IT')}`
}

function PresetMenu({ onRename, onUpdate, onDelete, canUpdate }) {
  const [open, setOpen] = useState(false)
  const run = (fn) => () => { setOpen(false); fn() }
  return <div style={{ position: 'relative' }}>
    <button className="icon-btn sm" aria-label="Altre azioni del preset" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}><MoreHorizontal size={15} /></button>
    <Popover open={open} onClose={() => setOpen(false)} style={{ top: 30, right: 0, width: 230, padding: 6 }}>
      <button className="menu-item" disabled={!canUpdate} onClick={run(onUpdate)}><Save size={15} /> Sovrascrivi con le impostazioni attuali</button>
      <button className="menu-item" onClick={run(onRename)}><Pencil size={15} /> Rinomina</button>
      <div className="menu-sep" />
      <button className="menu-item danger" onClick={run(onDelete)}><Trash2 size={15} /> Elimina</button>
    </Popover>
  </div>
}

function PresetList({ modelId, eid, params, saved, defaultsSaved, onApplied, onReset, naming, setNaming }) {
  const { toast } = useApp()
  const base = `/api/presets/${modelId || '_'}`
  const [presets, setPresets] = useState(null)
  const [name, setName] = useState('')
  const [renaming, setRenaming] = useState(null)
  const reload = () => api.get(`${base}?engine=${eid}`).then(setPresets).catch(() => setPresets([]))
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { setPresets(null); reload() }, [base, eid])
  const act = async (fn, msg) => { try { await fn(); await reload(); if (msg) toast(msg) } catch (e) { toast(e.message, 'error') } }
  const apply = (p) => act(async () => { await api.post(`${base}/${p.id}/apply`); onApplied(p.params) }, `Preset «${p.name}» applicato`)
  const create = () => act(async () => {
    const created = await api.post(`${base}?engine=${eid}`, { name: name.trim(), params })
    await api.post(`${base}/${created.id}/apply`); onApplied(created.params)
    setNaming(false); setName('')
  }, 'Preset salvato')
  const rename = () => act(async () => { await api.put(`${base}/${renaming.id}`, { name: renaming.name.trim() }); setRenaming(null) }, 'Preset rinominato')
  const inUse = presets?.find((p) => sameParams(p.params, saved))
  const recommended = !inUse && defaultsSaved
  return (
    <section className="preset-section">
      <div className="engine-section-head">
        <span className="eyebrow"><Bookmark size={13} /> Preset salvati</span>
        <div className="grow" />
        <button className="btn sm" disabled={!params} onClick={() => { setName(''); setNaming(true) }}><Plus size={14} /> Salva come preset</button>
      </div>
      <div className="card preset-list">
        {presets === null && <div className="small muted" style={{ padding: 12 }}>Caricamento…</div>}
        {presets?.length === 0 && <div className="preset-empty small muted">Nessun preset per questo modello su questo engine. Regola le impostazioni e premi
          «Salva come preset» per ritrovarle con un clic.</div>}
        {presets?.map((p) => {
          const on = inUse?.id === p.id
          return <div key={p.id} className={`preset-row ${on ? 'on' : ''}`}>
            <span className="preset-radio" aria-hidden="true" />
            <div className="grow" style={{ minWidth: 0 }}>
              <div className="preset-name">{p.name}{on && <span className="preset-tag">IN USO</span>}</div>
              <div className="preset-sum mono ellipsis">{paramSummary(p.params) || 'Valori consigliati con piccole modifiche'}</div>
            </div>
            <span className="tiny faint preset-when">{ago(p.used || p.created)}</span>
            {!on && <button className="btn sm" onClick={() => apply(p)}>Applica</button>}
            {on && !sameParams(params, saved) && <button className="btn sm" onClick={() => act(() => api.put(`${base}/${p.id}`, { params }).then(() => onApplied(params)), 'Preset aggiornato')}>Aggiorna</button>}
            <PresetMenu canUpdate={Boolean(params)} onUpdate={() => act(() => api.put(`${base}/${p.id}`, { params }), 'Preset sovrascritto')}
              onRename={() => setRenaming({ id: p.id, name: p.name })}
              onDelete={() => { if (confirm(`Eliminare il preset «${p.name}»?`)) act(() => api.del(`${base}/${p.id}`), 'Preset eliminato') }} />
          </div>
        })}
        <div className={`preset-row ${recommended ? 'on' : ''}`}>
          <span className="preset-radio" aria-hidden="true" />
          <div className="grow" style={{ minWidth: 0 }}>
            <div className="preset-name">Valori consigliati{recommended ? <span className="preset-tag">IN USO</span> : <span className="preset-tag muted">PREDEFINITO</span>}</div>
            <div className="preset-sum small muted">I default di Lumen per questo modello su questo engine.</div>
          </div>
          {!recommended && <button className="btn sm" onClick={onReset}>Applica</button>}
        </div>
      </div>
      {naming && <Modal title="Salva come preset" onClose={() => setNaming(false)}
        footer={<><button className="btn" onClick={() => setNaming(false)}>Annulla</button>
          <button className="btn primary" disabled={!name.trim()} onClick={create}>Salva</button></>}>
        <label className="col small">Nome del preset
          <input className="input" autoFocus value={name} maxLength={80} placeholder="Es. Documenti lunghi"
            onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && name.trim()) create() }} /></label>
        <div className="tiny muted mono" style={{ marginTop: 8 }}>{paramSummary(params)}</div>
      </Modal>}
      {renaming && <Modal title="Rinomina preset" onClose={() => setRenaming(null)}
        footer={<><button className="btn" onClick={() => setRenaming(null)}>Annulla</button>
          <button className="btn primary" disabled={!renaming.name.trim()} onClick={rename}>Rinomina</button></>}>
        <input className="input" autoFocus aria-label="Nuovo nome" value={renaming.name} maxLength={80}
          onChange={(e) => setRenaming({ ...renaming, name: e.target.value })} onKeyDown={(e) => { if (e.key === 'Enter' && renaming.name.trim()) rename() }} />
      </Modal>}
    </section>
  )
}

function Bench({ modelId, canRun }) {
  const { toast } = useApp()
  const [hist, setHist] = useState([])
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (modelId) api.get(`/api/engine/bench?model_id=${modelId}`).then(setHist).catch(() => {}) }, [modelId])
  const run = async () => {
    setBusy(true)
    try { const r = await api.post('/api/engine/bench'); setHist((h) => [...h, r].slice(-12)); toast(`Generazione ${r.gen?.toFixed(1)} tok/s · prefill ${r.prefill?.toFixed(0)} tok/s`) }
    catch (e) { toast(e.message, 'error') }
    setBusy(false)
  }
  const best = Math.max(0, ...hist.map((h) => h.gen || 0))
  return (
    <>
      <div className="section-title"><Gauge size={15} /> Benchmark
        <div className="grow" />
        <button className="btn sm" disabled={!canRun || busy} onClick={run} title={canRun ? '' : 'Carica il modello con questo engine'}>
          {busy ? <LoaderCircle size={13} className="spin" /> : <Play size={13} />} {busy ? 'Misurazione…' : 'Esegui benchmark'}</button>
      </div>
      <div className="small muted" style={{ marginTop: -4, marginBottom: 10 }}>~2000 token in ingresso e 200 in uscita con le impostazioni attive: prova varianti e confronta.</div>
      {hist.length > 0 && <div className="card" style={{ overflow: 'hidden' }}>
        {[...hist].reverse().map((h, i) => (
          <div key={i} className="list-row small">
            <div style={{ width: 92 }}><b style={{ fontFamily: 'var(--font-mono)', color: h.gen === best ? 'var(--primary)' : undefined }}>{h.gen?.toFixed(1)}</b> <span className="tiny muted">tok/s</span></div>
            <div style={{ width: 110 }}><span className="mono">{h.prefill?.toFixed(0)}</span> <span className="tiny muted">prefill</span></div>
            <div style={{ width: 90 }} className="tiny muted">{h.vram ? fmtBytes(h.vram) : ''} VRAM</div>
            <div className="grow tiny muted ellipsis">{h.engine === 'strata' ? 'Strata · ' : ''}{paramSummary(h.params)}</div>
            {h.gen === best && <span className="badge green">migliore</span>}
          </div>
        ))}
      </div>}
    </>
  )
}

export default function EnginePage({ modelId }) {
  const app = useApp()
  const { models, strataModels, strataModelsError, refreshStrataModels, extensaModels, refreshExtensaModels, engine, setEngine, toast, nav } = app
  const [modelsWidth, setModelsWidth] = useStoredSize('lumen-engine-models-w')
  const [engines, setEngines] = useState([])
  const [selectedEngine, setEid] = useState(() => (engine.engine && engine.model_id === modelId ? engine.engine : 'llamacpp'))
  const [profile, setProfile] = useState(null)
  const [openGroups, setOpenGroups] = useState({ context: true, moe: true, model: true, accel: true })
  const [command, setCommand] = useState(null)
  const [logs, setLogs] = useState([])
  const [showLogs, setShowLogs] = useState(true)
  const [copied, setCopied] = useState(false)
  const [rejected, setRejected] = useState(null)
  const [planRequest, setPlanRequest] = useState(null)
  const [naming, setNaming] = useState(false)
  const [mode, setModeState] = useState(() => { try { return localStorage.getItem('lumen-engine-mode') || 'essential' } catch { return 'essential' } })
  const setMode = (m) => { setModeState(m); try { localStorage.setItem('lumen-engine-mode', m) } catch { /* empty */ } }
  const logRef = useRef(null)
  const chatModels = models.filter(isChatModel)
  const nativeModels = strataModels.filter((m) => m.strata_catalog)
  const modelGroups = [{ label: 'Modelli GGUF', items: chatModels }, { label: 'Strata installati', items: nativeModels },
    { label: 'Extensa', items: extensaModels }]
  const localModels = [...chatModels, ...nativeModels, ...extensaModels]
  const model = localModels.find((m) => m.id === modelId)
  const modelAvailable = Boolean(model)
  const nativeEngine = model?.strata_catalog ? 'strata' : model?.engine === 'extensa' ? 'extensa' : null
  const native = nativeEngine === 'strata'
  const eid = nativeEngine || (selectedEngine === 'extensa' ? 'llamacpp' : selectedEngine)
  const eng = engines.find((e) => e.id === eid)
  const profilePath = `/api/profiles/${modelId || '_'}?engine=${eid}`
  const currentProfile = profile?.path === profilePath ? profile : null
  const params = currentProfile?.params
  const preview = params && command?.params === params ? command.text : ''
  const fallbackId = localModels.find((m) => m.id === engine.model_id)?.id
    || (app.loaded.models && (engine.engine !== 'strata' || app.loaded.strataModels) ? localModels[0]?.id : null)

  const loadEngines = () => api.get('/api/engines').then(setEngines)
  useEffect(() => { loadEngines() }, [])
  useEffect(() => { refreshStrataModels(); refreshExtensaModels() }, [refreshStrataModels, refreshExtensaModels])
  useEffect(() => {
    if (!modelId && fallbackId) nav(`/engine/${fallbackId}`)
  }, [modelId, fallbackId, nav])

  useEffect(() => {
    if (modelId && !modelAvailable) return
    const request = new AbortController()
    api.get(profilePath, { signal: request.signal })
      .then((p) => { if (!request.signal.aborted) setProfile({ path: profilePath, params: p, saved: p }) })
      .catch((e) => { if (!request.signal.aborted) toast(e.message, 'error') })
    return () => request.abort()
  }, [modelId, modelAvailable, profilePath, toast])

  const defaults = useMemo(() => Object.fromEntries((eng?.fields || []).map((f) => [f.key, native ? null : f.default])), [eng, native])

  useEffect(() => {
    if (!params) return
    const request = new AbortController()
    const t = setTimeout(() => api.post('/api/engine/preview', { engine: eid, model_id: modelId, params }, { signal: request.signal })
      .then((r) => { if (!request.signal.aborted) setCommand({ params, text: r.command }) }).catch(() => {}), 200)
    return () => { clearTimeout(t); request.abort() }
  }, [params, eid, modelId])

  useEffect(() => {
    let alive = true
    const tick = () => api.get('/api/engine/logs').then((r) => { if (alive) setLogs(r.lines) }).catch(() => {})
    tick()
    const iv = setInterval(tick, engine.status === 'starting' ? 1000 : 3000)
    return () => { alive = false; clearInterval(iv) }
  }, [engine.status])
  useEffect(() => { if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight }, [logs])

  const editProfile = (edit) => setProfile((p) => p?.path === profilePath ? edit(p) : p)
  const set = (k, v) => editProfile((p) => ({ ...p, params: { ...p.params, [k]: v } }))
  const dirty = Boolean(params) && JSON.stringify(params) !== JSON.stringify(currentProfile.saved)
  const isLoaded = engine.model_id === modelId && engine.engine === eid && engine.status !== 'idle'

  const save = async () => {
    try {
      await api.put(profilePath, params)
      editProfile((p) => ({ ...p, saved: params }))
      toast('Profilo salvato')
    } catch (e) { toast(e.message, 'error') }
  }
  const reset = async () => {
    try {
      const defaults = await api.del(profilePath)
      editProfile((p) => ({ ...p, params: defaults, saved: defaults }))
      toast('Impostazioni ripristinate')
    } catch (e) { toast(e.message, 'error') }
  }
  const load = async () => {
    setRejected(null)
    try {
      await api.put(profilePath, params)
      editProfile((p) => ({ ...p, saved: params }))
      const s = await api.post('/api/engine/load', { engine: eid, model_id: eid === 'strata' && !modelId ? null : modelId, params })
      setEngine(s); chooseLocalModel(app, model, eid)
    } catch (e) {
      if (eid === 'strata' && e.status === 422) setRejected({ modelId, message: e.message })
      else toast(e.message, 'error')
    }
  }
  const unload = () => unloadModel(app)

  const fieldsByGroup = (gid) => (eng?.fields || []).filter((f) => f.group === gid)
  const visibleFields = (eng?.fields || []).filter((f) => !(native && f.group === 'model'))
  const isMoe = Boolean(model?.is_moe || model?.meta?.experts)
  const essentialFields = (ESSENTIAL[eid] || []).filter((k) => k !== 'n_cpu_moe' || isMoe)
    .map((k) => visibleFields.find((f) => f.key === k)).filter(Boolean)
  const meta = model?.meta || {}
  const highlighted = preview.split(/(\s+)/).map((p, i) => (/^-{1,2}[a-z]/i.test(p) ? <span key={i} className="flag">{p}</span> : p))

  return (
    <div className="engine-layout" style={modelsWidth ? { '--em-w': `${modelsWidth}px` } : undefined}>
      <ResizeHandle edge="right" label="Ridimensiona l’elenco dei modelli" min={200} max={560}
        getSize={() => document.querySelector('.engine-models')?.getBoundingClientRect().width || 300}
        onResize={setModelsWidth} onReset={() => setModelsWidth(null)} />
      <div className="engine-models">
        {modelGroups.map(({ label, items }) => <section key={label}>
          <div className="sb-label" style={{ padding: '10px 6px' }}>{label}</div>
          {items.map((m) => (
          <div key={m.id} className={`em-item ${m.id === modelId ? 'sel' : ''}`} onClick={() => nav(`/engine/${m.id}`)}>
            <div className="row"><span className="ellipsis grow small" style={{ fontWeight: 500 }}>{m.name}</span>
              {engine.model_id === m.id && engine.status === 'ready' && <span className="dot green" />}
              {engine.model_id === m.id && engine.status === 'starting' && <span className="dot yellow" />}</div>
            <div className="row tiny muted"><span>{fmtBytes(m.size)}</span>{m.quant && <span>· {m.quant}</span>}
              {m.is_moe && <span className="badge violet" style={{ height: 16 }}>MoE</span>}</div>
          </div>
          ))}
          {!items.length && <div className="small muted" style={{ padding: 8 }}>{label === 'Extensa'
            ? (app.loaded.extensaModels ? 'Nessun modello nella cartella models di Extensa.' : 'Caricamento…')
            : label === 'Strata installati'
            ? strataModelsError || (app.loaded.strataModels ? 'Nessun modello Strata installato.' : 'Caricamento…')
            : app.loaded.models ? 'Nessun modello GGUF.' : 'Caricamento…'}</div>}
        </section>)}
      </div>

      <div className="engine-main">
        <div className="engine-inner">
          <div className="row" style={{ margin: '6px 0 18px', flexWrap: 'wrap', gap: 12 }}>
            <div className="grow">
              <div className="page-h1" style={{ margin: 0 }}>Engine e tuning</div>
              <div className="muted small">Ogni modello ricorda le sue impostazioni per ciascun engine.</div>
            </div>
            {nativeEngine ? <span className="badge"><ProviderIcon id={nativeEngine} size={18} /> {nativeEngine === 'strata' ? 'Strata' : 'Extensa'}</span>
              : <Seg value={eid} onChange={(value) => { if (value !== eid) { setProfile(null); setEid(value) } }}
                options={engines.filter((e) => e.id !== 'extensa').map((e) => ({ value: e.id, label: e.name, icon: <ProviderIcon id={e.id} size={18} /> }))} />}
            {eid === 'strata' && <button className="btn sm" disabled={!params || !eng?.binary || Boolean(model?.load_error)}
              onClick={() => setPlanRequest({ model_id: modelId, params })}><Ruler size={14} /> Verifica piano di avvio</button>}
            <button className="btn sm ghost" onClick={() => window.dispatchEvent(new Event('lumen:check-engine-updates'))}>
              Verifica aggiornamenti
            </button>
          </div>

          <select className="select engine-model-select" aria-label="Modello locale" value={model?.id || ''}
            onChange={(e) => nav(`/engine/${e.target.value}`)}>
            <option value="" disabled>Scegli un modello</option>
            {modelGroups.filter(({ items }) => items.length).map(({ label, items }) => <optgroup key={label} label={label}>
              {items.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
            </optgroup>)}
          </select>

          {eng && (
            <div className="card engine-hero">
              <ProviderIcon id={eid} size={44} />
              <div className="grow">
                <div style={{ fontWeight: 600, fontSize: 15 }}>{model ? model.name : modelId ? 'Modello non disponibile' : eid === 'strata' ? 'Catalogo Strata' : 'Nessun modello'}</div>
                <div className="small muted">{eng.description}</div>
                <div className="row" style={{ marginTop: 8, flexWrap: 'wrap', gap: 6 }}>
                  {model && <span className="badge blue">{native ? model.variant : nativeEngine === 'extensa' ? `safetensors · ${model.quant || '—'}` : `GGUF · ${model.quant || '—'}`}</span>}
                  {model?.draft && <span className="badge green">drafter DFlash2</span>}
                  {model && <span className="badge">{fmtBytes(model.size)}</span>}
                  {meta.architecture && <span className="badge outline">{meta.architecture}</span>}
                  {meta.size_label && <span className="badge outline">{meta.size_label}</span>}
                  {meta.context_length && <span className="badge outline">ctx max {fmtCtx(meta.context_length)}</span>}
                  {meta.experts && <span className="badge violet">{meta.experts} expert · {meta.experts_used} attivi</span>}
                  {(model?.mmproj || model?.vision) && <span className="badge blue">visione</span>}
                  {model?.fit && <span className={`badge ${model.fit.level === 'gpu' ? 'green' : model.fit.level === 'hybrid' ? 'yellow' : 'red'}`}>{model.fit.label}</span>}
                </div>
              </div>
              <div className="col" style={{ alignItems: 'flex-end' }}>
                {isLoaded && engine.status === 'ready' && <span className="badge green"><span className="dot green" /> In esecuzione</span>}
                {isLoaded && engine.status === 'starting' && <span className="badge yellow"><LoaderCircle size={11} className="spin" /> Avvio</span>}
                <span className="tiny faint mono">{eng.binary ? eng.binary.split(/[\\/]/).slice(-1)[0] : 'non installato'} · porta {eng.port}</span>
                {eid === 'llamacpp' && eng.binary && (eng.devices?.length
                  ? <span className="tiny" style={{ color: 'var(--primary)' }}>{eng.devices[0].split(':')[0]} · {eng.devices[0].split(':').slice(1).join(':').split('(')[0].trim().replace('NVIDIA GeForce ', '')}</span>
                  : <span className="tiny" style={{ color: 'var(--warning)' }}>nessuna GPU rilevata: solo CPU</span>)}
              </div>
            </div>
          )}

          {eid === 'strata' && eng && !eng.binary && <StrataInstall onDone={loadEngines} />}
          {eid === 'strata' && rejected?.modelId === modelId && <div className="card pad col" role="alert">
            <div className="small">{rejected.message}</div>
            {!native && <div><button className="btn sm" onClick={() => { setProfile(null); setEid('llamacpp') }}>Seleziona llama.cpp</button></div>}
          </div>}
          {isLoaded && engine.diagnostics?.map((d) => (
            <div key={d.title} className="card pad" role="alert"
              style={{ borderColor: d.level === 'error' ? 'var(--danger)' : 'var(--warning)', marginBottom: 14 }}>
              <div className="row" style={{ fontWeight: 600, color: d.level === 'error' ? 'var(--danger)' : 'var(--warning)' }}>
                <CircleAlert size={16} /> {d.title}</div>
              <div className="small" style={{ marginTop: 6, color: 'var(--fg-2)' }}>{d.text}</div>
            </div>
          ))}
          {engine.status === 'error' && engine.error && (
            <div className="card pad" style={{ borderColor: 'var(--danger)', marginBottom: 14 }}>
              <div className="row" style={{ fontWeight: 600, color: 'var(--danger)' }}><CircleAlert size={16} /> L'engine non si è avviato</div>
              <pre className="mono" style={{ whiteSpace: 'pre-wrap', fontSize: 11.5, margin: '8px 0 0', color: 'var(--fg-2)' }}>{engine.error}</pre>
            </div>
          )}

          {params && eng && <div className="engine-toolbar">
            <div className="engine-mode" role="tablist" aria-label="Livello di dettaglio">
              <button role="tab" aria-selected={mode === 'essential'} className={mode === 'essential' ? 'on' : ''} onClick={() => setMode('essential')}>Essenziale</button>
              <button role="tab" aria-selected={mode === 'full'} className={mode === 'full' ? 'on' : ''} onClick={() => setMode('full')}>
                Completo · {visibleFields.length} impostazioni</button>
            </div>
            <span className="small muted">Le impostazioni si salvano per questo modello su {eng.name}.</span>
          </div>}

          <div className="engine-cols">
            <div className="engine-settings">
              {params && eng && <PresetList modelId={modelId} eid={eid} params={params} saved={currentProfile.saved}
                defaultsSaved={sameParams(currentProfile.saved, defaults)} onReset={reset} naming={naming} setNaming={setNaming}
                onApplied={(next) => editProfile((p) => ({ ...p, params: next, saved: next }))} />}

              {params && eng && mode === 'essential' && <>
                <div className="engine-section-head"><span className="eyebrow"><SlidersHorizontal size={13} /> Controlli principali</span></div>
                <Group g={{ id: 'essential', title: 'Le impostazioni che contano di più', icon: 'sliders' }} fields={essentialFields}
                  params={params} defaults={defaults} set={set} model={model} open toggle={() => {}} />
                <button className="btn ghost sm" style={{ alignSelf: 'flex-start' }} onClick={() => setMode('full')}>
                  Mostra tutte le {visibleFields.length} impostazioni <ChevronRight size={14} /></button>
              </>}

              {params && mode === 'full' && eng?.groups.filter((g) => !native || g.id !== 'model').map((g) => (
                <Group key={g.id} g={g} fields={fieldsByGroup(g.id)} params={params} defaults={defaults} set={set} model={model}
                  open={openGroups[g.id] ?? !g.advanced} toggle={() => setOpenGroups((o) => ({ ...o, [g.id]: !(o[g.id] ?? !g.advanced) }))} />
              ))}
            </div>

            <aside className="engine-rail">
              <div className="card rail-card">
                <div className="engine-section-head"><span className="eyebrow"><Terminal size={13} /> Comando generato</span><div className="grow" />
                  <button className="icon-btn sm" title="Copia" aria-label="Copia il comando" disabled={!preview} onClick={() => { navigator.clipboard.writeText(preview); setCopied(true); setTimeout(() => setCopied(false), 1200) }}>
                    {copied ? <Check size={13} /> : <Copy size={13} />}</button></div>
                <div className="cmd-preview">{highlighted}</div>
              </div>
              <div className="card rail-card">
                <Bench modelId={modelId} canRun={isLoaded && engine.status === 'ready'} />
              </div>
              <div className="card rail-card">
                <div className="engine-section-head" style={{ cursor: 'pointer' }} onClick={() => setShowLogs(!showLogs)}>
                  <span className="eyebrow">{showLogs ? <ChevronDown size={13} /> : <ChevronRight size={13} />} Log dell'engine</span>
                  <div className="grow" />{engine.status === 'ready' && <span className="badge green">pronto</span>}</div>
                {showLogs && <div className="logs" ref={logRef}>{logs.length ? logs.join('\n') : 'Nessun log. Carica un modello per vedere l\'output dell\'engine.'}</div>}
              </div>
            </aside>
          </div>
        </div>
        <div className="engine-savebar">
          {model?.load_error ? <span className="small muted grow">{model.load_error}</span>
            : <span className="small grow row" style={{ gap: 8 }}>{dirty
              ? <><span className="dot yellow" /> Modifiche non salvate · valgono dal prossimo caricamento</>
              : <><span className="dot green" /> Impostazioni salvate</>}</span>}
          <button className="btn ghost" disabled={!params} onClick={reset} title="Torna ai valori consigliati"><RotateCcw size={15} /> Consigliati</button>
          <button className="btn" disabled={!params} onClick={() => setNaming(true)}><Bookmark size={15} /> Salva come preset</button>
          <button className="btn" disabled={!dirty} onClick={save}><Save size={15} /> Salva</button>
          {isLoaded && <button className="btn" onClick={unload}><Power size={15} /> Scarica</button>}
          <button className="btn primary" disabled={!params || !eng?.binary || (!modelId && eid === 'llamacpp') || Boolean(model?.load_error)} onClick={load}>
            {engine.status === 'starting' && isLoaded ? <LoaderCircle size={15} className="spin" /> : <Play size={15} />}
            {isLoaded ? (dirty ? 'Salva e ricarica' : 'Ricarica') : 'Carica modello'}
          </button>
        </div>
      </div>
      {planRequest && <StrataPlanDialog request={planRequest} onClose={() => setPlanRequest(null)} />}
    </div>
  )
}
