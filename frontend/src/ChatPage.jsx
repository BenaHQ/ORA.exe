import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  BookOpen, CalendarClock, CalendarDays, Check, SquareTerminal, ChevronDown, ChevronRight, CircleAlert, Copy, FileCode, GitBranch, Globe, LoaderCircle,
  MemoryStick, Minimize2, Monitor, PanelRight, Pencil, Plug, RefreshCw, Server, Shield, Sparkles, Wrench, X,
  Lightbulb, Code, Search, FileText, History, Image as ImageIcon, Link2, ListChecks, Trash2,
  SquarePen, SearchCheck, FolderOpen, Download, AppWindow, Sheet, Presentation, FileDown, Mail, MoreHorizontal,
} from 'lucide-react'
import { useApp } from './store'
import { api, submitChatTurn } from './api'
import Composer from './Composer'
import ActivityPanel, { DocumentSourceDialog, WorkspaceFileDialog, gitReviewPrompt } from './ActivityPanel'
import OpenInMenu from './OpenInMenu'
import TerminalPanel from './TerminalPanel'
import { ScheduleEditor } from './SchedulesPage'
import { GuardBadge } from './GuardPanel'
import Approval from './ToolApproval'
import RemoteJobsDialog from './RemoteJobsDialog'
import Markdown from './Markdown'
import ModelPicker, { EnginePill, loadModel } from './ModelPicker'
import { Slider, Switch, LogoMark, Modal, ProviderIcon, Popover } from './ui'
import { apiSelection } from './endpoints'
import useChatTurns from './useChatTurns'
import { archiveAssetUrl, indexChatSources } from './chatSources'
import BranchDialog from './BranchDialog'
import { MobileSidebarToggle } from './Sidebar'
import { ChatVersionsDialog, EditMessageDialog } from './RevisionDialogs'
import ChatContextDialog from './ChatContextDialog'
import QueuedTurnsDialog from './QueuedTurnsDialog'
import { ChatExportDialog } from './ChatArchiveDialogs'
import ArtifactPanel, { useArtifacts } from './ArtifactPanel'
import BrowserPanel from './BrowserPanel'
import { inShell, queueAgentOpen } from './NativeBrowser'
import { listen } from '@tauri-apps/api/event'
import { OFFICE_FILE } from './OfficePreview'
import TaskGallery from './TaskGallery'
import { contextInput, formatContextNumber, savedContext } from './contextUsage'
import QuestionCard, { QuestionReceipt } from './QuestionCard'
import { engineLabel, engineListLoaded, findLocalModel, isChatModel, localSelection, localValue } from './localModels'

const TOOL_ICONS = {
  web_search: Search, fetch_url: Globe, knowledge_search: BookOpen, memory_save: MemoryStick, memory_search: MemoryStick,
  load_skill: Sparkles, list_files: FileCode, read_file: FileCode, write_file: Pencil, run_python: Code,
  browser_open: Monitor, browser_snapshot: Monitor, browser_click: Monitor, browser_type: Monitor, browser_scroll: Monitor,
  delete_file: Trash2,
  generate_image: ImageIcon, create_document: FileText, create_spreadsheet: Sheet, create_presentation: Presentation, export_pdf: FileDown,
  edit_spreadsheet: Sheet, fill_template: FileText, template_fields: FileText, create_email_draft: Mail, create_calendar_event: CalendarDays, edit_document: FileText, document_outline: FileText, compare_documents: FileText, compare_spreadsheets: Sheet, edit_presentation: Presentation, edit_pdf: FileText, combine_pdfs: FileText, split_pdf: FileText, pdf_form_fields: FileText,
  commandExecution: Code, fileChange: Pencil, mcpToolCall: Plug, webSearch: Globe,
}
const CLI_TOOL_LABELS = { commandExecution: 'Comando', fileChange: 'Modifica file', mcpToolCall: 'Chiamata MCP', webSearch: 'Ricerca web' }

function argSummary(args) {
  if (!args) return ''
  const v = args.query || args.url || args.path || args.name || args.text || args.code || args.content
  if (v) return String(v).replace(/\s+/g, ' ').slice(0, 90)
  const s = JSON.stringify(args)
  return s === '{}' ? '' : s.slice(0, 90)
}

/* ------------------------------------------------------------------ pezzi del thread */
function Reasoning({ text, live }) {
  const [open, setOpen] = useState(false)
  if (!text) return null
  const show = open || (live && !open && false)
  return (
    <div className="reasoning">
      <button className="reasoning-head" onClick={() => setOpen(!open)}>
        <Lightbulb size={14} />
        <span className={live ? 'shimmer' : ''}>{live ? 'Sta ragionando…' : 'Ragionamento'}</span>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
      </button>
      {(show || open) && <div className="reasoning-body">{text}</div>}
    </div>
  )
}

function ToolCard({ name, label, args, status, result, duration, guard, messageId, jump }) {
  const [disclosure, setDisclosure] = useState({ jump: null, open: false })
  const open = disclosure.jump === jump ? disclosure.open : Boolean(jump)
  const Icon = TOOL_ICONS[name] || (name?.startsWith('mcp__') ? Plug : Wrench)
  const pending = !status
  return (
    <div className={`tool-card ${jump ? 'tool-target' : ''}`} data-message-id={messageId} tabIndex={jump ? -1 : undefined}>
      <div className="tool-head" onClick={() => setDisclosure({ jump, open: !open })}>
        <div className={`t-icon ${status === 'ok' ? 'ok' : status && status !== 'ok' ? 'err' : ''}`}>
          {pending ? <LoaderCircle size={13} className="spin" /> : <Icon size={13} />}
        </div>
        <span style={{ fontWeight: 500 }}>{label || name}</span>
        <span className="t-arg ellipsis grow">{argSummary(args)}</span>
        {guard?.final === 'allow' && <GuardBadge g={guard} />}
        {status === 'denied' && <span className="badge red">Negato</span>}
        {status === 'error' && <span className="badge red">Errore</span>}
        {duration != null && <span className="tiny faint">{duration}s</span>}
        {result != null && (open ? <ChevronDown size={14} className="muted" /> : <ChevronRight size={14} className="muted" />)}
      </div>
      {open && result != null && <div className="tool-body">{result}</div>}
    </div>
  )
}

function Stats({ meta }) {
  const s = meta?.stats || {}
  const parts = []
  if (meta?.provider) parts.push(meta.model)
  else if (meta?.model) parts.push(meta.model)
  if (s.tps) parts.push(`${s.tps.toFixed(1)} tok/s`)
  if (s.tokens) parts.push(`${s.tokens} token`)
  if (s.ttft) parts.push(`primo token ${s.ttft}s`)
  if (s.duration) parts.push(`${s.duration}s`)
  if (!parts.length) return null
  return <div className="msg-meta">{parts.map((p, i) => <span key={i} className="row" style={{ gap: 10 }}>{i > 0 && <span className="sep" />}{p}</span>)}</div>
}

