import { useEffect, useRef, useState } from 'react'
import { requestBinary } from '@/api/client'
import { errorMessage } from '@/lib/errors'
import { runIsActive, type AgentRun } from './api'
import { parseActivityFrames, type ActivityEvent } from './activity'

/** Consume the existing authenticated event stream, resuming after the last received event. */
export function useAgentEvents(projectId: string, run: AgentRun, enabled: boolean) {
  const [events, setEvents] = useState<ActivityEvent[]>([])
  const [error, setError] = useState<string>()
  const [loading, setLoading] = useState(true)
  const cursor = useRef(0)
  const expectedSeq = useRef(run.event_seq)
  const active = runIsActive(run)
  useEffect(() => { expectedSeq.current = run.event_seq }, [run.event_seq])
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    let attempts = 0
    const connect = async () => {
      try {
        const response = await requestBinary(`/projects/${projectId}/agent-runs/${run.id}/events?after_seq=${cursor.current}`, {
          signal: controller.signal, headers: { Accept: 'text/event-stream' },
        })
        if (!response.body) throw new Error('暂时无法读取执行记录')
        const reader = response.body.getReader()
        const decoder = new TextDecoder()
        let buffer = ''
        setError(undefined)
        try {
          for (;;) {
            const { done, value } = await reader.read()
            buffer += decoder.decode(value, { stream: !done })
            const parsed = parseActivityFrames(buffer)
            buffer = parsed.rest
            const received = parsed.events.filter((event) => event.seq > cursor.current)
            if (received.length) cursor.current = received.at(-1)!.seq
            if (received.length && !controller.signal.aborted) {
              attempts = 0
              setEvents((previous) => [...previous, ...received])
              if (cursor.current >= expectedSeq.current) setLoading(false)
            }
            if (done) { if (!controller.signal.aborted) setLoading(false); break }
          }
        } finally { await reader.cancel().catch(() => {}); reader.releaseLock() }
        if (active && !controller.signal.aborted) timer = setTimeout(() => void connect(), 2000)
      } catch (cause) {
        if (controller.signal.aborted) return
        if (++attempts <= 3) timer = setTimeout(() => void connect(), 1000 * attempts)
        else { setError(errorMessage(cause)); setLoading(false) }
      }
    }
    void connect()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [projectId, run.id, active, enabled])
  return { events, error, loading }
}
