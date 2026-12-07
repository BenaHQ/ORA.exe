import { useCallback, useEffect, useRef, useState } from 'react'
import { CircleAlert, CircleCheck, Dumbbell, FilePlus2, FileUp, Pencil, LoaderCircle, Package, Play, ScanSearch, Square, Stethoscope, Trash2 } from 'lucide-react'
import { api, fmtBytes, timeAgo } from './api'
import { useApp } from './store'
import { Field, Loading, Modal, Seg } from './ui'
import DatasetEditor from './DatasetEditor'

const MODELS = ['unsloth/Qwen3-0.6B', 'unsloth/Qwen3-4B-Instruct-2507', 'unsloth/gemma-3-1b-it', 'unsloth/Llama-3.2-1B-Instruct', 'unsloth/Llama-3.2-3B-Instruct']
const DEFAULTS = {
  model: 'unsloth/Qwen3-0.6B', source: 'hf', dataset: '', local_dataset: '', format_type: 'auto', training_type: 'lora',
  load_in_4bit: true, num_epochs: 1, max_steps: 60, learning_rate: 0.0002, batch_size: 2, gradient_accumulation_steps: 4,
  lora_r: 16, lora_alpha: 16, max_seq_length: 2048, title: '',
}
const STATUS = {
  running: { label: 'In corso', icon: LoaderCircle, cls: 'spin' },
  done: { label: 'Completato', icon: CircleCheck },
  error: { label: 'Errore', icon: CircleAlert },
  stopped: { label: 'Fermato', icon: Square },
  interrupted: { label: 'Interrotto (Lumen chiuso)', icon: CircleAlert },
}

function Num({ label, value, onChange, step = 1, min = 0, hint }) {
  return <Field label={label} hint={hint}>
    <input className="input" type="number" step={step} min={min} value={value} onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))} />
  </Field>
}

