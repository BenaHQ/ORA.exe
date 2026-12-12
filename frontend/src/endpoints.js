export function modelOverrides(endpoint, modelId) {
  const overrides = endpoint?.model_overrides
  return overrides && Object.hasOwn(overrides, modelId) ? overrides[modelId] : null
}

export function apiCapabilities(endpoint, modelId) {
  if (!endpoint) return null
  const override = modelOverrides(endpoint, modelId)
  return {
    tools: override?.tools ?? endpoint.tools,
    vision: override?.vision ?? endpoint.vision,
    context_tokens: override?.context_tokens ?? endpoint.context_tokens,
    max_output_tokens: override?.max_output_tokens ?? endpoint.max_output_tokens,
    include_usage: override?.include_usage ?? endpoint.include_usage,
    thinking_values: override?.thinking_values ?? endpoint.thinking_values,
  }
}

export function apiSelection(model, endpoints) {
  const parsed = /^api:([^:]+):(.+)$/.exec(model || '')
  if (!parsed) return null
  const [, id, modelId] = parsed
  const endpoint = endpoints.find((item) => item.id === id)
  return { modelId, endpoint, capabilities: apiCapabilities(endpoint, modelId) }
}
