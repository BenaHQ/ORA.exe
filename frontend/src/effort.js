// Livelli di ragionamento: nomi, ordine e scelta corrente per modello locale o CLI cloud.

export const EFFORT_LABELS = {
  off: 'Spento', none: 'Spento', minimal: 'Minimo', low: 'Basso', medium: 'Medio', high: 'Alto',
  xhigh: 'Molto alto', max: 'Massimo', ultra: 'Ultra',
}
export const effortLabel = (e) => Object.hasOwn(EFFORT_LABELS, e) ? EFFORT_LABELS[e] : e
export const ollamaThinkingLabel = (value) => value === true ? 'Acceso' : value === false ? 'Spento' : effortLabel(value)

/** Provider CLI selezionato, o null se la chat usa il modello locale. */
export function cliProvider(options, providers) {
  const m = options.model || 'local'
  if (!m.startsWith('cli:')) return null
  const pid = { gemini: 'antigravity' }[m.split(':')[1]] || m.split(':')[1]
  return providers.find((p) => p.id === pid) || { id: pid, name: pid, models: [] }
}

/** Scelta salvata per il provider: { model, effort }, con il modello risolto nel catalogo. */
export function cliChoice(options, provider) {
  const c = (options.cli || {})[provider.id] || {}
  const models = provider.models || []
  const entry = models.find((m) => m.id === (c.model || '')) || models[0] || null
  const effort = entry && c.effort && entry.efforts.includes(c.effort) ? c.effort : ''
  return { model: entry?.id ?? (c.model || ''), effort, entry }
}

/** Effort locale scelto ('' = predefinito, 'off' = spento). Compatibile con il vecchio interruttore. */
export function localEffort(options) {
  if (options.effort !== undefined) return options.effort
  return options.thinking === false ? 'off' : ''
}

/** Voci del menu per il modello locale caricato, in base a cosa accetta il suo chat template. */
export function localEffortItems(caps) {
  const efforts = caps?.efforts || []
  const items = [{
    value: '',
    label: efforts.length ? 'Predefinito' : 'Acceso',
    hint: caps?.default ? effortLabel(caps.default) : '',
  }]
  for (const e of efforts) items.push({ value: e, label: effortLabel(e) })
  if (!caps || caps.can_off) items.push({ value: 'off', label: 'Spento' })
  return items
}

/** Voci del menu per un modello cloud. */
export function cliEffortItems(entry) {
  const items = [{ value: '', label: 'Predefinito', hint: entry?.default_effort ? effortLabel(entry.default_effort) : '' }]
  for (const e of entry?.efforts || []) items.push({ value: e, label: effortLabel(e) })
  return items
}
