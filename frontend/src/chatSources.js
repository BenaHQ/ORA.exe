function safeUrl(value) {
  try {
    const url = new URL(value)
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null
    url.hash = ''
    return url
  } catch { return null }
}

function messageSources(message) {
  if (message.role === 'user' || message.role === 'assistant') {
    return Array.isArray(message.meta?.sources) ? message.meta.sources.filter((source) =>
      ['file', 'memory'].includes(source?.kind) || (message.meta.portable && ['reference', 'read'].includes(source?.kind))) : []
  }
  if (message.role !== 'tool' || (message.meta?.status && message.meta.status !== 'ok')) return []
  if (Array.isArray(message.meta?.sources)) return message.meta.sources
  if (message.name === 'web_search') {
    return [...(message.content || '').matchAll(/^\[\d+\] ([^\r\n]*)\r?\n(https?:\/\/[^\r\n]+)/gm)]
      .map(([, title, url]) => ({ title, url: url.trim(), kind: 'search' }))
  }
  if (message.name === 'fetch_url' && message.content) {
    return [{ url: message.meta?.args?.url, kind: 'read' }]
  }
  return []
}

function webSource(source, message) {
  const url = safeUrl(source?.url)
  if (!url || !['search', 'read'].includes(source.kind)) return null
  const content = source.kind === 'read' && message.role === 'tool' && message.name === 'fetch_url'
    ? message.content : ''
  const excerpt = content?.replace(/^[^\r\n]*\r?\nFonte: [^\r\n]*\r?\n\r?\n/, '').trim()
  return {
    url: url.href,
    host: url.hostname,
    kind: source.kind,
    title: typeof source.title === 'string' ? source.title : '',
    snippet: typeof source.snippet === 'string' ? source.snippet : '',
    excerpt,
  }
}

function webOperation(message, results) {
  const { args, source_context: context, status } = message.meta || {}
  const operation = { id: message.id, status: status || 'ok', results }
  if (status === 'error' || status === 'denied') operation.detail = message.content?.slice(0, 500)
  if (message.name === 'fetch_url') {
    const url = safeUrl(context?.requested_url || args?.url)
    return { ...operation, kind: 'read', requestedUrl: url?.href }
  }
  return {
    ...operation, kind: 'search',
    query: typeof args?.query === 'string' ? args.query.trim().slice(0, 400) : '',
    provider: context?.provider,
    region: context?.region,
    period: context?.period ?? args?.period,
  }
}

