import { fmtBytes, fmtDiskGb } from './api'

const LEVEL = { gpu: 'green', hybrid: 'yellow', too_big: 'red' }

/** Stima della memoria: barra con la parte che sta in VRAM e il totale (pesi + KV cache). */
export function MemoryEstimate({ est, compact = false }) {
  if (!est?.total) return null
  const share = Math.round((est.gpu_share || 0) * 100)
  const tip = `Pesi ${fmtBytes(est.weights)} + KV cache ${fmtBytes(est.kv)} (${Math.round(est.ctx / 1024)}k token, ${est.kv_type}) + buffer.\n`
    + (est.vram_total ? `In VRAM circa ${share}% su ${fmtBytes(est.vram_total)}; il resto va in RAM.` : 'Nessuna GPU rilevata: tutto in RAM.')
  return (
    <div className={`mem-est ${compact ? 'compact' : ''}`} title={tip}>
      <div className="mem-top">
        <span>≈ {fmtBytes(est.total)}</span>
        <span className={`mem-lab ${LEVEL[est.level] || ''}`}>{est.label}</span>
      </div>
      <div className="mem-bar"><i className={LEVEL[est.level] || ''} style={{ width: `${Math.max(3, share)}%` }} /></div>
      {!compact && <div className="tiny faint">pesi {fmtBytes(est.weights)} · KV {fmtBytes(est.kv)} a {Math.round(est.ctx / 1024)}k token</div>}
      {est.ngram_ssd > 0 && <div className="tiny muted">Tabella N-gram / PLE su SSD · {fmtDiskGb(est.ngram_ssd)}</div>}
      {!est.ngram_ssd && est.ngram_bytes > 0 && <div className="tiny muted">Tabella N-gram / PLE inclusa nella memoria · {fmtBytes(est.ngram_bytes)}</div>}
    </div>
  )
}

/** Avanzamento del caricamento del modello, con la fase letta dal log e il tempo stimato. */
export function LoadProgress({ engine, compact = false }) {
  const p = engine?.progress
  if (engine?.status !== 'starting' || !p) return null
  const pct = Math.round(p.pct * 100)
  return (
    <div className={`load-prog ${compact ? 'compact' : ''}`}>
      <div className="mem-top"><span>{p.stage}</span><span className="faint">{pct}%{p.eta > 1 ? ` · ~${Math.ceil(p.eta)} s` : ''}</span></div>
      <div className="mem-bar"><i className="green" style={{ width: `${pct}%` }} /></div>
    </div>
  )
}
