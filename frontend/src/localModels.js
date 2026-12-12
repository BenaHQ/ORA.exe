export const LOCAL_ENGINES = [
  { value: 'llamacpp', label: 'llama.cpp' },
  { value: 'strata', label: 'Strata' },
  { value: 'extensa', label: 'Extensa' },
]

export function localValue(engine, modelId) {
  return engine && modelId ? `local:${engine}:${modelId}` : 'local'
}

export function localSelection(value) {
  const parsed = /^local:(llamacpp|strata|extensa):([^:]+)$/.exec(value || '')
  return parsed ? { engine: parsed[1], modelId: parsed[2] } : null
}

export function engineLabel(engine) {
  return LOCAL_ENGINES.find((item) => item.value === engine)?.label || 'Engine locale'
}

export function isChatModel(model) {
  return Boolean(model?.meta?.architecture && !model.load_error && !['audio', 'transcription', 'image', 'embedding'].includes(model.kind))
}

/** Modelli che un engine può caricare, dall'elenco già letto nello store. */
export function engineModels(app, engine) {
  if (engine === 'strata') return app.strataModels || []
  if (engine === 'extensa') return app.extensaModels || []
  return (app.models || []).filter(isChatModel)
}

export function engineListLoaded(app, engine) {
  const key = engine === 'strata' ? 'strataModels' : engine === 'extensa' ? 'extensaModels' : 'models'
  return Boolean(app.loaded?.[key])
}

export function findLocalModel(app, selection) {
  if (!selection) return undefined
  const own = engineModels(app, selection.engine).find((m) => m.id === selection.modelId)
  return own ?? (selection.engine === 'strata' ? (app.models || []).find((m) => m.id === selection.modelId) : undefined)
}

export function chooseLocalModel(app, model, engine = 'llamacpp') {
  const value = localValue(engine, model?.id)
  app.setOptions((previous) => {
    if (previous.model === value) return previous
    const recommended = previous.auto_sampling !== false ? model?.recommended?.values : null
    return {
      ...previous,
      model: value,
      sampling: recommended ? { ...previous.sampling, ...recommended } : previous.sampling,
    }
  })
}
