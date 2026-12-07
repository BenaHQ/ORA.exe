export function savedContext(messages) {
  const message = messages.findLast((item) => item.role === 'assistant')
  const meta = message?.meta
  if (!meta) return null
  const stats = meta.stats
  const context = meta.context ?? (stats?.n_ctx || stats?.prompt_tokens != null || meta.provider ? {
    model: meta.model,
    selection: meta.selection,
    limit: stats?.n_ctx,
    cli: Boolean(meta.provider),
  } : null)
  return context && { ...context, inputTokens: tokenCount(stats?.prompt_tokens), outputTokens: tokenCount(stats?.tokens) }
}

const tokenCount = (value) => Number.isSafeInteger(value) && value >= 0 ? value : null

export const contextInput = (context) => context?.inputTokens ?? context?.estimated_input

export const formatContextNumber = (value) => value.toLocaleString('it-IT')
