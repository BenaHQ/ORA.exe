// Preferenze d'aspetto per la leggibilità: scala, testo, larghezza della conversazione, contrasto, animazioni.
// Valgono per questo dispositivo (localStorage, come il tema) e si applicano come variabili e classi su <html>,
// anche prima del primo disegno (vedi lo script in index.html), così l'app non "salta" all'avvio.
import { useSyncExternalStore } from 'react'

const KEY = 'lumen-appearance'

export const DEFAULTS = {
  followSystem: false, // tema chiaro/scuro come Windows
  scale: 100,          // % dell'intera interfaccia
  textSize: 14.5,      // px del testo dei messaggi e del campo di scrittura
  lineHeight: 'normal',
  width: 'normal',     // larghezza della colonna della conversazione
  font: 'inter',
  contrast: 'normal',
  motion: 'normal',
}

export const OPTIONS = {
  scale: [85, 90, 100, 110, 125, 150],
  textSize: [{ value: 13.5, label: 'Piccolo' }, { value: 14.5, label: 'Normale' }, { value: 16, label: 'Grande' }, { value: 17.5, label: 'Molto grande' }],
  lineHeight: [{ value: 'compact', label: 'Compatta' }, { value: 'normal', label: 'Normale' }, { value: 'relaxed', label: 'Ariosa' }],
  width: [{ value: 'narrow', label: 'Stretta' }, { value: 'normal', label: 'Normale' }, { value: 'wide', label: 'Ampia' }, { value: 'full', label: 'Tutto lo spazio' }],
  font: [{ value: 'inter', label: 'Inter' }, { value: 'system', label: 'Di sistema' }],
}

const WIDTHS = { narrow: '660px', normal: '780px', wide: '980px', full: '100%' }
const LINES = { compact: 1.5, normal: 1.68, relaxed: 1.85 }

function read() {
  try { return { ...DEFAULTS, ...JSON.parse(localStorage.getItem(KEY) || '{}') } } catch { return { ...DEFAULTS } }
}

let current = read()
const subs = new Set()

/** Applica le preferenze al documento. */
export function applyAppearance(a = current) {
  const root = document.documentElement
  const s = root.style
  s.setProperty('--chat-text', `${a.textSize}px`)
  s.setProperty('--chat-line', String(LINES[a.lineHeight] || LINES.normal))
  s.setProperty('--chat-w', WIDTHS[a.width] || WIDTHS.normal)
  const zoom = a.scale && a.scale !== 100 ? a.scale / 100 : 1
  s.zoom = zoom === 1 ? '' : String(zoom)
  // le misure in vh/vw del CSS si dividono per lo zoom, altrimenti la pagina sborderebbe dalla finestra
  s.setProperty('--ui-zoom', String(zoom))
  root.classList.toggle('font-system', a.font === 'system')
  root.classList.toggle('high-contrast', a.contrast === 'high')
  root.classList.toggle('reduce-motion', a.motion === 'reduced')
}

export function getAppearance() { return current }

export function setAppearance(patch) {
  current = { ...current, ...(typeof patch === 'function' ? patch(current) : patch) }
  try { localStorage.setItem(KEY, JSON.stringify(current)) } catch { /* empty */ }
  applyAppearance(current)
  subs.forEach((f) => f())
}

export function resetAppearance() {
  setAppearance({ ...DEFAULTS, followSystem: current.followSystem })
}

export function useAppearance() {
  return useSyncExternalStore((f) => { subs.add(f); return () => subs.delete(f) }, getAppearance)
}

/** Tema del sistema operativo in questo momento. */
export const systemTheme = () => (window.matchMedia?.('(prefers-color-scheme: light)').matches ? 'light' : 'dark')
