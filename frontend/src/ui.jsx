import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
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

/* ------------------------------------------------------------------ tooltip */
/**
 * Spiegazioni a comparsa: qualsiasi elemento con data-tip="…" mostra la riga di testo al passaggio del cursore.
 * data-tip-side sceglie il lato preferito (top, bottom, left, right); se non c'è spazio si gira.
 */
export function TipLayer() {
  const [tip, setTip] = useState(null)
  const bubble = useRef(null)
  const timer = useRef(null)
  const current = useRef(null)
  useEffect(() => {
    const hide = () => { clearTimeout(timer.current); current.current = null; setTip(null) }
    const over = (e) => {
      const el = e.target.closest?.('[data-tip]')
      if (el === current.current) return
      clearTimeout(timer.current)
      current.current = el
      if (!el) { setTip(null); return }
      timer.current = setTimeout(() => {
        if (!el.isConnected || !el.dataset.tip) return
        setTip({ text: el.dataset.tip, rect: el.getBoundingClientRect(), side: el.dataset.tipSide || 'top' })
      }, tip ? 60 : 380)
    }
    document.addEventListener('mouseover', over)
    document.addEventListener('mousedown', hide, true)
    window.addEventListener('scroll', hide, true)
    window.addEventListener('blur', hide)
    return () => {
      document.removeEventListener('mouseover', over)
      document.removeEventListener('mousedown', hide, true)
      window.removeEventListener('scroll', hide, true)
      window.removeEventListener('blur', hide)
      clearTimeout(timer.current)
    }
  }, [tip])
  useEffect(() => {
    const el = bubble.current
    if (!tip || !el) return
    const z = uiZoom()
    const r = tip.rect
    const rect = { left: r.left / z, right: r.right / z, top: r.top / z, bottom: r.bottom / z, width: r.width / z, height: r.height / z }
    const w = el.offsetWidth, h = el.offsetHeight, gap = 7, vw = window.innerWidth / z, vh = window.innerHeight / z
    const spots = {
      top: { x: rect.left + rect.width / 2 - w / 2, y: rect.top - h - gap, fits: rect.top - h - gap > 4 },
      bottom: { x: rect.left + rect.width / 2 - w / 2, y: rect.bottom + gap, fits: rect.bottom + h + gap < vh - 4 },
      right: { x: rect.right + gap, y: rect.top + rect.height / 2 - h / 2, fits: rect.right + w + gap < vw - 4 },
      left: { x: rect.left - w - gap, y: rect.top + rect.height / 2 - h / 2, fits: rect.left - w - gap > 4 },
    }
    const order = { top: ['top', 'bottom'], bottom: ['bottom', 'top'], right: ['right', 'left', 'top'], left: ['left', 'right', 'top'] }[tip.side] || ['top', 'bottom']
    const spot = spots[order.find((side) => spots[side].fits) || order[0]]
    el.style.left = `${Math.max(6, Math.min(spot.x, vw - w - 6))}px`
    el.style.top = `${Math.max(6, Math.min(spot.y, vh - h - 6))}px`
    el.style.opacity = '1'
  }, [tip])
  if (!tip) return null
  return createPortal(<div ref={bubble} className="tip-bubble" role="tooltip">{tip.text}</div>, document.body)
}

/* ------------------------------------------------------------------ ridimensionamento */
/** Larghezza ricordata tra le sessioni; null = larghezza predefinita del CSS. */
export function useStoredSize(key, fallback = null) {
  const [size, setSize] = useState(() => {
    try { const v = Number(localStorage.getItem(key)); return v > 0 ? v : fallback } catch { return fallback }
  })
  const save = useCallback((value) => {
    setSize(value)
    try { value ? localStorage.setItem(key, String(Math.round(value))) : localStorage.removeItem(key) } catch { /* empty */ }
  }, [key])
  return [size, save]
}

/**
 * Maniglia per trascinare il bordo di un pannello. edge = 'right' se il pannello cresce verso destra (barra laterale),
 * 'left' se cresce verso sinistra (pannelli a destra della chat). Doppio clic: larghezza predefinita.
 */
/** Scala dell'interfaccia (Impostazioni > Aspetto). Rettangoli e coordinate del puntatore sono in pixel dello
 *  schermo, gli stili in pixel CSS: con la scala diversa dal 100% si dividono per questo valore. */
export function uiZoom() {
  return parseFloat(document.documentElement.style.getPropertyValue('--ui-zoom')) || 1
}

export function ResizeHandle({ edge = 'left', getSize, onResize, min = 200, max = 1200, onReset, label = 'Ridimensiona' }) {
  const start = (e) => {
    if (e.button !== 0) return
    e.preventDefault()
    const handle = e.currentTarget
    const z = uiZoom()
    const x0 = e.clientX
    const w0 = getSize() / z
    try { handle.setPointerCapture(e.pointerId) } catch { /* puntatore già rilasciato */ }
    document.body.classList.add('resizing')
    const limit = typeof max === 'function' ? max() / z : max
    const move = (ev) => {
      const dx = (ev.clientX - x0) / z
      onResize(Math.max(min, Math.min(limit, edge === 'right' ? w0 + dx : w0 - dx)))
    }
    const end = () => {
      document.body.classList.remove('resizing')
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', end)
      window.removeEventListener('pointercancel', end)
      window.removeEventListener('blur', end)
      handle.blur()
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', end)
    window.addEventListener('pointercancel', end)
    window.addEventListener('blur', end)
  }
  const keys = (e) => {
    const step = e.shiftKey ? 48 : 16
    const dir = e.key === 'ArrowLeft' ? -1 : e.key === 'ArrowRight' ? 1 : 0
    if (!dir) return
    e.preventDefault()
    const z = uiZoom()
    const limit = typeof max === 'function' ? max() / z : max
    onResize(Math.max(min, Math.min(limit, getSize() / z + (edge === 'right' ? dir : -dir) * step)))
  }
  return <div className={`resize-handle ${edge}`} role="separator" aria-orientation="vertical" aria-label={label} tabIndex={0}
    data-tip={onReset ? 'Trascina per ridimensionare · doppio clic per ripristinare' : undefined} data-tip-side={edge === 'right' ? 'right' : 'left'}
    onPointerDown={start} onDoubleClick={onReset} onKeyDown={keys} />
}