function CopyBtn({ text }) {
  const [ok, setOk] = useState(false)
  return <button className="icon-btn sm" title="Copia" onClick={() => { navigator.clipboard.writeText(text); setOk(true); setTimeout(() => setOk(false), 1200) }}>
    {ok ? <Check size={14} /> : <Copy size={14} />}</button>
}

function ToolGroup({ steps, live, jump }) {
  const [disclosure, setDisclosure] = useState({ jump: null, open: false })
  const tools = steps.filter((s) => s.kind === 'tool')
  const target = jump && tools.some((tool) => tool.props.messageId === jump.messageId) ? jump : null
  const open = disclosure.jump === target ? disclosure.open : Boolean(target)
  const selected = (id) => target && id === target.messageId ? target : null
  if (steps.length === 1 && tools.length === 1) return <ToolCard {...tools[0].props} jump={selected(tools[0].props.messageId)} />
  const labels = [...new Set(tools.map((t) => t.props.label || t.props.name))]
  const failed = tools.filter((t) => t.props.status && t.props.status !== 'ok').length
  const shown = open || live
  return (
    <div className="tool-group">
      <div className="tool-group-head" onClick={() => setDisclosure({ jump: target, open: !open })}>
        {live ? <LoaderCircle size={14} className="spin" /> : <Wrench size={14} />}
        <span style={{ fontWeight: 500 }}>{live ? 'Sta lavorando' : `Ha eseguito ${tools.length} ${tools.length === 1 ? 'azione' : 'azioni'}`}</span>
        <span className="ellipsis grow faint small">{labels.slice(0, 4).join(' · ')}{labels.length > 4 ? ' …' : ''}</span>
        {failed > 0 && <span className="badge red">{failed} non riuscite</span>}
        {shown ? <ChevronDown size={14} className="muted" /> : <ChevronRight size={14} className="muted" />}
      </div>
      {shown && <div className="tool-group-body">
        {steps.map((s) => s.kind === 'reasoning'
          ? <Reasoning key={s.key} text={s.text} />
          : <ToolCard key={s.key} {...s.props} jump={selected(s.props.messageId)} />)}
      </div>}
    </div>
  )
}

function UserAttachments({ meta, onOpenFile }) {
  const att = meta?.attachments || []
  if (!att.length && !meta?.skill) return null
  return (
    <div className="user-att">
      {meta?.skill && <span className="att-pill"><Sparkles size={12} /> /{meta.skill}</span>}
      {att.filter((a) => a.path).map((a) => {
        const name = a.name || a.path.split(/[\\/]/).at(-1)
        return <button key={a.path} type="button" className="att-pill" title={a.transcription_error || a.path}
          onClick={() => onOpenFile({ path: a.path, name })}><FileText size={12} /> <span className="ellipsis">{name}</span>
          {a.transcribed_by ? <span className="faint"> · trascritto</span>
            : a.transcription_error ? <span className="faint"> · trascrizione non riuscita</span>
            : a.how === 'citato' && <span className="faint"> · citato</span>}</button>
      })}
    </div>
  )
}

