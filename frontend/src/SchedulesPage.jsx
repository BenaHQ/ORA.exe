import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlarmClock, CalendarClock, CircleAlert, CircleCheck, Pencil, Play, Plus, Trash2 } from 'lucide-react'
import { useApp } from './store'
import { api, timeAgo } from './api'
import { Field, Loading, Modal, ProviderIcon, Seg, Switch } from './ui'
import { PERMISSION_MODES } from './Composer'
import { engineLabel, findLocalModel, isChatModel, localSelection, localValue } from './localModels'
import { apiSelection } from './endpoints'

const DAYS = ['Lun', 'Mar', 'Mer', 'Gio', 'Ven', 'Sab', 'Dom']
const DAY_NAMES = ['lunedì', 'martedì', 'mercoledì', 'giovedì', 'venerdì', 'sabato', 'domenica']
const KINDS = [
  { value: 'daily', label: 'Ricorrente' },
  { value: 'interval', label: 'A intervalli' },
  { value: 'once', label: 'Una volta' },
]
const EXAMPLES = [
  { name: 'Rassegna del mattino', prompt: 'Cerca sul web le novità più importanti di oggi su llama.cpp e sui modelli GGUF e riassumile in 5 punti con le fonti.', schedule: { kind: 'daily', time: '08:30', days: [0, 1, 2, 3, 4] } },
  { name: 'Riepilogo settimanale', prompt: 'Rileggi i file modificati questa settimana nella cartella di lavoro e scrivi un riepilogo di cosa è cambiato e cosa resta da fare.', schedule: { kind: 'daily', time: '17:00', days: [4] } },
  { name: 'Controllo periodico', prompt: 'Controlla che la cartella di lavoro non contenga file temporanei dimenticati ed elencali, senza cancellarli.', schedule: { kind: 'interval', minutes: 240 } },
]

