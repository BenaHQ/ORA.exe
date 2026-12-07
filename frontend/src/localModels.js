export const LOCAL_ENGINES = [
  { value: 'llamacpp', label: 'llama.cpp' },
  { value: 'strata', label: 'Strata' },
]

export function localValue(engine, modelId) {
  return engine && modelId ? `local:${engine}:${modelId}` : 'local'
}

export function localSelection(value) {
  const parsed = /^local:(llamacpp|strata):([^:]+)$/.exec(value || '')
  return parsed ? { engine: parsed[1], modelId: parsed[2] } : null
}

export function engineLabel(engine) {
  return LOCAL_ENGINES.find((item) => item.value === engine)?.label || 'Engine locale'
}

export function isChatModel(model) {
  return Boolean(model?.meta?.architecture && !model.load_error && !['audio', 'transcription', 'image', 'embedding'].includes(model.kind))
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