function TrainForm({ info, onStarted }) {
  const { toast, engine } = useApp()
  const [f, setF] = useState(DEFAULTS)
  const [busy, setBusy] = useState('')
  const [editing, setEditing] = useState(null)
  const fileRef = useRef(null)
  const set = (patch) => setF((prev) => ({ ...prev, ...patch }))
  const upload = async (file) => {
    if (!file) return
    setBusy('upload')
    try {
      const form = new FormData()
      form.append('file', file, file.name)
      const saved = await api.form('/api/finetune/datasets', form)
      set({ source: 'file', local_dataset: saved.name })
      onStarted()
    } catch (e) { toast(e.message, 'error') } finally { setBusy('') }
  }
  const start = async (dryRun) => {
    const loaded = ['ready', 'starting'].includes(engine.status)
    if (!dryRun && !confirm(`Avviare l’addestramento di ${f.model}? Usa la GPU per minuti o ore${loaded ? ' e scarica il modello caricato nella chat' : ''}. Il modello e il dataset di Hugging Face vengono scaricati se non sono già sul PC.`)) return
    setBusy(dryRun ? 'dry' : 'train')
    try {
      const { source, ...rest } = f
      const body = { ...rest, dataset: source === 'hf' ? f.dataset : '', local_dataset: source === 'file' ? f.local_dataset : '', dry_run: dryRun, unload_engine: loaded }
      const job = await api.post('/api/finetune/train', body)
      onStarted(job.id)
    } catch (e) { toast(e.message, 'error') } finally { setBusy('') }
  }
  return (
    <div className="card pad col" style={{ gap: 12 }}>
      <div className="row" style={{ fontWeight: 600 }}><Dumbbell size={16} style={{ color: 'var(--primary)' }} /> Nuovo addestramento</div>
      <div className="grid cols-2" style={{ gap: 12 }}>
        <Field label="Modello di partenza" hint="Id Hugging Face. I modelli unsloth/* sono già ottimizzati.">
          <input className="input mono" list="ft-models" value={f.model} onChange={(e) => set({ model: e.target.value })} />
          <datalist id="ft-models">{MODELS.map((m) => <option key={m} value={m} />)}</datalist>
        </Field>
        <Field label="Nome (facoltativo)">
          <input className="input" value={f.title} placeholder="es. Assistente fatture" onChange={(e) => set({ title: e.target.value })} />
        </Field>
      </div>
      <Field label="Dataset">
        <Seg value={f.source} options={[{ value: 'hf', label: 'Hugging Face' }, { value: 'file', label: 'File sul PC' }]} onChange={(source) => set({ source })} />
      </Field>
      {f.source === 'hf'
        ? <input className="input mono" value={f.dataset} placeholder="utente/nome-dataset (es. mlabonne/FineTome-100k)" aria-label="Dataset Hugging Face" onChange={(e) => set({ dataset: e.target.value })} />
        : <div className="row" style={{ gap: 8 }}>
          <select className="input grow" value={f.local_dataset} aria-label="Dataset caricato" onChange={(e) => set({ local_dataset: e.target.value })}>
            <option value="">Scegli un file…</option>
            {info.datasets.map((d) => <option key={d.name} value={d.name}>{d.name} · {fmtBytes(d.size)}</option>)}
          </select>
          <input ref={fileRef} type="file" hidden accept=".json,.jsonl,.csv,.parquet,.txt" onChange={(e) => { upload(e.target.files[0]); e.target.value = '' }} />
          <button className="btn" disabled={Boolean(busy)} onClick={() => fileRef.current?.click()}><FileUp size={14} /> Carica</button>
          <button className="btn" disabled={!/\.jsonl?$/i.test(f.local_dataset)} title="Guarda e modifica gli esempi (JSONL o JSON)"
            onClick={() => setEditing(f.local_dataset)}><Pencil size={14} /> Modifica</button>
          <button className="btn ghost" title="Crea un dataset vuoto e scrivi gli esempi a mano" onClick={async () => {
            const name = prompt('Nome del nuovo dataset')
            if (!name?.trim()) return
            try { const made = await api.post('/api/finetune/datasets/new', { name }); set({ local_dataset: made.name }); onStarted(); setEditing(made.name) }
            catch (e) { toast(e.message, 'error') }
          }}><FilePlus2 size={14} /> Nuovo</button>
        </div>}
      {editing && <DatasetEditor name={editing} onClose={() => setEditing(null)} onChanged={() => onStarted()} />}
      <div className="grid cols-3" style={{ gap: 12 }}>
        <Field label="Formato">
          <select className="input" value={f.format_type} onChange={(e) => set({ format_type: e.target.value })}>
            {info.formats.map((x) => <option key={x} value={x}>{x === 'auto' ? 'Automatico' : x}</option>)}
          </select>
        </Field>
        <Field label="Metodo">
          <select className="input" value={f.load_in_4bit && f.training_type === 'lora' ? 'qlora' : f.training_type}
            onChange={(e) => set(e.target.value === 'qlora' ? { training_type: 'lora', load_in_4bit: true } : { training_type: e.target.value, load_in_4bit: false })}>
            <option value="qlora">QLoRA (4 bit, meno VRAM)</option>
            <option value="lora">LoRA (16 bit)</option>
            <option value="full">Completo</option>
          </select>
        </Field>
        <Num label="Passi massimi" value={f.max_steps} onChange={(v) => set({ max_steps: v })} hint="0 = tutte le epoche" />
      </div>
      <details className="ft-advanced">
        <summary className="small muted">Parametri avanzati</summary>
        <div className="grid cols-4" style={{ gap: 12, marginTop: 10 }}>
          <Num label="Epoche" value={f.num_epochs} min={1} onChange={(v) => set({ num_epochs: v })} />
          <Num label="Learning rate" value={f.learning_rate} step={0.00001} onChange={(v) => set({ learning_rate: v })} />
          <Num label="Batch" value={f.batch_size} min={1} onChange={(v) => set({ batch_size: v })} />
          <Num label="Accumulo gradienti" value={f.gradient_accumulation_steps} min={1} onChange={(v) => set({ gradient_accumulation_steps: v })} />
          <Num label="LoRA r" value={f.lora_r} min={1} onChange={(v) => set({ lora_r: v })} />
          <Num label="LoRA alpha" value={f.lora_alpha} min={1} onChange={(v) => set({ lora_alpha: v })} />
          <Num label="Contesto (token)" value={f.max_seq_length} min={128} step={128} onChange={(v) => set({ max_seq_length: v })} />
        </div>
      </details>
      <div className="row" style={{ justifyContent: 'flex-end', gap: 8 }}>
        <button className="btn" disabled={Boolean(busy) || !info.available} onClick={() => start(true)} title="Mostra la configurazione risolta senza addestrare">
          <ScanSearch size={14} /> Verifica configurazione</button>
        <button className="btn primary" disabled={Boolean(busy) || !info.available} onClick={() => start(false)}>
          {busy === 'train' ? <LoaderCircle size={14} className="spin" /> : <Play size={14} />} Avvia addestramento</button>
      </div>
    </div>
  )
}

