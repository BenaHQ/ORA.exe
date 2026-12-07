async function req(method, url, body, isForm, signal) {
  const opts = { method, headers: {}, signal }
  if (body !== undefined) {
    if (isForm) opts.body = body
    else { opts.body = JSON.stringify(body); opts.headers['Content-Type'] = 'application/json' }
  }
  const r = await fetch(url, opts)
  if (!r.ok) {
    let msg = `${r.status}`
    try {
      const j = await r.json()
      msg = Array.isArray(j.detail)
        ? j.detail.map((item) => item.msg).filter(Boolean).join(' · ')
        : j.detail || JSON.stringify(j)
    } catch { /* empty */ }
    throw Object.assign(new Error(msg), { status: r.status })
  }
  const ct = r.headers.get('content-type') || ''
  return ct.includes('json') ? r.json() : r.text()
}

export const api = {
  get: (u, { signal } = {}) => req('GET', u, undefined, false, signal),
  post: (u, b, { signal } = {}) => req('POST', u, b ?? {}, false, signal),
  put: (u, b) => req('PUT', u, b),
  del: (u) => req('DELETE', u),
  form: (u, fd, { signal } = {}) => req('POST', u, fd, true, signal),
}

/** Sottoscrive un flusso SSE senza legarlo alla durata del turno. */
export async function streamGet(url, onEvent, signal) {
  const r = await fetch(url, { signal, cache: 'no-store' })
  if (!r.ok) throw Object.assign(new Error(`Errore ${r.status}`), { status: r.status })
  if (!r.body || !r.headers.get('content-type')?.includes('text/event-stream')) {
    throw new Error('Il server non ha restituito gli eventi della chat.')
  }
  const reader = r.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += dec.decode(value, { stream: true })
    let i
    while ((i = buf.search(/\r?\n\r?\n/)) !== -1) {
      const chunk = buf.slice(0, i)
      buf = buf.slice(i).replace(/^\r?\n\r?\n/, '')
      const data = chunk.split(/\r?\n/).filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trimStart()).join('\n')
      if (data) onEvent(JSON.parse(data))
    }
  }
}

/** Carica i file allegati nella cartella di lavoro della chat; restituisce [{path, name, size}]. */
export async function uploadFiles(chatId, files) {
  const out = []
  for (const f of files || []) {
    const fd = new FormData()
    fd.append('file', f, f.name)
    out.push(await api.form(`/api/chats/${chatId}/upload`, fd))
  }
  return out
}

export async function submitChatTurn({ chatId, projectId, content, images, files, options, enqueue = false, revision }) {
  if (!chatId) {
    const chat = await api.post('/api/chats', { project_id: projectId || null, model: options.model })
    chatId = chat.id
  }
  const attachments = files?.length ? await uploadFiles(chatId, files) : []
  await api.post(`/api/chats/${chatId}/turn`, { content, images, options, attachments, enqueue, revision })
  return chatId
}

const gigabytes = new Intl.NumberFormat('it-IT', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
export const fmtDiskGb = (bytes) => `${gigabytes.format(bytes / 1e9)} GB`

export const fmtBytes = (n) => {
  if (!n && n !== 0) return '—'
  const u = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++ }
  return `${n.toFixed(n >= 100 || i === 0 ? 0 : 1)} ${u[i]}`
}

export const fmtNum = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : `${n ?? 0}`)

export const timeAgo = (t) => {
  const s = Date.now() / 1000 - t
  if (s < 60) return 'adesso'
  if (s < 3600) return `${Math.floor(s / 60)} min fa`
  if (s < 86400) return `${Math.floor(s / 3600)} h fa`
  if (s < 86400 * 7) return `${Math.floor(s / 86400)} g fa`
  return new Date(t * 1000).toLocaleDateString('it-IT', { day: 'numeric', month: 'short' })
}
