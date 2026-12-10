import { useEffect, useId, useRef, useState } from 'react'
import { LoaderCircle, X } from 'lucide-react'

export function Switch({ on, onChange, disabled }) {
  return (
    <button type="button" className={`switch ${on ? 'on' : ''}`} disabled={disabled}
      onClick={(e) => { e.stopPropagation(); onChange(!on) }} aria-pressed={!!on} />
  )
}

export function Slider({ value, min, max, step = 1, onChange, format }) {
  const v = Number(value ?? min)
  const pct = max > min ? ((v - min) / (max - min)) * 100 : 0
  const [draft, setDraft] = useState(null)
  return (
    <div className="slider-row">
      <input type="range" min={min} max={max} step={step} value={v} style={{ '--pct': `${pct}%` }}
        onChange={(e) => onChange(Number(e.target.value))} />
      <input className="num-input" value={draft ?? (format ? format(v) : v)}
        onFocus={() => setDraft(String(v))}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => { const n = Number(draft); if (draft !== null && !Number.isNaN(n)) onChange(n); setDraft(null) }}
        onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur() }} />
    </div>
  )
}

export function Seg({ value, options, onChange }) {
  return (
    <div className="seg">
      {options.map((o) => {
        const val = typeof o === 'string' ? o : o.value
        const label = typeof o === 'string' ? o : o.label
        return (
          <button type="button" key={val} className={value === val ? 'on' : ''} aria-pressed={value === val} onClick={() => onChange(val)}>
            {o.icon}{label}
          </button>
        )
      })}
    </div>
  )
}

export function Modal({ title, onClose, children, footer, width, className = '' }) {
  const titleId = useId()
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  return (
    <div className="overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className={`modal ${className}`} role="dialog" aria-modal="true" aria-labelledby={titleId}
        style={width ? { width: `min(${width}px, 100%)` } : undefined}>
        <div className="modal-head">
          <h3 id={titleId}>{title}</h3>
          <button className="icon-btn" aria-label="Chiudi finestra" onClick={onClose}><X size={17} /></button>
        </div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-foot">{footer}</div>}
      </div>
    </div>
  )
}

export function Popover({ open, onClose, children, className = '', style }) {
  const ref = useRef(null)
  useEffect(() => {
    if (!open) return
    const h = (e) => { if (ref.current && !ref.current.contains(e.target)) onClose() }
    const k = (e) => { if (e.key === 'Escape') onClose() }
    setTimeout(() => document.addEventListener('mousedown', h), 0)
    window.addEventListener('keydown', k)
    return () => { document.removeEventListener('mousedown', h); window.removeEventListener('keydown', k) }
  }, [open, onClose])
  if (!open) return null
  return <div ref={ref} className={`popover ${className}`} style={style}>{children}</div>
}

export function Loading({ text = 'Caricamento…', style }) {
  return <div className="page-loading" style={style}><LoaderCircle size={16} className="spin" /> {text}</div>
}

export function Field({ label, hint, children }) {
  return (
    <div>
      {label && <label className="field-label">{label}</label>}
      {children}
      {hint && <div className="tiny muted" style={{ marginTop: 5 }}>{hint}</div>}
    </div>
  )
}

export function Meter({ value, max }) {
  const pct = max ? Math.min(100, (value / max) * 100) : 0
  return <div className={`meter ${pct > 90 ? 'danger' : pct > 75 ? 'warn' : ''}`}><i style={{ width: `${pct}%` }} /></div>
}

export function LogoMark({ size = 28 }) {
  return (
    <svg className="logo-mark" width={size} height={size} viewBox="0 0 64 64">
      <defs>
        <linearGradient id="lg" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#3be0b0" /><stop offset="1" stopColor="#0f8f6b" />
        </linearGradient>
      </defs>
      <rect width="64" height="64" rx="16" fill="var(--card)" stroke="var(--border)" />
      <path d="M32 10 L50 32 L32 54 L14 32 Z" fill="url(#lg)" />
      <path d="M32 22 L40 32 L32 42 L24 32 Z" fill="var(--card)" />
    </svg>
  )
}

export function ProviderIcon({ id, size = 30 }) {
  const map = {
    local: { bg: 'linear-gradient(135deg,#3be0b0,#0f8f6b)', t: 'L' },
    api: { bg: '#4467ad', t: 'API' },
    claude: { bg: '#d97757', t: 'A' },
    codex: { bg: '#10a37f', t: 'O' },
    gemini: { bg: 'linear-gradient(135deg,#4285f4,#9b72cb)', t: 'G' },
    antigravity: { bg: 'linear-gradient(135deg,#4285f4,#9b72cb)', t: 'G' },
    llamacpp: { bg: 'linear-gradient(135deg,#64748b,#334155)', t: 'll' },
    strata: { bg: 'linear-gradient(135deg,#6366f1,#a78bfa)', t: 'St' },
    extensa: { bg: 'linear-gradient(135deg,#f59e0b,#e2552d)', t: 'Ex' },
  }
  const m = map[id] || map.local
  return <div className="provider-icon" style={{ background: m.bg, width: size, height: size }}>{m.t}</div>
}