function ExportForm({ job, info, onStarted }) {
  const { toast, engine } = useApp()
  const [checkpoint, setCheckpoint] = useState(job.checkpoints[0]?.path || '')
  const [format, setFormat] = useState('gguf')
  const [quant, setQuant] = useState('q4_k_m')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  if (!job.checkpoints.length) return null
  const go = async () => {
    setBusy(true)
    try {
      const exp = await api.post(`/api/finetune/jobs/${job.id}/export`, { checkpoint, format, quantization: quant, name,
        unload_engine: ['ready', 'starting'].includes(engine.status) })
      onStarted(exp.id)
    } catch (e) { toast(e.message, 'error') } finally { setBusy(false) }
  }
  return (
    <div className="ft-export row">
      <Package size={15} className="muted" />
      <select className="input sm" value={checkpoint} aria-label="Checkpoint" onChange={(e) => setCheckpoint(e.target.value)}>
        {job.checkpoints.map((c) => <option key={c.path} value={c.path}>{c.name}</option>)}
      </select>
      <select className="input sm" value={format} aria-label="Formato" onChange={(e) => setFormat(e.target.value)}>
        {info.export_formats.map((x) => <option key={x} value={x}>{x === 'gguf' ? 'GGUF per Lumen' : x}</option>)}
      </select>
      {format === 'gguf' && <select className="input sm" value={quant} aria-label="Quantizzazione" onChange={(e) => setQuant(e.target.value)}>
        {info.quantizations.map((x) => <option key={x} value={x}>{x}</option>)}
      </select>}
      <input className="input sm grow" value={name} placeholder="Nome del modello" aria-label="Nome del modello esportato" onChange={(e) => setName(e.target.value)} />
      <button className="btn sm primary" disabled={busy} onClick={go}>Esporta</button>
    </div>
  )
}

function JobLog({ jobId, onFinished }) {
  const [job, setJob] = useState(null)
  const [lines, setLines] = useState([])
  const seq = useRef(0)
  const status = useRef(null)
  const box = useRef(null)
  useEffect(() => {
    let alive = true
    let timer
    const tick = async () => {
      try {
        const next = await api.get(`/api/finetune/jobs/${jobId}?after=${seq.current}`)
        if (!alive) return
        if (next.log.length) setLines((prev) => [...prev, ...next.log].slice(-2000))
        seq.current = next.seq
        if (status.current === 'running' && next.status !== 'running') onFinished(next)
        status.current = next.status
        setJob(next)
        if (next.status === 'running') timer = setTimeout(tick, 1200)
      } catch { if (alive) timer = setTimeout(tick, 3000) }
    }
    tick()
    return () => { alive = false; clearTimeout(timer) }
  }, [jobId, onFinished])
  useEffect(() => { const el = box.current; if (el) el.scrollTop = el.scrollHeight }, [lines])
  if (!job) return <Loading />
  return <pre ref={box} className="ft-log">{lines.map((l) => l.text).join('\n') || ' '}</pre>
}