function Thread({ chatId, messages, live, onApprove, onReply, onRegenerate, onEdit, onBranch, onSchedule, streaming, sourceIndex, onSources, onDocument,
  onOpenFile, showCompacted, onToggleCompacted, jump }) {
  const toolResults = new Map()
  const owners = new Map()
  for (const m of messages) {
    if (m.role === 'user') owners.clear()
    if (m.role === 'assistant') for (const call of m.tool_calls || []) owners.set(call.id, m.id)
    if (m.role === 'tool' && owners.has(m.tool_call_id)) toolResults.set(`${owners.get(m.tool_call_id)}:${m.tool_call_id}`, m)
  }
  const lastAssistant = [...messages].reverse().find((m) => m.role === 'assistant')
  const lastUserIndex = messages.findLastIndex((m) => m.role === 'user')
  const out = []
  let group = null
  const flush = (key) => { if (group?.length) out.push(<ToolGroup key={`g-${key}`} steps={group} jump={jump} />); group = null }
  const cliStep = (t, key) => ({ kind: 'tool', key, props: { name: t.name, label: CLI_TOOL_LABELS[t.name] || t.name, args: t.args, status: t.status || 'ok' } })
  const cliSteps = (m) => (m.meta?.cli_tools || []).map((t, k) => cliStep(t, `${m.id}-c${k}`))
  const callSteps = (m) => (m.tool_calls || []).flatMap((tc) => {
    const key = `${m.id}:${tc.id}`
    const r = toolResults.get(key)
    if (r?.meta?.user_input) return []
    if (!r && live?.tools.some((t) => t.id === tc.id)) return []
    return [{ kind: 'tool', key, props: { name: tc.name, label: r?.meta?.label, args: r?.meta?.args, status: r?.meta?.status || (r ? 'ok' : streaming ? null : 'error'), result: r?.content, duration: r?.meta?.duration, guard: r?.meta?.guard, messageId: r?.id } }]
  })

  const firstCompacted = messages.findIndex((x) => x.compacted)
  const messageNode = (id) => ({
    'data-message-id': id,
    className: id === jump?.messageId ? 'msg msg-target' : 'msg',
    tabIndex: id === jump?.messageId ? -1 : undefined,
  })
  messages.forEach((m, i) => {
    if (m.compacted) {
      if (i === firstCompacted) out.push(<div key="compacted-messages" className="msg row" style={{ justifyContent: 'center' }}>
        <button className="btn sm ghost" aria-expanded={showCompacted} onClick={onToggleCompacted}>
          <Minimize2 size={13} /> {showCompacted ? 'Nascondi messaggi compattati' : 'Mostra messaggi compattati'}
        </button>
      </div>)
      if (!showCompacted) return
    }
    if (m.role === 'user') {
      flush(m.id)
      const restored = m.meta?.portable_assets || []
      const referenced = (m.meta?.portable_attachments || []).filter((name) => !restored.some((file) => file.name === name))
      if (m.meta?.portable_image_count) referenced.push(`${m.meta.portable_image_count} immagini`)
      out.push(
        <div key={m.id} {...messageNode(m.id)}>
          <div className="msg-user"><div className="bubble">
            {(m.meta?.images || []).map((src, k) => <img key={k} src={src} alt="" />)}
            {m.content}
          </div></div>
          <UserAttachments meta={m.meta} onOpenFile={onOpenFile} />
          {restored.length > 0 && <div className="row" style={{ justifyContent: 'flex-end', flexWrap: 'wrap' }}>
            {restored.map((file) => <a className="btn sm" key={file.id} href={archiveAssetUrl(chatId, file.id)}
              target="_blank" rel="noopener noreferrer"><FileText size={14} /> {file.name}</a>)}
          </div>}
          {referenced.length > 0 &&
            <div className="tiny muted" style={{ textAlign: 'right', overflowWrap: 'anywhere' }}>
              Allegati citati · {referenced.join(', ')}
            </div>}
          <div className="msg-tools" style={{ justifyContent: 'flex-end' }}>
            <CopyBtn text={m.content} />
            {!streaming && <button className="icon-btn sm" title="Crea ramo da qui" onClick={() => onBranch(m)}><GitBranch size={14} /></button>}
            {!streaming && <button className="icon-btn sm" title="Modifica e rinvia" onClick={() => onEdit(m)}><Pencil size={14} /></button>}
            {m.content?.trim() && <button className="icon-btn sm" title="Pianifica questo messaggio" aria-label="Pianifica questo messaggio" onClick={() => onSchedule(m)}><CalendarClock size={14} /></button>}
          </div>
        </div>)
      return
    }
    if (m.role === 'tool' && m.meta?.user_input) {
      flush(m.id)
      out.push(<div key={m.id} {...messageNode(m.id)}><QuestionReceipt result={m.meta.user_input} /></div>)
      return
    }
    if (m.role === 'tool' && m.meta?.artifacts?.length) {
      flush(m.id)
      out.push(<div key={m.id} {...messageNode(m.id)}><div className="row" style={{ flexWrap: 'wrap' }}>
        {m.meta.artifacts.map((file) => <button key={file.path} className="btn sm" title={file.path}
          onClick={() => onOpenFile(file)}>{file.kind === 'image' ? <ImageIcon size={15} /> : <FileText size={15} />} {file.name}</button>)}
      </div></div>)
      return
    }
    if (m.role !== 'assistant') return
    group ||= []
    if (!m.content) {
      if (m.reasoning) group.push({ kind: 'reasoning', key: `${m.id}-r`, text: m.reasoning })
      group.push(...cliSteps(m), ...callSteps(m))
      return
    }
    group.push(...cliSteps(m))
    flush(m.id)
    const next = messages[i + 1]
    const endOfTurn = !next || next.role === 'user'
    const turnId = sourceIndex.byAnswer.get(m.id)
    const currentSources = sourceIndex.byTurn.get(turnId)
    const sourcesCount = currentSources?.size || 0
    const researchCount = sourceIndex.researchByTurn.get(turnId)?.length || 0
    out.push(
      <div key={m.id} {...messageNode(m.id)}>
        <Reasoning text={m.reasoning} />
        <Markdown text={m.content} sources={currentSources} onDocument={onDocument} portable={m.meta?.portable} />
        {m.meta?.interrupted && <div className="small muted">Risposta interrotta</div>}
        {endOfTurn && <>
          <Stats meta={m.meta} />
          <div className="msg-tools">
            <CopyBtn text={m.content} />
            {!streaming && <button className="icon-btn sm" title="Crea ramo da qui" onClick={() => onBranch(m)}><GitBranch size={14} /></button>}
            {(sourcesCount > 0 || researchCount > 0) && <button className="btn sm ghost" onClick={() => onSources(turnId)}>
              <Link2 size={14} /> {sourcesCount ? `Fonti · ${sourcesCount}` : `Ricerche web · ${researchCount}`}
            </button>}
            {m === lastAssistant && lastUserIndex >= 0 && i > lastUserIndex && !streaming &&
              <button className="icon-btn sm" title="Rigenera" onClick={onRegenerate}><RefreshCw size={14} /></button>}
          </div>
        </>}
      </div>)
    const calls = callSteps(m)
    if (calls.length) group = calls
  })

  if (live) {
    const steps = [...(group || []),
      ...live.cliTools.map((t, k) => cliStep(t, `live-c${k}`)),
      ...live.tools.filter((t) => t.id !== live.input?.tool_call_id).map((t) => ({ kind: 'tool', key: t.id, props: t }))]
    group = null
    out.push(
      <div key="live" className="msg">
        {steps.length > 0 && <ToolGroup steps={steps} live={!live.text} jump={jump} />}
        <Reasoning text={live.reasoning} live={!live.text} />
        {live.approval && <Approval ap={live.approval} onDecide={onApprove} />}
        {live.input && <QuestionCard key={live.input.id} input={live.input} onReply={onReply} />}
        {live.text ? <Markdown text={live.text} streaming /> : (!live.reasoning && !steps.length && !live.approval && !live.input &&
          <div className="row muted small"><LoaderCircle size={15} className="spin" /> <span className="shimmer">{live.status || 'Sto pensando…'}</span></div>)}
        {live.status && (live.text || steps.length > 0) && <div className="tiny muted">{live.status}</div>}
      </div>)
  } else {
    flush('end')
  }
  return <>{out}</>
}

function RecoveredTurns({ entries, disabled, resume, discard }) {
  if (!entries.length) return null
  return <section className="card pad col recovered-turns" aria-label="Richieste recuperate">
    <div className="row"><History size={16} /><strong>Richieste recuperate</strong></div>
    {entries.map((item) => {
      const continuation = item.user_message_id && !item.revision
      return <article className="col recovered-turn" key={item.id}>
        <div className="row">
          <strong className="small">{continuation ? 'Turno interrotto' : item.revision === 'edit' ? 'Modifica recuperata'
            : item.revision === 'regenerate' ? 'Rigenerazione recuperata'
              : item.plan_message_id ? 'Esecuzione del piano da avviare' : 'Messaggio da inviare'}</strong>
          {Boolean(item.planning) && <span className="small muted">Piano</span>}
        </div>
        {item.content && <div className="small recovered-prompt">{item.content}</div>}
        {item.attachments > 0 && <span className="tiny muted">Allegati ({item.attachments})</span>}
        {item.partial && <details>
          <summary className="small">Bozza della risposta</summary>
          <div className="small recovered-prompt">{item.partial}</div>
        </details>}
        {!item.can_resume && <span className="tiny muted">La cronologia è cambiata.</span>}
        <div className="row">
          {item.can_resume && <button className="btn sm" disabled={disabled} onClick={() => resume(item)}>
            {continuation || item.revision || item.plan_message_id ? 'Riprendi' : 'Invia'}
          </button>}
          <button className="btn sm ghost" disabled={disabled} onClick={() => discard(item)}>Rimuovi dalla coda</button>
        </div>
      </article>
    })}
  </section>
}