const DOC_REF = /^#doc-([0-9a-f]{16})-([1-9][0-9]*)-[0-9a-f]{12}$/
const FILE_REF = /^#file-[0-9a-f]{32}$/
const MEMORY_REF = /^#memory-[0-9a-f]{32}$/
const LOCAL_CITATION = /\]\((#(?:file-[0-9a-f]{32}|memory-[0-9a-f]{32}|doc-[0-9a-f]{16}-[1-9][0-9]*-[0-9a-f]{12}))\)/g

export function documentLocation(page, ordinal, ocr) {
  return page ? `Pagina ${page}${ocr ? ' · OCR' : ''}` : `Estratto ${ordinal}`
}

function mediaClock(ms) {
  const seconds = Math.floor(ms / 1000)
  return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`
}

export function sourceLocation(source) {
  if (source.kind === 'reference') return source.location || 'Archivio'
  const medium = source.media_type?.split('/')[0]
  if (medium === 'image') return 'Immagine'
  if (Number.isFinite(source.start_ms) && Number.isFinite(source.end_ms)) {
    const type = medium === 'video' ? 'Video' : 'Audio'
    const label = { soundtrack: 'Audio del video', visual: 'Scena' }[source.matched_track] ?? type
    return `${label} · ${mediaClock(source.start_ms)}–${mediaClock(source.end_ms)}`
  }
  return documentLocation(source.page, source.ordinal, source.ocr)
}

export function originalDocumentUrl(docId, { chatId, page, startMs, endMs } = {}) {
  const scope = chatId ? `?chat_id=${encodeURIComponent(chatId)}` : ''
  const fragment = page ? `#page=${page}` : Number.isFinite(startMs) && Number.isFinite(endMs)
    ? `#t=${startMs / 1000},${endMs / 1000}` : ''
  return `/api/documents/${encodeURIComponent(docId)}/original${scope}${fragment}`
}

export function archiveAssetUrl(chatId, assetId, page) {
  const fragment = Number.isInteger(page) && page > 0 ? `#page=${page}` : ''
  return `/api/chats/${encodeURIComponent(chatId)}/archive-assets/${encodeURIComponent(assetId)}${fragment}`
}

export function indexChatSources(messages) {
  const all = new Map()
  const byTurn = new Map()
  const byAnswer = new Map()
  const research = []
  const researchByTurn = new Map()
  const knownReferences = new Map()
  let turn = new Map()
  let turnResearch
  let turnId = null
  const addWeb = (map, src) => {
    const earlier = map.get(src.url)
    if (earlier?.kind === 'read' && src.kind !== 'read') return
    map.set(src.url, {
      ...src,
      title: src.title || earlier?.title || src.host,
      snippet: src.snippet || earlier?.snippet,
      excerpt: src.excerpt || earlier?.excerpt,
    })
  }
  for (const m of messages) {
    if (m.role === 'user') {
      turn = new Map()
      turnResearch = []
      turnId = m.id
      byTurn.set(turnId, turn)
      researchByTurn.set(turnId, turnResearch)
    }
    const results = []
    for (const src of messageSources(m)) {
      if (src?.kind === 'file') {
        if (!FILE_REF.test(src.ref) || typeof src.title !== 'string' || typeof src.snippet !== 'string' ||
            typeof src.path !== 'string' || !Number.isInteger(src.ordinal) || src.ordinal < 1 ||
            (src.page != null && (!Number.isInteger(src.page) || src.page < 1))) continue
        const source = /^[0-9a-f]{64}$/.test(src.sha256) ? src : { ...src, sha256: null }
        knownReferences.set(src.ref, source)
        turn.set(src.ref, source)
        all.set(src.ref, source)
        continue
      }
      if (src?.kind === 'document') {
        const parts = DOC_REF.exec(src.ref)
        if (parts?.[1] !== src.doc_id || Number(parts?.[2]) !== src.ordinal ||
            typeof src.title !== 'string' || typeof src.snippet !== 'string') continue
        knownReferences.set(src.ref, src)
        turn.set(src.ref, src)
        all.set(src.ref, src)
        continue
      }
      if (src?.kind === 'memory') {
        if (!MEMORY_REF.test(src.ref)) continue
        if (src.via !== 'search' || !turn.has(src.ref)) turn.set(src.ref, src)
        if (src.via !== 'search' || !all.has(src.ref)) all.set(src.ref, src)
        continue
      }
      if (src?.kind === 'reference') {
        if (!(FILE_REF.test(src.ref) || DOC_REF.test(src.ref) || MEMORY_REF.test(src.ref)) || typeof src.title !== 'string') continue
        knownReferences.set(src.ref, src)
        turn.set(src.ref, src)
        all.set(src.ref, src)
        continue
      }
      const source = webSource(src, m)
      if (!source) continue
      addWeb(turn, source)
      addWeb(all, source)
      results.push(source)
    }
    if (m.role === 'tool' && ['web_search', 'fetch_url'].includes(m.name)) {
      const operation = webOperation(m, results)
      research.push(operation)
      turnResearch?.push(operation)
    }
    if (m.role === 'assistant' && turnId) {
      for (const [, ref] of (m.content || '').matchAll(LOCAL_CITATION)) {
        if (!turn.has(ref) && knownReferences.has(ref)) turn.set(ref, knownReferences.get(ref))
      }
      byAnswer.set(m.id, turnId)
    }
  }
  return { all: [...all.values()], byTurn, byAnswer, research, researchByTurn }
}
