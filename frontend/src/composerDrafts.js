import { useMemo, useSyncExternalStore } from 'react'

const EMPTY_DRAFT = Object.freeze({ text: '', textVersion: '', attachments: [] })
const SIGNATURE = 'lumen-composer-drafts'
const editors = new Map()
const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel(SIGNATURE) : null
let database

function connection() {
  if (!database) database = new Promise((resolve, reject) => {
    const request = indexedDB.open(SIGNATURE, 1)
    request.onupgradeneeded = () => request.result.createObjectStore('drafts')
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error)
  }).catch((error) => { database = null; throw error })
  return database
}

const writesSomething = (draft) => Boolean(draft.text || draft.attachments.length)
const scopeRange = (scope) => IDBKeyRange.bound([scope, ''], [scope, '\uffff'])

async function loadRecords(scope) {
  const db = await connection()
  return new Promise((resolve, reject) => {
    const request = db.transaction('drafts').objectStore('drafts').getAll(scopeRange(scope))
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error)
  })
}

async function saveDraft(scope, draft, revision, copyId, replace) {
  const db = await connection()
  return new Promise((resolve, reject) => {
    const transaction = db.transaction('drafts', 'readwrite')
    const records = transaction.objectStore('drafts')
    const request = records.get([scope, ''])
    let saved
    request.onsuccess = () => {
      const current = request.result
      if (current?.deleted) { saved = { deleted: true }; return }
      const conflict = !replace && (current?.revision ?? null) !== revision
      const record = { draft, revision: crypto.randomUUID(), copy: conflict ? copyId : '', updated: Date.now() }
      let recovery = null
      if (replace && current?.draft && writesSomething(current.draft)) {
        recovery = { ...current, copy: crypto.randomUUID(), updated: record.updated }
        records.put(recovery, [scope, recovery.copy])
      }
      saved = { conflict, record, recovery }
      const slot = [scope, record.copy]
      if (conflict && !writesSomething(draft)) records.delete(slot)
      else records.put(record, slot)
      if (!conflict) records.delete([scope, copyId])
    }
    transaction.oncomplete = () => resolve(saved)
    transaction.onerror = () => reject(transaction.error)
    transaction.onabort = () => reject(transaction.error)
  })
}

function createEditor(scope) {
  const subscribers = new Set()
  let state = { draft: EMPTY_DRAFT, ready: false, saving: false, error: false, conflict: false, recovery: null }
  let revision = null
  let copyId = null
  let changed = 0
  let saved = 0
  let writing = false
  let replacing = false
  let reading = null
  let deleted = false

  function publish(patch) {
    state = { ...state, ...patch }
    for (const listener of subscribers) listener()
  }

  async function flush() {
    if (deleted || writing || changed === saved) return
    writing = true
    let reopen = false
    publish({ saving: true, error: false })
    try {
      while (!deleted && changed !== saved) {
        const draft = state.draft
        const before = changed
        const replace = replacing
        replacing = false
        copyId ||= crypto.randomUUID()
        const result = await saveDraft(scope, draft, revision, copyId, replace)
        if (result.deleted) forget()
        if (deleted) break
        const { conflict, record, recovery } = result
        saved = before
        reopen = conflict && !writesSomething(draft)
        if (!conflict) revision = record.revision
        publish({ conflict: conflict && writesSomething(draft),
          recovery: recovery ?? (!conflict && state.recovery?.copy === copyId ? null : state.recovery) })
        if (!conflict) channel?.postMessage(scope)
      }
    } catch {
      publish({ error: true })
    } finally {
      writing = false
      publish({ saving: false })
      if (reopen) void refresh()
    }
  }

  function refresh(discardLocal = false) {
    if (deleted || reading || (!discardLocal && (writing || changed !== saved || state.conflict))) return reading
    const generation = changed
    reading = loadRecords(scope).then((records) => {
      if (deleted || changed !== generation) return
      const primary = records.find((item) => !item.copy)
      if (primary?.deleted) { forget(); return }
      const recovery = records.reduce((latest, item) => item.copy && (!latest || item.updated > latest.updated) ? item : latest, null)
      revision = primary?.revision ?? null
      saved = changed
      publish({ draft: primary?.draft ?? EMPTY_DRAFT, recovery, ready: true, conflict: false, error: false })
    }).catch(() => publish({ ready: true, error: true })).finally(() => { reading = null })
    return reading
  }

  function change(update, replace = false) {
    if (deleted) return
    const draft = update(state.draft)
    if (draft === state.draft && !replace) return
    changed += 1
    if (replace) replacing = true
    publish({ draft })
    void flush()
  }

  function forget() {
    deleted = true
    publish({ draft: EMPTY_DRAFT, ready: false, saving: false, error: false, conflict: false, recovery: null })
  }

  return {
    snapshot: () => state,
    subscribe: (listener) => {
      subscribers.add(listener)
      void refresh()
      return () => subscribers.delete(listener)
    },
    refresh,
    forget,
    change,
    useSaved: () => { if (!writing) void refresh(true) },
    useCurrent: () => { if (!writing) change((draft) => draft, true) },
    recover: () => {
      if (writing || !state.recovery) return
      const { copy, draft } = state.recovery
      copyId = copy
      change(() => draft, true)
    },
  }
}

channel?.addEventListener('message', ({ data }) => {
  if (typeof data === 'string') void editors.get(data)?.refresh()
  else if (data?.deleted) editors.get(data.scope)?.forget()
})

function editorFor(scope) {
  if (!editors.has(scope)) editors.set(scope, createEditor(scope))
  return editors.get(scope)
}

const draftScope = (chatId, projectId) => chatId ? `chat:${chatId}` : projectId ? `project:${projectId}` : 'new-chat'

export async function forgetComposerDraft(chatId, projectId) {
  const scope = draftScope(chatId, projectId)
  editors.get(scope)?.forget()
  const db = await connection()
  await new Promise((resolve, reject) => {
    const transaction = db.transaction('drafts', 'readwrite')
    const records = transaction.objectStore('drafts')
    records.delete(scopeRange(scope))
    records.put({ deleted: true }, [scope, ''])
    transaction.oncomplete = resolve
    transaction.onerror = () => reject(transaction.error)
    transaction.onabort = () => reject(transaction.error)
  })
  channel?.postMessage({ scope, deleted: true })
}

export function useComposerDraft(chatId, projectId) {
  const scope = draftScope(chatId, projectId)
  const editor = useMemo(() => editorFor(scope), [scope])
  const state = useSyncExternalStore(editor.subscribe, editor.snapshot, editor.snapshot)
  return { ...state, change: editor.change, useCurrent: editor.useCurrent, useSaved: editor.useSaved, recover: editor.recover }
}