/* ------------------------------------------------------------------ pannelli laterali */
const SAMPLING_NAMES = { temperature: 'temp', top_p: 'top P', top_k: 'top K', min_p: 'min P', repeat_penalty: 'rip.', presence_penalty: 'presence' }

function SettingsPanel({ onClose, context, chatId, onContext }) {
  const { options, setOptions, setChatMemory, engine, nav, toast, models, endpoints } = useApp()
  const remote = apiSelection(options.model, endpoints)
  const cli = options.model?.startsWith('cli:')
  const selection = localSelection(options.model)
  const rec = models.find((m) => m.id === (selection?.modelId || engine.model_id))?.recommended
  const recApplied = rec && Object.entries(rec.values).every(([k, v]) => Number((options.sampling || {})[k]) === Number(v))
  const s = options.sampling || {}
  const memoryOn = options.use_memory !== false && (options.tools || []).includes('memory')
  const set = (k, v) => setOptions({ sampling: { ...s, [k]: v } })
  const input = contextInput(context)
  const P = ({ k, label, min, max, step, hint }) => (
    <div className="sp-param">
      <div className="sp-param-top"><span title={hint}>{label}</span></div>
      <Slider value={s[k] ?? 0} min={min} max={max} step={step} onChange={(v) => set(k, v)} />
    </div>
  )
  return (
    <div className="side-panel">
      <div className="sp-head"><h4>Impostazioni chat</h4><button className="icon-btn sm" onClick={onClose}><X size={15} /></button></div>
      {chatId && <div className="sp-section">
        <h5>Contesto</h5>
        {input != null && <p className="small muted">{context.inputTokens == null ? '≈ ' : ''}{formatContextNumber(input)} token in ingresso
          {context.limit ? ` su ${formatContextNumber(context.limit)}` : ''}{context.model ? ` · ${context.model}` : ''}</p>}
        <button className="btn sm" onClick={onContext}><Minimize2 size={13} /> Gestisci contesto</button>
      </div>}
      {!remote && !cli && <div className="sp-section">
        <h5>Campionamento</h5>
        {rec && <div className="rec-box">
          <div className="row" style={{ gap: 6 }}><Sparkles size={13} style={{ color: 'var(--primary)' }} />
            <span className="grow" style={{ fontWeight: 500 }}>Consigliati per {engine.model_name}</span>
            {recApplied ? <span className="badge green">In uso</span>
              : <button className="btn sm" style={{ height: 24 }} onClick={() => { setOptions({ sampling: { ...s, ...rec.values } }); toast('Parametri consigliati applicati') }}>Applica</button>}</div>
          <div className="tiny muted">{Object.entries(rec.values).map(([k, v]) => `${SAMPLING_NAMES[k] || k} ${v}`).join(' · ')} — {rec.label}</div>
          <label className="row tiny muted" style={{ gap: 8, cursor: 'pointer' }}>
            <Switch on={options.auto_sampling !== false} onChange={(v) => setOptions({ auto_sampling: v })} />
            Applica in automatico quando carichi un modello</label>
        </div>}
        <P k="temperature" label="Temperatura" min={0} max={2} step={0.05} />
        <P k="top_p" label="Top P" min={0} max={1} step={0.01} />
        <P k="top_k" label="Top K" min={0} max={200} step={1} />
        <P k="min_p" label="Min P" min={0} max={1} step={0.01} />
        <P k="repeat_penalty" label="Penalità ripetizione" min={0.8} max={2} step={0.01} />
        <P k="presence_penalty" label="Presence penalty" min={0} max={2} step={0.05} />
        <div className="sp-param">
          <div className="sp-param-top"><span>Token massimi</span><span className="tiny faint">0 = illimitati</span></div>
          <Slider value={s.max_tokens ?? 0} min={0} max={32768} step={256} onChange={(v) => set('max_tokens', v)} />
        </div>
        <button className="btn sm ghost" style={{ marginTop: 4 }} onClick={() => setOptions({ sampling: { temperature: 0.7, top_p: 0.95, top_k: 40, min_p: 0.05, repeat_penalty: 1, presence_penalty: 0, max_tokens: 0 } })}>Ripristina default</button>
      </div>}
      <div className="sp-section">
        <h5>Prompt di sistema</h5>
        <textarea className="textarea" rows={6} value={options.system_prompt || ''} placeholder="Istruzioni aggiuntive per tutte le chat…"
          onChange={(e) => setOptions({ system_prompt: e.target.value })} />
      </div>
      <div className="sp-section">
        <label className="row">
          <input type="checkbox" checked={memoryOn} onChange={(e) => setChatMemory(chatId, e.target.checked)} />
          Usa la memoria in questa chat
        </label>
      </div>
      {!remote && <div className="sp-section">
        <h5>Engine</h5>
        <div className="small muted" style={{ marginBottom: 10 }}>Contesto, GPU, KV cache, MoE e decodifica speculativa si regolano dalla pagina dell'engine.</div>
        <button className="btn sm" onClick={() => nav(`/engine/${engine.model_id || ''}`)}>Apri impostazioni engine</button>
      </div>}
    </div>
  )
}

/* ------------------------------------------------------------------ pagina */
function ChatMoreMenu({ onRemote, onVersions, onExport }) {
  const [open, setOpen] = useState(false)
  const run = (fn) => () => { setOpen(false); fn() }
  return (
    <div style={{ position: 'relative' }}>
      <button className={`pb-btn ${open ? 'on' : ''}`} title="Altre azioni" aria-label="Altre azioni della chat" aria-haspopup="menu"
        aria-expanded={open} onClick={() => setOpen(!open)}><MoreHorizontal size={15} /></button>
      <Popover open={open} onClose={() => setOpen(false)} style={{ top: 38, right: 0, width: 240, padding: 6 }}>
        <button className="menu-item" onClick={run(onVersions)}><History size={15} /> Versioni della chat</button>
        <button className="menu-item" onClick={run(onExport)}><Download size={15} /> Esporta chat</button>
        <button className="menu-item" onClick={run(onRemote)}><Server size={15} /> Attività remote</button>
      </Popover>
    </div>
  )
}

