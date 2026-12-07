import { useCallback, useEffect, useRef, useState } from 'react'
import { Brain, Gavel, ListChecks, RefreshCw, Trash2 } from 'lucide-react'
import { useApp } from './store'
import { api, timeAgo } from './api'
import { Loading, Slider, Switch } from './ui'

const LAYER = { rule: ['green', 'Regola'], judge: ['violet', 'Giudice'], fallback: ['yellow', 'Nessun giudice'] }

/** Piccola etichetta che dice chi ha deciso un tool: regola, giudice (con sicurezza) o utente. */
export function GuardBadge({ g }) {
  if (!g) return null
  const [cls, lab] = LAYER[g.layer] || ['outline', g.layer]
  const conf = g.layer === 'judge' ? ` ${Math.round((g.confidence || 0) * 100)}%` : ''
  return <span className={`badge ${cls}`} title={g.reason}>{lab}{conf}</span>
}

/** Parere del giudice mostrato sulla card di conferma. */
export function GuardOpinion({ g }) {
  if (!g) return null
  const allow = (g.opinion || g.verdict) === 'allow'
  const who = g.layer === 'rule' ? 'Regola' : g.layer === 'judge' ? 'Giudice locale' : 'Controllo'
  return (
    <div className={`guard-op ${allow ? 'ok' : ''}`}>
      <Gavel size={13} />
      <span><b>{who}:</b> {allow ? 'consentirebbe' : 'preferisce chiedere a te'}
        {g.layer === 'judge' && <> ({Math.round((g.confidence || 0) * 100)}% di sicurezza)</>}
        {g.reason && <> — {g.reason}</>}</span>
    </div>
  )
}

/** Impostazioni e risultati della modalità Intelligente, nella pagina Tool e MCP. */
export default function GuardPanel() {
  const { toast } = useApp()
  const [data, setData] = useState(null)
  const timer = useRef(null)
  const load = useCallback(() => { api.get('/api/guard').then(setData).catch(() => {}) }, [])
  useEffect(() => { load() }, [load])
  if (!data) return <Loading />
  const s = data.settings
  const sum = data.summary
  const save = async (patch) => { await api.put('/api/guard', patch); load() }
  const answered = sum.judged_and_answered || 0
  return (
    <div className="card pad guard-panel">
      <div className="small muted" style={{ marginBottom: 12 }}>
        Prima le regole fisse (letture, file nuovi nella cartella, Python di solo calcolo; indirizzi locali e codice che usa rete o processi passano a te).
        Nei casi incerti il modello locale caricato fa da giudice: vede solo la tua richiesta e l'azione, mai quello che i tool hanno letto.
        Il giudice può solo consentire o chiedere a te, mai bloccare. Vale per i modelli locali; Claude, Codex e Antigravity usano la loro modalità automatica.
      </div>
      <div className="guard-grid">
        <div>
          <div className="row small" style={{ justifyContent: 'space-between' }}><span>Sicurezza minima del giudice</span><b>{Math.round(s.threshold * 100)}%</b></div>
          <Slider value={s.threshold} min={0.5} max={0.99} step={0.01} onChange={(v) => {
            setData({ ...data, settings: { ...s, threshold: v } })
            clearTimeout(timer.current); timer.current = setTimeout(() => api.put('/api/guard', { threshold: v }), 400)
          }} />
          <div className="tiny faint">Sotto questa soglia la decisione passa a te.</div>
        </div>
        <label className="row small" style={{ gap: 10, cursor: 'pointer', alignItems: 'flex-start' }}>
          <Switch on={s.shadow} onChange={(v) => save({ shadow: v })} />
          <span>Valuta anche in modalità Chiedi<div className="tiny faint">Il giudice dà il suo parere sulla card ma decidi sempre tu: serve a misurarlo prima di fidarti.</div></span>
        </label>
      </div>

      <div className="guard-stats">
        <div><b>{sum.total}</b><span>decisioni</span></div>
        <div><b>{sum.rule_allow}</b><span>consentite da regola</span></div>
        <div><b>{sum.judge_allow}</b><span>consentite dal giudice</span></div>
        <div><b>{sum.asked}</b><span>chieste a te</span></div>
        <div title="Casi in cui il giudice ha dato un parere e poi hai risposto tu"><b>{answered ? `${Math.round((sum.judge_agree / answered) * 100)}%` : '—'}</b><span>accordo giudice–te</span></div>
        <div className={sum.judge_would_allow_denied ? 'bad' : ''} title="Il dato da guardare: azioni che il giudice avrebbe consentito e che tu hai negato">
          <b>{sum.judge_would_allow_denied}</b><span>avrebbe consentito ciò che hai negato</span></div>
      </div>

      <div className="row" style={{ margin: '14px 0 6px' }}>
        <ListChecks size={15} /><b className="small grow">Ultime decisioni</b>
        <button className="icon-btn sm" title="Aggiorna" onClick={load}><RefreshCw size={13} /></button>
        <button className="icon-btn sm" title="Svuota registro" onClick={async () => { if (confirm('Svuotare il registro delle decisioni?')) { await api.del('/api/guard/log'); load(); toast('Registro svuotato') } }}><Trash2 size={13} /></button>
      </div>
      {data.recent.length === 0 && <div className="tiny muted" style={{ padding: '6px 2px' }}><Brain size={13} /> Ancora nessuna decisione. Scegli la modalità Intelligente nel composer o qui sopra.</div>}
      {data.recent.length > 0 && <div className="guard-log">
        {data.recent.map((r) => (
          <div key={r.id} className="guard-row" title={r.request}>
            <GuardBadge g={r} />
            <span className="mono small">{r.tool}</span>
            <span className="tiny muted ellipsis grow">{r.reason}</span>
            <span className={`badge ${r.final === 'allow' ? 'green' : 'yellow'}`}>{r.final === 'allow' ? 'partito' : 'chiesto'}</span>
            {r.user_decision && <span className={`badge ${r.user_decision === 'allow' ? 'outline' : 'red'}`}>tu: {r.user_decision === 'allow' ? 'sì' : 'no'}</span>}
            <span className="tiny faint">{r.ms > 900 ? `${(r.ms / 1000).toFixed(1)}s · ` : ''}{timeAgo(r.created)}</span>
          </div>
        ))}
      </div>}
    </div>
  )
}
