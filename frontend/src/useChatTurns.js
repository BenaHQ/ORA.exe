import { useCallback, useEffect, useRef, useState } from 'react'
import { api, streamGet } from './api'
import { useApp } from './store'

const EMPTY_LIVE = { text: '', reasoning: '', tools: [], cliTools: [], approval: null, input: null, status: '', context: null }
const EMPTY_QUEUE = { count: 0, items: [] }

export default function useChatTurns(chatId, setPanel, setActivityTab) {
  const { nav, toast, refreshChats, setRunning, setOptions } = useApp()
  const [messages, setMessages] = useState([])
  const [chat, setChat] = useState(null)
  const [live, setLive] = useState(null)
  const [loading, setLoading] = useState(Boolean(chatId))
  const [streaming, setStreaming] = useState(false)
  const [error, setError] = useState('')
  const [revisionFailed, setRevisionFailed] = useState('')
  const [revising, setRevising] = useState(false)
  const [plan, setPlan] = useState([])
  const [tick, setTick] = useState(0)
  const [queue, setQueue] = useState(EMPTY_QUEUE)
  const [recovered, setRecovered] = useState([])
  const observer = useRef(null)
  const mounted = useRef(false)

  const markRunning = useCallback((active) => {
    setRunning((previous) => {
      if (Boolean(previous[chatId]) === active) return previous
      if (active) return { ...previous, [chatId]: true }
      const remaining = { ...previous }
      delete remaining[chatId]
      return remaining
    })
  }, [chatId, setRunning])

  const observe = useCallback(async (restoreOptions = false) => {
    if (!chatId || !mounted.current) return
    observer.current?.abort()
    const ctl = new AbortController()
    observer.current = ctl
    let ended = false
    let cur = EMPTY_LIVE
    const update = (patch) => { cur = { ...cur, ...patch }; setLive(cur) }
    const updateQueue = (ev) => setQueue({ count: ev.queued || 0, items: ev.queue_items || [] })
    const save = (m) => setMessages((list) => list.some((item) => item.id === m.id) ? list : [...list, m])
    const onEvent = (ev) => {
      if (ctl.signal.aborted) return
      switch (ev.type) {
        case 'snapshot': {
          setChat(ev.chat || null)
          setMessages(ev.messages)
          setPlan(ev.chat?.meta?.plan || [])
          setError(ev.error || '')
          setRevisionFailed(ev.revision_failed || '')
          setRevising(Boolean(ev.revising))
          setLoading(false)
          setStreaming(ev.running)
          markRunning(ev.running)
          updateQueue(ev)
          setRecovered(ev.recovered || [])
          setTick((t) => t + 1)
          cur = ev.live || EMPTY_LIVE
          setLive(ev.running ? cur : null)
          if (restoreOptions) {
            const saved = ev.chat?.meta?.options
            setOptions((o) => {
              const next = { ...o, use_memory: true, planning: false, ...(ev.chat?.model ? { model: ev.chat.model } : {}), ...saved }
              if (!saved?.tools) {
                const tools = new Set(o.tools || [])
                if (next.use_memory) tools.add('memory')
                else tools.delete('memory')
                next.tools = [...tools]
              }
              return next
            })
            restoreOptions = false
          }
          break
        }
        case 'turn_started':
          cur = EMPTY_LIVE
          setLive(cur)
          setError('')
          setRevisionFailed('')
          updateQueue(ev)
          setStreaming(true)
          markRunning(true)
          break
        case 'history_changed':
          setMessages(ev.messages)
          setPlan(ev.plan)
          setRevisionFailed(ev.revision_failed)
          if (ev.revision_failed) {
            cur = EMPTY_LIVE
            setLive(cur)
          }
          break
        case 'queue': updateQueue(ev); break
        case 'recovery_changed': setRecovered(ev.recovered); break
        case 'user_saved': save(ev.message); break
        case 'assistant_saved': save(ev.message); update({ text: '', reasoning: '', cliTools: [], context: null }); break
        case 'context_usage': update({ context: ev.context }); break
        case 'token': update({ text: cur.text + ev.text, status: '' }); break
        case 'reasoning': update({ reasoning: cur.reasoning + ev.text }); break
        case 'tool_start':
          update({ tools: [...cur.tools, { id: ev.id, name: ev.name, label: ev.label, args: ev.args }] })
          break
        case 'approval': update({ approval: ev }); break
        case 'approval_closed':
          if (cur.approval?.id === ev.id) update({ approval: null })
          break
        case 'input_requested': update({ input: ev, status: '' }); break
        case 'input_closed':
          if (cur.input?.id === ev.id) update({ input: null })
          break
        case 'tool_result':
          save(ev.message)
          update({ tools: cur.tools.filter((t) => t.id !== ev.message.tool_call_id) })
          break
        case 'cli_tool': update({ cliTools: [...cur.cliTools, { name: ev.name, args: ev.args, status: ev.status }] }); break
        case 'status': update({ status: ev.text }); break
        case 'plan':
          setPlan(ev.items || [])
          if (ev.items?.length) { setPanel('activity'); setActivityTab('plan') }
          break
        case 'files_changed':
          setTick((t) => t + 1)
          if (ev.count) setPanel((p) => p || 'activity')
          break
        case 'compaction': {
          const ids = new Set(ev.ids || [])
          setChat((previous) => previous ? { ...previous, summary: ev.summary } : previous)
          setMessages((list) => list.map((m) => ids.has(m.id) ? { ...m, compacted: 1 } : m))
          toast('Contesto compattato automaticamente')
          break
        }
        case 'context_warning': toast(ev.text); break
        case 'title': refreshChats(); break
        case 'browser': setPanel('browser'); break
        case 'error': setError(ev.text); update({ status: '' }); break
        case 'end': ended = true; break
        default: break
      }
    }

    try {
      for (let attempt = 0; !ctl.signal.aborted; attempt += 1) {
        try {
          await streamGet(`/api/chats/${chatId}/events`, onEvent, ctl.signal)
          if (ended) break
          throw new Error('Connessione agli eventi della chat interrotta.')
        } catch (e) {
          if (ctl.signal.aborted) break
          if (e.status === 404) { nav('/'); break }
          if (attempt === 2) throw e
          await new Promise((resolve) => setTimeout(resolve, 400 * (attempt + 1)))
        }
      }
    } catch (e) {
      if (!ctl.signal.aborted) setError(e.message)
    } finally {
      if (observer.current === ctl && !ctl.signal.aborted) {
        observer.current = null
        setLoading(false)
        setStreaming(false)
        setRevising(false)
        setLive(null)
        setQueue(EMPTY_QUEUE)
        markRunning(false)
        refreshChats()
      }
    }
  }, [chatId, markRunning, nav, refreshChats, setActivityTab, setOptions, setPanel, toast])

  useEffect(() => {
    if (!chatId) return
    mounted.current = true
    observe(true)
    return () => {
      mounted.current = false
      observer.current?.abort()
      observer.current = null
      markRunning(false)
      refreshChats()
    }
  }, [chatId, markRunning, observe, refreshChats])

  const liveApproval = live?.approval?.id
  const approve = async (decision) => {
    if (!liveApproval) return
    try {
      const result = await api.post(`/api/chats/${chatId}/approve`, { id: liveApproval, decision })
      if (!result.ok) {
        toast('Questa richiesta è già stata risolta.')
        observe()
      }
    } catch (e) { toast(e.message, 'error') }
  }
  const stop = async () => {
    try { await api.post(`/api/chats/${chatId}/stop`) }
    catch (e) { toast(e.message, 'error') }
  }

  const replyInput = async (id, answers) => {
    try {
      const { ok } = await api.post(`/api/chats/${chatId}/input`, { id, answers })
      if (!ok) {
        toast('Questa richiesta si è già chiusa.')
        observe()
      }
    } catch (e) { toast(e.message, 'error') }
  }

  return { chat, messages, live, loading, streaming, error, revising, revisionFailed, plan, tick, queue, recovered,
    observe, approve, replyInput, stop }
}