export default function ChatPage({ chatId, projectId, jump }) {
  const app = useApp()
  const { nav, options, setOptions, refreshChats, toast, engine, models, providers, endpoints, loaded, projects } = app
  const remote = apiSelection(options.model, endpoints)
  const selection = localSelection(options.model)
  const localModel = findLocalModel(app, selection)
  const [panel, setPanel] = useState(null)
  // Il pannello aperto da solo durante un turno (piano, file modificati) può lasciare il posto all'anteprima.
  const autoPending = useRef(false)
  const panelAuto = useRef(false)
  const setPanelAuto = useCallback((value) => setPanel((prev) => {
    const next = typeof value === 'function' ? value(prev) : value
    if (next !== prev) autoPending.current = true
    return next
  }), [])
  const [editText, setEditText] = useState(undefined)
  const [activityTab, setActivityTab] = useState('plan')
  const [sourceTurn, setSourceTurn] = useState(null)
  const [documentSource, setDocumentSource] = useState(null)
  const [selectedFile, setSelectedFile] = useState(null)
  const [browserDoc, setBrowserDoc] = useState(null)
  const [openFilesInBrowser, setOpenFilesInBrowser] = useState(true)
  useEffect(() => { api.get('/api/browser/settings').then((s) => setOpenFilesInBrowser(s.open_files !== false)).catch(() => {}) }, [])
  // Shell desktop: l'agente apre una pagina e nessuna scheda è visibile, quindi si apre il pannello del browser.
  useEffect(() => {
    if (!inShell) return
    let off = null
    listen('lumen-agent', ({ payload }) => {
      if (payload?.kind !== 'open') return
      queueAgentOpen(payload.url, payload.newTab)
      setPanel('browser')
    }).then((u) => { off = u })
    return () => off?.()
  }, [])
  // Come in Unsloth: gli allegati supportati si aprono nel pannello accanto alla chat.
  const openFile = (file) => {
    const path = file?.path || ''
    const viewable = /\.(pdf|txt|md|csv|png|jpe?g|gif|webp)$/i.test(path) || OFFICE_FILE.test(path)
    if (openFilesInBrowser && viewable && !window.matchMedia('(max-width: 900px)').matches) {
      setBrowserDoc(file)
      setPanel('browser')
    } else setSelectedFile(file)
  }
  const [branchMessage, setBranchMessage] = useState(null)
  const [scheduleMessage, setScheduleMessage] = useState(null)
  const [terminalOpen, setTerminalOpen] = useState(false)
  useEffect(() => {
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'j') { e.preventDefault(); if (chatId) setTerminalOpen((v) => !v) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [chatId])
  const [draft, setDraft] = useState(null)
  const [submittedDraft, setSubmittedDraft] = useState(null)
  const [versionsOpen, setVersionsOpen] = useState(false)
  const [contextOpen, setContextOpen] = useState(false)
  const [queueOpen, setQueueOpen] = useState(false)
  const [exportOpen, setExportOpen] = useState(false)
  const [remotePrompt, setRemotePrompt] = useState(null)
  const [revisionSubmitting, setRevisionSubmitting] = useState(false)
  const [recoverySubmitting, setRecoverySubmitting] = useState(false)
  const [proposalId, setProposalId] = useState(null)
  const [executingProposal, setExecutingProposal] = useState(false)
  const [showCompacted, setShowCompacted] = useState(false)
  const { chat, messages, live, loading, streaming, error, revising, revisionFailed, plan, tick, queue, recovered, observe, approve, replyInput, stop } =
    useChatTurns(chatId, setPanelAuto, setActivityTab)
  const loadedArtifacts = useArtifacts(chat ? chatId : null, tick)
  const artifacts = useMemo(() => loadedArtifacts || [], [loadedArtifacts])
  const [artifactPath, setArtifactPath] = useState(null)
  const seenArtifacts = useRef(null)
  useEffect(() => { panelAuto.current = autoPending.current; autoPending.current = false }, [panel])
  useEffect(() => {
    if (live?.approval?.surface === 'browser' && !window.matchMedia('(max-width: 900px)').matches) setPanelAuto('browser')
  }, [live?.approval, setPanelAuto])
  useEffect(() => { setBrowserDoc(null) }, [chatId])
  useEffect(() => {
    // Alla prima lettura registra i file già presenti; poi apre il pannello quando il modello ne crea o aggiorna uno.
    if (!loadedArtifacts) return
    const known = seenArtifacts.current
    const now = new Map(artifacts.map((a) => [a.path, a.updated]))
    seenArtifacts.current = now
    if (!known) return
    const fresh = artifacts.find((a) => known.get(a.path) !== a.updated)
    if (fresh && (panel === null || panel === 'artifact' || (panel === 'activity' && panelAuto.current))) {
      setArtifactPath(fresh.path)
      setPanel('artifact')
    }
  }, [artifacts, loadedArtifacts, panel])
  useEffect(() => { seenArtifacts.current = null; setArtifactPath(null) }, [chatId])
  const origin = chat?.meta?.branch
  const project = projects.find((item) => item.id === (chat?.project_id || projectId))
  const restricted = Boolean(project?.folder_policy)
  const lastMessage = messages.at(-1)
  const proposal = lastMessage?.meta?.plan_candidate &&
    !recovered.some((item) => !item.user_message_id && item.plan_message_id === lastMessage.id) ? lastMessage : null
  const review = proposal?.id === proposalId ? proposal : null
  const sourceIndex = useMemo(() => indexChatSources(messages), [messages])
  const filteredSources = sourceIndex.byTurn.get(sourceTurn)
  const sources = filteredSources ? [...filteredSources.values()] : sourceIndex.all
  const research = sourceIndex.researchByTurn.get(sourceTurn) ?? sourceIndex.research
  const openSources = (turnId) => {
    setSourceTurn(turnId)
    setActivityTab('sources')
    setPanel('activity')
  }
  const threadRef = useRef(null)
  const stick = useRef(true)
  const lastJump = useRef(null)
  const target = jump ? messages.find((m) => m.id === jump.messageId) : null

  useLayoutEffect(() => {
    if (!jump || loading || lastJump.current === jump) return
    if (target?.compacted && !showCompacted) {
      stick.current = false
      setShowCompacted(true)
      return
    }
    const node = threadRef.current?.querySelector(`[data-message-id="${CSS.escape(jump.messageId)}"]`)
    lastJump.current = jump
    if (!node) {
      toast('Il messaggio non è disponibile nella versione corrente della chat.')
      return
    }
    stick.current = false
    node.scrollIntoView({ block: 'center' })
    node.focus({ preventScroll: true })
  }, [jump, loading, target, showCompacted, toast])

  useEffect(() => {
    if (chatId) return
    const f = () => {
      try {
        const d = sessionStorage.getItem('lumen-draft')
        if (d) { sessionStorage.removeItem('lumen-draft'); setEditText(d) }
      } catch { /* archivio del browser non disponibile */ }
    }
    f()
    window.addEventListener('lumen-draft', f)
    return () => window.removeEventListener('lumen-draft', f)
  }, [chatId])

  useEffect(() => {
    const el = threadRef.current
    if (el && stick.current) el.scrollTop = el.scrollHeight
  }, [messages, live, recovered])

  const onScroll = () => {
    const el = threadRef.current
    stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120
  }

  const canSend = (planning = options.planning) => {
    if (restricted && options.model?.startsWith('cli:')) {
      toast('Questo progetto usa i permessi cartella. Scegli un modello locale o API.', 'error')
      return false
    }
    if (planning && options.model?.startsWith('cli:')) {
      toast('Per la modalità Piano scegli un modello locale o API.', 'error')
      return false
    }
    if (remote && !remote.endpoint?.models.includes(remote.modelId)) {
      toast('Scegli un modello dal selettore o controlla la connessione API in Impostazioni.', 'error')
      return false
    }
    if ((options.model || 'local') === 'local' && engine.status !== 'ready' && engine.status !== 'starting') {
      toast('Carica un modello locale o scegline un altro dal selettore.', 'error')
      return false
    }
    const inventoryReady = engineListLoaded(app, selection?.engine) && !(selection?.engine === 'strata' && app.strataModelsError)
    const knownActive = selection && localValue(engine.engine, engine.model_id) === options.model
      && ['starting', 'ready'].includes(engine.status)
    if (selection && inventoryReady && !localModel && !knownActive) {
      toast('Il modello locale selezionato non è nel catalogo. Scegline uno dal selettore.', 'error')
      return false
    }
    if (selection && localModel?.load_error) {
      toast(localModel.load_error, 'error')
      return false
    }
    return true
  }
  const send = async (content, images, files = [], revision) => {
    if (!canSend()) return false
    try {
      const model = options.model === 'local' ? localValue(engine.engine, engine.model_id) : options.model
      const id = await submitChatTurn({ chatId, projectId, content, images, files, options: { ...options, model },
        enqueue: streaming && !revision, revision })
      if (model !== options.model) setOptions((previous) => previous.model === options.model ? { ...previous, model } : previous)
      refreshChats()
      if (!chatId) nav(`/c/${id}`)
      else { stick.current = true; observe() }
      return true
    } catch (e) {
      toast(e.message, 'error')
      if (chatId && e.status === 409) observe()
      return false
    }
  }

  const changeRecovered = async (entry, resume) => {
    const planning = Boolean(entry.planning) || (options.planning === true && !entry.plan_message_id)
    if (recoverySubmitting || streaming || (resume && !canSend(planning))) return
    const url = `/api/chats/${chatId}/recovered/${entry.id}`
    setRecoverySubmitting(true)
    try {
      if (resume) {
        const model = options.model === 'local' ? localValue(engine.engine, engine.model_id) : options.model
        await api.post(`${url}/resume`, { options: { ...options, model, planning } })
        setOptions((previous) => ({ ...previous, model, planning }))
        stick.current = true
      } else {
        await api.del(url)
      }
      observe()
    } catch (e) {
      toast(e.message, 'error')
      if (e.status === 404 || e.status === 409) observe()
    } finally { setRecoverySubmitting(false) }
  }

  const executeProposal = async () => {
    if (!review || streaming || executingProposal || !canSend(false)) return
    setExecutingProposal(true)
    try {
      const model = options.model === 'local' ? localValue(engine.engine, engine.model_id) : options.model
      await api.post(`/api/chats/${chatId}/turn`, {
        plan_message_id: review.id, options: { ...options, model, planning: false },
      })
      setOptions((previous) => ({ ...previous, model, planning: false }))
      setProposalId(null)
      stick.current = true
      observe()
    } catch (e) {
      toast(e.message, 'error')
      if (e.status === 409) observe()
    } finally { setExecutingProposal(false) }
  }

  const regenerate = async () => {
    if (revisionSubmitting || streaming) return
    const lastUser = [...messages].reverse().find((m) => m.role === 'user')
    if (!lastUser) return
    setRevisionSubmitting(true)
    try {
      if (await send('', [], [], { kind: 'regenerate', message_id: lastUser.id })) setSubmittedDraft(null)
    }
    finally { setRevisionSubmitting(false) }
  }
  const edit = (message) => {
    if (revisionSubmitting || streaming) return
    setDraft({ message, content: message.content })
  }
  const submitEdit = async () => {
    if (revisionSubmitting || streaming) return
    setRevisionSubmitting(true)
    try {
      if (await send(draft.content.trim(), [], [], { kind: 'edit', message_id: draft.message.id })) {
        setSubmittedDraft(draft)
        setDraft(null)
      }
    } finally { setRevisionSubmitting(false) }
  }

  const openActivity = (tab) => { setActivityTab(tab); setSourceTurn(null); setPanel('activity') }
  const commands = [
    { name: 'nuova', hint: 'Nuova chat', icon: SquarePen, run: () => nav(projectId || chat?.project_id ? `/p/${chat?.project_id || projectId}` : '/') },
    { name: 'piano', hint: options.planning ? 'Disattiva la modalità Piano' : 'Attiva la modalità Piano', icon: ListChecks,
      run: () => setOptions((previous) => ({ ...previous, planning: !previous.planning })) },
    { name: 'pianifica', arg: '[richiesta]', hint: 'Crea un’attività pianificata', icon: CalendarClock,
      run: (arg) => setScheduleMessage({ content: arg }) },
    ...(chat ? [
      { name: 'compatta', hint: 'Gestisci e compatta il contesto', icon: Minimize2, run: () => setContextOpen(true) },
      { name: 'revisione', arg: '[su cosa concentrarsi]', hint: 'Code review delle modifiche Git non registrate', icon: SearchCheck,
        run: async (arg) => {
          if (streaming) { toast('Attendi la fine del turno in corso.', 'error'); return false }
          return send(await gitReviewPrompt(chatId, arg), [])
        } },
      { name: 'terminale', hint: 'Apri o chiudi il terminale (Ctrl+J)', icon: SquareTerminal, run: () => setTerminalOpen((v) => !v) },
      { name: 'file', hint: 'File della cartella di lavoro', icon: FolderOpen, run: () => openActivity('files') },
      { name: 'git', hint: 'Stato Git e commit', icon: GitBranch, run: () => openActivity('git') },
      { name: 'remoto', arg: '[richiesta]', hint: 'Esegui su un’altra istanza Lumen', icon: Server,
        run: (arg) => setRemotePrompt(arg || '') },
      { name: 'versioni', hint: 'Versioni della chat', icon: History, run: () => setVersionsOpen(true) },
      { name: 'esporta', hint: 'Esporta la chat (Markdown, JSON, ZIP)', icon: Download, run: () => setExportOpen(true) },
    ] : []),
  ]

  const context = live?.context ? { ...live.context, pending: true } : savedContext(messages)
  const chatModels = [
    ...app.extensaModels.filter((m) => !m.load_error).map((m) => ({ m, eid: 'extensa' })),
    ...models.filter(isChatModel).map((m) => ({ m, eid: 'llamacpp' })),
  ]
  const needModel = (options.model || 'local') === 'local' && engine.status === 'idle'
  const empty = messages.length === 0 && !live && !error && !recovered.length

  return (
    <div className="chat-wrap">
      <div className={`chat-col ${terminalOpen && chat ? 'with-terminal' : ''}`}>
        <div className="topbar">
          <MobileSidebarToggle />
          <div className="chat-title">
            {project && <button className="chat-title-project" onClick={() => nav(`/p/${project.id}`)} title="Apri il progetto">
              <span className="project-swatch" style={{ background: project.color }} />{project.name}</button>}
            {project && <span className="faint" aria-hidden="true">/</span>}
            <h1 className="ellipsis">{chat?.title || 'Nuova chat'}</h1>
          </div>
          <EnginePill />
          <div className="spacer" />
          {chat && <OpenInMenu chatId={chatId} compact />}
          <div className="panel-bar" role="toolbar" aria-label="Pannelli della chat">
            {(sourceIndex.all.length > 0 || sourceIndex.research.length > 0) && <button className={`pb-btn ${panel === 'activity' && activityTab === 'sources' ? 'on' : ''}`}
              title="Fonti della chat" onClick={() => openSources(null)}><Link2 size={15} /><span className="pb-label">Fonti</span></button>}
            <button className={`pb-btn ${panel === 'activity' && !(activityTab === 'sources') ? 'on' : ''}`} title="Avanzamento, file e modifiche"
              onClick={() => setPanel(panel === 'activity' ? null : 'activity')}><ListChecks size={15} /><span className="pb-label">Attività</span></button>
            {artifacts.length > 0 && <button className={`pb-btn ${panel === 'artifact' ? 'on' : ''}`} title="Anteprima delle pagine create"
              aria-label="Anteprima delle pagine create" onClick={() => setPanel(panel === 'artifact' ? null : 'artifact')}><AppWindow size={15} /></button>}
            {chat && <button className={`pb-btn ${terminalOpen ? 'on' : ''}`} title="Terminale (Ctrl+J)" aria-label="Terminale" aria-pressed={terminalOpen}
              onClick={() => setTerminalOpen((v) => !v)}><SquareTerminal size={15} /></button>}
            <button className={`pb-btn ${panel === 'browser' ? 'on' : ''}`} title="Browser integrato" aria-label="Browser integrato"
              onClick={() => setPanel(panel === 'browser' ? null : 'browser')}><Monitor size={15} /></button>
            <button className={`pb-btn ${panel === 'settings' ? 'on' : ''}`} title="Impostazioni chat" aria-label="Impostazioni chat"
              onClick={() => setPanel(panel === 'settings' ? null : 'settings')}><PanelRight size={15} /></button>
            {chat && <ChatMoreMenu onRemote={() => setRemotePrompt('')} onVersions={() => setVersionsOpen(true)}
              onExport={() => setExportOpen(true)} />}
          </div>
        </div>
        {restricted && <div className="branch-origin row tiny muted"><Shield size={14} /> Permessi cartella attivi</div>}
        {options.planning === true && <div className="branch-origin row tiny muted">
          <ListChecks size={14} /> Modalità Piano · Strumenti di consultazione
        </div>}
        {chat?.meta?.scheduled_task && <div className="branch-origin row tiny muted">
          <CalendarClock size={14} />
          <button className="btn sm ghost ellipsis" onClick={() => nav('/schedules')} title="Apri le attività pianificate">
            Attività pianificata · {chat.meta.scheduled_task.name}
            {chat.meta.scheduled_task.trigger === 'missed' ? ' · esecuzione recuperata' : chat.meta.scheduled_task.trigger === 'manual' ? ' · avvio manuale' : ''}
          </button>
        </div>}
        {origin && <div className="branch-origin row tiny muted">
          <GitBranch size={14} />
          {origin.origin_exists
            ? <button className="btn sm ghost ellipsis" onClick={() => nav(`/c/${origin.chat_id}`)} title="Apri la chat originale">
                Ramo di {origin.title}
              </button>
            : <span className="ellipsis">Ramo di {origin.title} · Originale eliminato</span>}
        </div>}
        <div className="thread" ref={threadRef} onScroll={onScroll}>
          {loading ? (
            <div className="thread-inner"><div className="row muted small"><LoaderCircle size={15} className="spin" /> Apro la chat…</div></div>
          ) : empty ? (
            <div className="welcome">
              <LogoMark size={52} />
              <h1>Come posso aiutarti?</h1>
              <p>{remote
                ? remote.endpoint ? `La chat usa ${remote.modelId} tramite ${remote.endpoint.name}.` : 'Scegli una connessione API dal selettore.'
                : (options.model || '').startsWith('cli:')
                ? `Stai usando ${providers.find((p) => `cli:${p.id}` === options.model)?.name || 'un abbonamento cloud'} tramite la sua CLI ufficiale.`
                : selection ? localModel
                  ? localModel.load_error || `${localModel.name} · ${engineLabel(selection.engine)}`
                  : loaded.models ? 'Scegli un altro modello locale dal selettore.' : 'Lettura del catalogo locale…'
                : engine.status === 'ready' ? `${engine.model_name} è pronto sul tuo hardware.` : 'Modelli locali, connessioni API e abbonamenti cloud.'}</p>
              {needModel && chatModels.length > 0 && (
                <div className="card pad" style={{ textAlign: 'left', marginBottom: 18 }}>
                  <div className="row" style={{ marginBottom: 10, fontWeight: 600 }}><CircleAlert size={16} style={{ color: 'var(--warning)' }} /> Nessun modello caricato</div>
                  <div className="col">
                    {chatModels.slice(0, 4).map(({ m, eid }) => (
                      <div key={`${eid}:${m.id}`} className="row">
                        <ProviderIcon id={eid} size={26} />
                        <div className="grow ellipsis small" style={{ fontWeight: 500 }}>{m.name}
                          <span className="faint" style={{ fontWeight: 400 }}> · {engineLabel(eid)}{m.quant ? ` · ${m.quant}` : ''}</span></div>
                        {m.is_moe && <span className="badge violet">MoE</span>}
                        <button className="btn sm primary" onClick={() => loadModel(app, m, eid)}>Carica</button>
                      </div>
                    ))}
                  </div>
                </div>
              )}
              <TaskGallery onPick={(s) => {
                if (s.tools.length) setOptions((o) => ({ ...o, tools: [...new Set([...(o.tools || []), ...s.tools])] }))
                setEditText(s.text)
              }} />
            </div>
          ) : (
            <div className="thread-inner">
              <Thread chatId={chatId} messages={messages} live={live} streaming={streaming} onApprove={approve} onReply={replyInput} onRegenerate={regenerate}
                onEdit={edit} onBranch={setBranchMessage} onSchedule={setScheduleMessage} sourceIndex={sourceIndex} onSources={openSources} onDocument={setDocumentSource}
                onOpenFile={openFile} showCompacted={showCompacted} onToggleCompacted={() => setShowCompacted((open) => !open)} jump={jump} />
              {!streaming && !error && !recovered.some((item) => item.can_resume && item.user_message_id && !item.revision)
                && messages.at(-1)?.role === 'user' && <div className="msg">
                <button className="btn sm" onClick={() => send('', [])}>Genera risposta</button>
              </div>}
              {error && <div className="msg row small" role="alert">
                <CircleAlert size={16} /> <span>{error}{revisionFailed && ' La conversazione precedente è stata ripristinata.'}</span>
                {!streaming && (revisionFailed === 'edit'
                  ? submittedDraft && <button className="btn sm" onClick={() => setDraft(submittedDraft)}>Rivedi modifica</button>
                  : messages.some((m) => m.role === 'user') && <button className="btn sm" onClick={regenerate}>Riprova</button>)}
              </div>}
              {!streaming && proposal && <div className="msg">
                <button className="btn sm" onClick={() => setProposalId(proposal.id)}>
                  <ListChecks size={15} /> Rivedi ed esegui il piano
                </button>
              </div>}
              <RecoveredTurns entries={recovered} disabled={streaming || recoverySubmitting || revisionSubmitting}
                resume={(entry) => changeRecovered(entry, true)} discard={(entry) => changeRecovered(entry, false)} />
            </div>
          )}
        </div>
        <div className="composer-wrap">
          <Composer modelPicker={<ModelPicker restricted={restricted} placement="composer" />} onSend={send} onStop={stop} streaming={streaming} blocked={loading || revising || revisionSubmitting}
            onQueue={queue.items.length ? () => setQueueOpen(true) : undefined}
            onContext={chat ? () => setContextOpen(true) : undefined}
            placeholder={live?.input ? 'Il turno aspetta la risposta nella scheda della domanda…'
              : revising ? 'Scrivi un messaggio da inviare dopo la risposta…' : undefined}
            autoFocus={!jump} initial={editText} chatId={chatId} projectId={chat?.project_id || projectId} context={context} queued={queue.count} commands={commands} />
          <div className="composer-hint">Invio per inviare · Maiusc+Invio a capo · @ per citare un file · / per comandi e skill · trascina qualsiasi file</div>
        </div>
        {terminalOpen && chat && <TerminalPanel chatId={chatId} onClose={() => setTerminalOpen(false)} />}
      </div>
      {panel === 'settings' && <SettingsPanel onClose={() => setPanel(null)} context={context} chatId={chatId} onContext={() => setContextOpen(true)} />}
      {panel === 'activity' && <ActivityPanel chatId={chatId} plan={plan} running={streaming} tick={tick} tab={activityTab}
        setTab={(tab) => { setActivityTab(tab); setSourceTurn(null) }} onClose={() => setPanel(null)}
        sources={sources} research={research} filtered={Boolean(filteredSources)} onShowAll={() => setSourceTurn(null)} onDocument={setDocumentSource}
        onReview={async (text) => { const ok = await send(text, []); if (ok) toast('Richiesta inviata al modello'); return ok }} />}
      {documentSource && <DocumentSourceDialog source={documentSource} chatId={chatId} onClose={() => setDocumentSource(null)}
        onOpenFile={(file) => { setDocumentSource(null); setSelectedFile(file) }} />}
      {selectedFile && <WorkspaceFileDialog chatId={chatId} file={selectedFile} onClose={() => setSelectedFile(null)} />}
      {panel === 'artifact' && chat && <ArtifactPanel chatId={chatId} items={artifacts} selected={artifactPath} onSelect={setArtifactPath}
        tick={tick} onClose={() => setPanel(null)} />}
      {panel === 'browser' && <BrowserPanel chatId={chatId} onClose={() => setPanel(null)} streaming={streaming} approval={live?.approval}
        onApprove={approve} onStop={stop} doc={browserDoc} onCloseDoc={() => setBrowserDoc(null)} />}
      {review && <Modal title="Avvia esecuzione" className="modal-fixed-actions" width={690}
        onClose={() => { if (!executingProposal) setProposalId(null) }} footer={<>
          <button className="btn" disabled={executingProposal} onClick={() => setProposalId(null)}>Annulla</button>
          <button className="btn" disabled={executingProposal} onClick={() => {
            setRemotePrompt(review.content)
            setProposalId(null)
          }}>Esegui sul remoto</button>
          <button className="btn primary" disabled={executingProposal || streaming} onClick={executeProposal}>
            {executingProposal && <LoaderCircle size={14} className="spin" />} Esegui il piano
          </button>
        </>}>
        <p className="small muted">Il modello selezionato riceverà questa proposta e userà i permessi della chat.</p>
        <div className="plan-proposal"><Markdown text={review.content} /></div>
      </Modal>}
      {scheduleMessage && <ScheduleEditor onClose={() => setScheduleMessage(null)} initial={{
        name: scheduleMessage.content.trim().split(/\s+/).slice(0, 6).join(' ').slice(0, 60),
        prompt: scheduleMessage.content, project_id: chat?.project_id || projectId || '',
      }} onSaved={() => nav('/schedules')} />}
      {branchMessage && chat && <BranchDialog chat={chat} message={branchMessage} onClose={() => setBranchMessage(null)} />}
      {draft && <EditMessageDialog draft={draft} busy={revisionSubmitting} onClose={() => setDraft(null)}
        onChange={(content) => setDraft((previous) => ({ ...previous, content }))} onSubmit={submitEdit} />}
      {versionsOpen && <ChatVersionsDialog chatId={chatId} running={streaming} onClose={() => setVersionsOpen(false)}
        onRestored={() => { setVersionsOpen(false); setSubmittedDraft(null); stick.current = true; observe(true); toast('Versione ripristinata') }} />}
      {contextOpen && chat && <ChatContextDialog chat={chat} messages={messages} context={context} running={streaming}
        onClose={() => setContextOpen(false)} onChanged={() => observe()} />}
      {exportOpen && chat && <ChatExportDialog chatId={chatId} onClose={() => setExportOpen(false)} />}
      {remotePrompt !== null && chat && <RemoteJobsDialog chatId={chatId} initialPrompt={remotePrompt} onClose={() => setRemotePrompt(null)}
        onOpenFile={(file) => { setRemotePrompt(null); setSelectedFile(file) }} />}
      {queueOpen && <QueuedTurnsDialog chatId={chatId} items={queue.items} onClose={() => setQueueOpen(false)} />}
    </div>
  )
}