export default function FinetunePage() {
  const { toast, refreshModels, nav } = useApp()
  const [info, setInfo] = useState(null)
  const [open, setOpen] = useState(null)
  const [doctor, setDoctor] = useState(null)
  const load = useCallback(() => api.get('/api/finetune').then(setInfo).catch((e) => toast(e.message, 'error')), [toast])
  useEffect(() => { load() }, [load])
  const started = (id) => { load(); if (id) setOpen(id) }
  const finished = useCallback((job) => {
    load()
    if (job.status === 'done' && job.kind === 'export') { refreshModels?.(); toast('Modello esportato: lo trovi in Modelli') }
    else if (job.status === 'done' && !job.params?.dry_run) toast('Addestramento completato: puoi esportarlo')
    else if (job.status === 'error') toast('Il lavoro si è chiuso con un errore: guarda il log', 'error')
  }, [load, refreshModels, toast])
  const runDoctor = async () => {
    setDoctor({ loading: true })
    try { setDoctor(await api.get('/api/finetune/doctor')) } catch (e) { setDoctor({ ok: false, output: e.message }) }
  }
  const stop = async (job) => { try { await api.post(`/api/finetune/jobs/${job.id}/stop`); load() } catch (e) { toast(e.message, 'error') } }
  const remove = async (job) => {
    if (!confirm(job.kind === 'train' ? `Eliminare “${job.title}” e i suoi checkpoint? I modelli già esportati restano.` : `Togliere “${job.title}” dall’elenco? Il modello esportato resta.`)) return
    try { await api.del(`/api/finetune/jobs/${job.id}`); if (open === job.id) setOpen(null); load() } catch (e) { toast(e.message, 'error') }
  }

  if (!info) return <div className="page"><div className="page-inner"><Loading /></div></div>
  return (
    <div className="page"><div className="page-inner">
      <div className="row skill-page-head">
        <div className="grow"><div className="page-h1">Fine-tuning</div></div>
        <button className="btn" disabled={!info.available} onClick={runDoctor}><Stethoscope size={15} /> Verifica PC</button>
      </div>
      <p className="page-sub">Addestra un modello sui tuoi dati con <b>Unsloth Studio</b>, già installato su questo PC, e poi esportalo in GGUF: compare in <button className="btn sm ghost inline-link" onClick={() => nav('/models')}>Modelli</button> e lo usi in chat come gli altri. Un dataset in stile chat (messaggi utente/assistente) o istruzione/risposta va bene; il formato viene riconosciuto da solo.</p>
      {!info.available && <div className="card pad row small" style={{ gap: 8 }}><CircleAlert size={16} style={{ color: 'var(--warning)' }} /> Unsloth Studio non è installato. Installalo da unsloth.ai e riapri questa pagina.</div>}
      {info.available && <TrainForm info={info} onStarted={started} />}
      {info.jobs.length > 0 && <div className="section-title">Lavori</div>}
      <div className="col" style={{ gap: 10 }}>
        {info.jobs.map((job) => {
          const S = STATUS[job.status] || STATUS.error
          const isOpen = open === job.id
          return (
            <div key={job.id} className="card pad col" style={{ gap: 8 }}>
              <div className="row">
                {job.kind === 'export' ? <Package size={16} className="muted" /> : <Dumbbell size={16} className="muted" />}
                <button className="btn sm ghost grow ellipsis" style={{ justifyContent: 'flex-start', fontWeight: 600 }} aria-expanded={isOpen}
                  onClick={() => setOpen(isOpen ? null : job.id)}>{job.title}</button>
                <span className="tiny muted row" style={{ gap: 4 }}><S.icon size={13} className={S.cls || ''} /> {S.label} · {timeAgo(job.created)}</span>
                {job.status === 'running'
                  ? <button className="btn sm" onClick={() => stop(job)}><Square size={12} /> Ferma</button>
                  : <button className="icon-btn sm" title="Elimina" aria-label={`Elimina ${job.title}`} onClick={() => remove(job)}><Trash2 size={14} /></button>}
              </div>
              {job.kind === 'train' && job.params && <div className="tiny muted mono ellipsis">
                {job.params.model} · {job.params.dataset || job.params.local_dataset} · {job.params.load_in_4bit && job.params.training_type === 'lora' ? 'QLoRA' : job.params.training_type} · r {job.params.lora_r} · {job.params.max_steps ? `${job.params.max_steps} passi` : `${job.params.num_epochs} epoche`}
              </div>}
              {job.kind === 'train' && job.status !== 'running' && <ExportForm job={job} info={info} onStarted={started} />}
              {isOpen && <JobLog key={job.id} jobId={job.id} onFinished={finished} />}
            </div>
          )
        })}
      </div>
      {doctor && <Modal title="Verifica del PC per l’addestramento" width={720} className="modal-fixed-actions" onClose={() => setDoctor(null)}
        footer={<button className="btn primary" onClick={() => setDoctor(null)}>Chiudi</button>}>
        {doctor.loading ? <Loading text="Controllo GPU, driver e librerie…" />
          : <><div className="row small" style={{ gap: 6, marginBottom: 8 }}>{doctor.ok ? <CircleCheck size={15} style={{ color: 'var(--primary)' }} /> : <CircleAlert size={15} style={{ color: 'var(--warning)' }} />} {doctor.ok ? 'Nessun problema trovato.' : 'Sono stati trovati dei problemi.'}</div>
            <pre className="ft-log">{doctor.output}</pre></>}
      </Modal>}
    </div></div>
  )
}