const fmtWhen = (ts) => ts ? new Date(ts * 1000).toLocaleString('it-IT', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'

export function describeSchedule(s) {
  if (!s) return ''
  if (s.kind === 'once') return `Una volta, ${fmtWhen(new Date(s.at).getTime() / 1000)}`
  if (s.kind === 'interval') {
    const m = s.minutes || 0
    return m % 60 === 0 ? `Ogni ${m / 60 === 1 ? 'ora' : `${m / 60} ore`}` : `Ogni ${m} minuti`
  }
  const days = s.days || []
  const when = days.length === 0 || days.length === 7 ? 'Ogni giorno'
    : days.join() === '0,1,2,3,4' ? 'Nei giorni feriali'
      : days.length === 1 ? `Ogni ${DAY_NAMES[days[0]]}` : days.map((d) => DAYS[d]).join(', ')
  return `${when} alle ${s.time}`
}

/* Elenco piatto dei modelli selezionabili, con il valore delle opzioni da salvare. */
function useModelChoices() {
  const { models, strataModels, extensaModels, endpoints, providers } = useApp()
  return useMemo(() => {
    const out = []
    for (const m of models.filter(isChatModel)) out.push({ key: localValue('llamacpp', m.id), group: 'Locale · llama.cpp', label: m.name, icon: 'local', patch: { model: localValue('llamacpp', m.id) } })
    for (const m of strataModels) out.push({ key: localValue('strata', m.id), group: 'Locale · Strata', label: m.name, icon: 'local', patch: { model: localValue('strata', m.id) } })
    for (const m of extensaModels) out.push({ key: localValue('extensa', m.id), group: 'Locale · Extensa', label: m.name, icon: 'local', patch: { model: localValue('extensa', m.id) } })
    for (const e of endpoints) for (const id of e.models) out.push({ key: `api:${e.id}:${id}`, group: `API · ${e.name}`, label: id, icon: 'api', patch: { model: `api:${e.id}:${id}` } })
    for (const p of providers.filter((x) => x.installed)) {
      const entries = p.models?.length ? p.models : [{ id: '', label: 'Predefinito', efforts: [] }]
      for (const entry of entries) {
        out.push({ key: `cli:${p.id}|${entry.id}`, group: `CLI · ${p.name}`, label: entry.label || entry.id || 'Predefinito', icon: p.id, cli: { id: p.id, model: entry.id, efforts: entry.efforts || [] } })
      }
    }
    return out
  }, [models, strataModels, extensaModels, endpoints, providers])
}

function choiceKey(options) {
  const m = options?.model || ''
  if (m.startsWith('cli:')) return `${m}|${options.cli?.[m.slice(4)]?.model || ''}`
  return m
}

export function useModelLabel() {
  const app = useApp()
  return useCallback((options) => {
    const m = options?.model || ''
    const local = localSelection(m)
    if (local) {
      return `${findLocalModel(app, local)?.name || local.modelId} · ${engineLabel(local.engine)}`
    }
    const remote = apiSelection(m, app.endpoints)
    if (remote) return `${remote.endpoint?.name || 'API'} · ${remote.modelId}`
    if (m.startsWith('cli:')) {
      const p = app.providers.find((x) => x.id === m.slice(4))
      const entry = p?.models?.find((x) => x.id === options.cli?.[m.slice(4)]?.model)
      return entry ? `${p.name} · ${entry.label}` : p?.name || m
    }
    return 'Modello non scelto'
  }, [app])
}

function iconFor(model) {
  if ((model || '').startsWith('local:')) return 'local'
  if ((model || '').startsWith('api:')) return 'api'
  return (model || '').slice(4) || 'local'
}

function defaultAt() {
  const d = new Date(Date.now() + 3600_000)
  d.setMinutes(0, 0, 0)
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function ScheduleEditor({ task, initial, onClose, onSaved }) {
  const app = useApp()
  const { options, engine, projects, toast } = app
  const choices = useModelChoices()
  const startOptions = task?.options || (() => {
    const model = options.model === 'local' ? localValue(engine.engine, engine.model_id) : options.model
    return { ...options, model, planning: undefined }
  })()
  const [name, setName] = useState(task?.name || initial?.name || '')
  const [prompt, setPrompt] = useState(task?.prompt || initial?.prompt || '')
  const [projectId, setProjectId] = useState(task?.project_id || initial?.project_id || '')
  const [key, setKey] = useState(choiceKey(startOptions))
  const [effort, setEffort] = useState(() => {
    const m = startOptions.model || ''
    return m.startsWith('cli:') ? startOptions.cli?.[m.slice(4)]?.effort || '' : ''
  })
  const [permission, setPermission] = useState(startOptions.permission_mode || 'auto')
  const base = task?.schedule || initial?.schedule || { kind: 'daily', time: '09:00', days: [] }
  const [kind, setKind] = useState(base.kind)
  const [time, setTime] = useState(base.time || '09:00')
  const [days, setDays] = useState(base.days || [])
  const [at, setAt] = useState(base.at || defaultAt())
  const [every, setEvery] = useState(() => base.minutes ? (base.minutes % 60 === 0 ? base.minutes / 60 : base.minutes) : 1)
  const [unit, setUnit] = useState(() => base.minutes && base.minutes % 60 !== 0 ? 'min' : 'h')
  const [busy, setBusy] = useState(false)
  const choice = choices.find((c) => c.key === key)
  const groups = [...new Set(choices.map((c) => c.group))]
  const project = projects.find((p) => p.id === projectId)
  const cliBlocked = Boolean(project?.folder_policy && key.startsWith('cli:'))

  const schedule = kind === 'once' ? { kind, at }
    : kind === 'interval' ? { kind, minutes: unit === 'h' ? Number(every) * 60 : Number(every) }
      : { kind, time, days }

  const save = async () => {
    if (!choice) { toast('Scegli il modello che eseguirà l’attività.', 'error'); return }
    let opts = { ...startOptions, permission_mode: permission }
    delete opts.planning
    if (choice.cli) {
      const efforts = choice.cli.efforts
      opts = { ...opts, model: `cli:${choice.cli.id}`, cli: { ...(opts.cli || {}), [choice.cli.id]: { model: choice.cli.model, effort: efforts.includes(effort) ? effort : '' } } }
    } else opts = { ...opts, ...choice.patch }
    const body = { name, prompt, options: opts, schedule }
    if (projectId) body.project_id = projectId
    else if (task) body.clear_project = true
    setBusy(true)
    try {
      const saved = task ? await api.put(`/api/schedules/${task.id}`, body) : await api.post('/api/schedules', body)
      toast(task ? 'Attività aggiornata' : `Attività pianificata · prossima esecuzione ${fmtWhen(saved.next_run)}`)
      onSaved?.(saved)
      onClose()
    } catch (e) { toast(e.message, 'error') } finally { setBusy(false) }
  }

  return (
    <Modal title={task ? 'Modifica attività' : 'Nuova attività pianificata'} onClose={onClose} width={620} className="modal-fixed-actions"
      footer={<>
        <button className="btn" onClick={onClose}>Annulla</button>
        <button className="btn primary" disabled={busy || !name.trim() || !prompt.trim() || cliBlocked} onClick={save}>
          <CalendarClock size={15} /> {task ? 'Salva' : 'Pianifica'}
        </button>
      </>}>
      <div className="col" style={{ gap: 14 }}>
        <Field label="Nome"><input className="input" value={name} maxLength={120} autoFocus={!task}
          placeholder="Es. Rassegna del mattino" onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="Cosa deve fare" hint="Il prompt viene inviato in una nuova chat a ogni esecuzione.">
          <textarea className="textarea" rows={5} value={prompt} onChange={(e) => setPrompt(e.target.value)}
            placeholder="Descrivi il compito come faresti in chat…" /></Field>
        <div className="grid cols-2" style={{ gap: 12 }}>
          <Field label="Modello">
            <select className="input" value={choice ? key : ''} onChange={(e) => setKey(e.target.value)}>
              {!choice && <option value="">Scegli un modello…</option>}
              {groups.map((g) => <optgroup key={g} label={g}>
                {choices.filter((c) => c.group === g).map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
              </optgroup>)}
            </select>
          </Field>
          {choice?.cli && choice.cli.efforts.length > 0 ? (
            <Field label="Effort">
              <select className="input" value={effort} onChange={(e) => setEffort(e.target.value)}>
                <option value="">Predefinito</option>
                {choice.cli.efforts.map((x) => <option key={x} value={x}>{x}</option>)}
              </select>
            </Field>
          ) : (
            <Field label="Permessi" hint={PERMISSION_MODES.find((m) => m.id === permission)?.desc}>
              <select className="input" value={permission} onChange={(e) => setPermission(e.target.value)}>
                {PERMISSION_MODES.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
              </select>
            </Field>
          )}
        </div>
        <Field label="Progetto" hint="Le chat create usano istruzioni, documenti e cartella del progetto.">
          <select className="input" value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            <option value="">Nessun progetto</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </Field>
        {cliBlocked && <div className="small row" style={{ color: 'var(--warning)' }}><CircleAlert size={15} /> Il progetto usa i permessi cartella: scegli un modello locale o API.</div>}
        <div className="schedule-when card pad col" style={{ gap: 12 }}>
          <Seg value={kind} options={KINDS} onChange={setKind} />
          {kind === 'daily' && <>
            <div className="row" style={{ gap: 6, flexWrap: 'wrap' }} role="group" aria-label="Giorni della settimana">
              {DAYS.map((d, i) => {
                const on = days.length === 0 || days.includes(i)
                return <button key={d} type="button" aria-pressed={on} className={`day-chip ${on ? 'on' : ''}`}
                  onClick={() => {
                    const current = days.length === 0 ? [0, 1, 2, 3, 4, 5, 6] : days
                    const next = current.includes(i) ? current.filter((x) => x !== i) : [...current, i].sort()
                    setDays(next.length === 7 ? [] : next.length === 0 ? current : next)
                  }}>{d}</button>
              })}
              <div className="grow" />
              <label className="row small muted" style={{ gap: 8 }}>alle
                <input className="input" type="time" value={time} onChange={(e) => setTime(e.target.value)} style={{ width: 120 }} /></label>
            </div>
          </>}
          {kind === 'interval' && <div className="row small" style={{ gap: 8 }}>Ogni
            <input className="input" type="number" min={unit === 'h' ? 1 : 5} value={every} onChange={(e) => setEvery(e.target.value)} style={{ width: 90 }} />
            <select className="input" value={unit} onChange={(e) => setUnit(e.target.value)} style={{ width: 110 }}>
              <option value="h">ore</option><option value="min">minuti</option>
            </select></div>}
          {kind === 'once' && <input className="input" type="datetime-local" value={at} onChange={(e) => setAt(e.target.value)} style={{ maxWidth: 260 }} />}
          <div className="tiny muted">{describeSchedule(schedule)}. Lumen deve essere in esecuzione (anche solo nella tray): se era chiuso, l’esecuzione persa parte una volta alla riapertura.</div>
        </div>
      </div>
    </Modal>
  )
}

export default function SchedulesPage() {
  const { nav, toast, refreshChats } = useApp()
  const label = useModelLabel()
  const [tasks, setTasks] = useState(null)
  const [editing, setEditing] = useState(null)
  const load = useCallback(() => api.get('/api/schedules').then(setTasks).catch((e) => toast(e.message, 'error')), [toast])
  useEffect(() => {
    load()
    const t = setInterval(load, 30_000)
    return () => clearInterval(t)
  }, [load])

  const runNow = async (task) => {
    try {
      const { chat_id: id } = await api.post(`/api/schedules/${task.id}/run`)
      refreshChats(); nav(`/c/${id}`)
    } catch (e) { toast(e.message, 'error'); load() }
  }
  const toggle = async (task, enabled) => {
    try { await api.put(`/api/schedules/${task.id}`, { enabled }); load() } catch (e) { toast(e.message, 'error') }
  }
  const remove = async (task) => {
    if (!confirm(`Eliminare l’attività “${task.name}”? Le chat già create restano.`)) return
    try { await api.del(`/api/schedules/${task.id}`); load() } catch (e) { toast(e.message, 'error') }
  }

  return (
    <div className="page"><div className="page-inner">
      <div className="row skill-page-head"><div className="grow"><div className="page-h1">Attività pianificate</div></div>
        <button className="btn primary" onClick={() => setEditing({})}><Plus size={15} /> Nuova attività</button></div>
      <p className="page-sub">Prompt che partono da soli a un orario o a intervalli regolari. Ogni esecuzione apre una nuova chat, che trovi nella barra laterale e in <b>Attività delle chat</b> se serve un’approvazione.</p>
      {!tasks && <Loading />}
      {tasks?.length === 0 && <>
        <div className="empty"><AlarmClock size={30} /><div>Nessuna attività pianificata.</div></div>
        <div className="section-title">Da dove iniziare</div>
        <div className="grid cols-3">
          {EXAMPLES.map((ex) => (
            <button key={ex.name} className="card pad col schedule-example" style={{ gap: 6, textAlign: 'left' }} onClick={() => setEditing({ initial: ex })}>
              <div className="row" style={{ fontWeight: 600 }}><CalendarClock size={15} style={{ color: 'var(--primary)' }} /> {ex.name}</div>
              <div className="tiny muted">{describeSchedule(ex.schedule)}</div>
              <div className="small muted schedule-clamp">{ex.prompt}</div>
            </button>
          ))}
        </div>
      </>}
      <div className="col" style={{ gap: 12 }}>
        {(tasks || []).map((t) => {
          const last = t.runs?.[0]
          return (
            <div key={t.id} className={`card pad col schedule-card ${t.enabled ? '' : 'off'}`} style={{ gap: 10 }}>
              <div className="row">
                <ProviderIcon id={iconFor(t.options?.model)} size={28} />
                <div className="grow" style={{ minWidth: 0 }}>
                  <div className="ellipsis" style={{ fontWeight: 600 }}>{t.name}</div>
                  <div className="tiny muted ellipsis">{describeSchedule(t.schedule)} · {label(t.options)}{t.project_name ? ` · ${t.project_name}` : ''}</div>
                </div>
                <Switch on={t.enabled} onChange={(v) => toggle(t, v)} />
              </div>
              <div className="small muted schedule-clamp">{t.prompt}</div>
              <div className="row tiny muted" style={{ flexWrap: 'wrap', gap: 12 }}>
                <span className="row" style={{ gap: 4 }}><AlarmClock size={13} /> {t.enabled && t.next_run ? `Prossima: ${fmtWhen(t.next_run)}` : t.schedule.kind === 'once' && t.last_run ? 'Completata' : 'In pausa'}</span>
                {last && <button className="btn sm ghost row" style={{ gap: 4 }} title={last.error || 'Apri la chat dell’ultima esecuzione'}
                  disabled={!last.chat_title} onClick={() => nav(`/c/${last.chat_id}`)}>
                  {last.status === 'error' ? <CircleAlert size={13} style={{ color: 'var(--danger)' }} /> : <CircleCheck size={13} style={{ color: 'var(--primary)' }} />}
                  Ultima: {timeAgo(last.started)}{last.trigger === 'missed' ? ' (recuperata)' : last.trigger === 'manual' ? ' (manuale)' : ''}
                  {last.status === 'error' && <span className="ellipsis" style={{ maxWidth: 260 }}> · {last.error}</span>}
                </button>}
                <div className="grow" />
                <button className="btn sm" onClick={() => runNow(t)}><Play size={13} /> Esegui ora</button>
                <button className="btn sm" onClick={() => setEditing({ task: t })}><Pencil size={13} /> Modifica</button>
                <button className="icon-btn sm" title="Elimina attività" aria-label={`Elimina ${t.name}`} onClick={() => remove(t)}><Trash2 size={14} /></button>
              </div>
              {t.runs?.length > 1 && <details className="schedule-runs">
                <summary className="tiny muted">Esecuzioni precedenti ({t.runs.length - 1})</summary>
                {t.runs.slice(1).map((r) => (
                  <button key={r.id} className="list-row tiny" disabled={!r.chat_title} onClick={() => nav(`/c/${r.chat_id}`)}>
                    {r.status === 'error' ? <CircleAlert size={13} style={{ color: 'var(--danger)' }} /> : <CircleCheck size={13} className="muted" />}
                    <span className="grow ellipsis" style={{ textAlign: 'left' }}>{r.chat_title || 'Chat eliminata'}{r.error ? ` · ${r.error}` : ''}</span>
                    <span className="muted">{fmtWhen(r.started)}</span>
                  </button>
                ))}
              </details>}
            </div>
          )
        })}
      </div>
      {editing && <ScheduleEditor task={editing.task} initial={editing.initial} onClose={() => setEditing(null)} onSaved={load} />}
    </div></div>
  )
}
