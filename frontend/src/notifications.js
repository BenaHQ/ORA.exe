// Notifiche di sistema per i turni in background (risposta pronta, approvazione o domanda in attesa).
const KEY = 'lumen-notify'

export const notificationsSupported = () => typeof window !== 'undefined' && 'Notification' in window

export function notificationsEnabled() {
  if (!notificationsSupported() || Notification.permission !== 'granted') return false
  try { return localStorage.getItem(KEY) !== 'off' } catch { return true }
}

export async function setNotificationsEnabled(on) {
  try { localStorage.setItem(KEY, on ? 'on' : 'off') } catch { /* empty */ }
  if (!on || !notificationsSupported()) return false
  if (Notification.permission === 'default') await Notification.requestPermission()
  return Notification.permission === 'granted'
}

const MESSAGES = {
  done: (title) => ['Risposta pronta', title],
  approval: (title) => ['Approvazione richiesta', title],
  input: (title) => ['Il modello ha una domanda', title],
}

/** Confronta due istantanee di “Attività delle chat” e restituisce gli eventi da notificare. */
export function activityChanges(previous, current) {
  if (!previous) return []
  const now = new Map(current.map((item) => [item.id, item]))
  const out = []
  for (const before of previous) {
    const after = now.get(before.id)
    if (!after) out.push({ kind: 'done', id: before.id, title: before.title })
    else if (after.status !== before.status && (after.status === 'approval' || after.status === 'input')) {
      out.push({ kind: after.status, id: after.id, title: after.title })
    }
  }
  for (const after of current) {
    if (!previous.some((item) => item.id === after.id) && (after.status === 'approval' || after.status === 'input')) {
      out.push({ kind: after.status, id: after.id, title: after.title })
    }
  }
  return out
}

export function notifyActivity(change, { activeChatId, onOpen }) {
  if (!notificationsEnabled()) return
  const watching = document.visibilityState === 'visible' && document.hasFocus() && activeChatId === change.id
  if (watching) return
  const [head, body] = MESSAGES[change.kind](change.title || 'Chat')
  try {
    const n = new Notification(head, { body, tag: `lumen-${change.id}-${change.kind}`, icon: '/favicon.svg', silent: change.kind === 'done' })
    n.onclick = () => { window.focus(); onOpen(change.id); n.close() }
  } catch { /* alcuni browser consentono le notifiche solo dal service worker */ }
}
