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
  const knownReferences = new Map()
  let turn = new Map()
  let turnId = null
  const addWeb = (map, url, src) => {
    const earlier = map.get(url.href)
    if (earlier?.kind === 'read' && src.kind !== 'read') return
    const title = src.title || earlier?.title || url.hostname
    const snippet = src.snippet || earlier?.snippet
    map.set(url.href, { url: url.href, host: url.hostname, title, snippet, kind: src.kind })
  }
  for (const m of messages) {
    if (m.role === 'user') {
      turn = new Map()
      turnId = m.id
      byTurn.set(turnId, turn)
    }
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
      const url = safeUrl(src?.url)
      if (!url || !['search', 'read'].includes(src.kind)) continue
      addWeb(turn, url, src)
      addWeb(all, url, src)
    }
    if (m.role === 'assistant' && turnId) {
      for (const [, ref] of (m.content || '').matchAll(LOCAL_CITATION)) {
        if (!turn.has(ref) && knownReferences.has(ref)) turn.set(ref, knownReferences.get(ref))
      }
      byAnswer.set(m.id, turnId)
    }
  }
  return { all: [...all.values()], byTurn, byAnswer }
}
