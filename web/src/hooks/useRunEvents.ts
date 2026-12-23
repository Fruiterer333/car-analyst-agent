import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Call, Status } from '../api'

export interface LogEntry extends Partial<Call> {
  seq: number
  message?: string
}
function appendEvent(events: LogEntry[], next: LogEntry) {
  return events.some((e) => e.seq === next.seq) ? events : [...events, next]
}
export function useRunEvents(id: string, enabled: boolean) {
  const client = useQueryClient()
  const [events, setEvents] = useState<LogEntry[]>([])
  const [reconnecting, setReconnecting] = useState(false)
  const [status, setStatus] = useState<Status>()
  useEffect(() => {
    setEvents([])
    setReconnecting(false)
    setStatus(undefined)
    if (!enabled || !id) return
    const source = new EventSource('/api/runs/' + id + '/events')
    let sequence = 0
    source.onopen = () => {
      sequence = 0
      setReconnecting(false)
    }
    source.onerror = () => setReconnecting(true)
    const append = (e: MessageEvent) => {
      const item = JSON.parse(e.data)
      const seq = item.seq ?? sequence + 1
      sequence++
      setEvents((prev) => appendEvent(prev, { ...item, seq }))
    }
    source.addEventListener('tool_call', append)
    source.addEventListener('warning', append)
    source.addEventListener('status', (e: MessageEvent) =>
      setStatus(JSON.parse(e.data).status),
    )
    source.addEventListener('done', () => {
      source.close()
      void client.invalidateQueries({ queryKey: ['run', id] })
      void client.invalidateQueries({ queryKey: ['session'] })
    })
    return () => source.close()
  }, [client, id, enabled])
  return { events, reconnecting, status }
}
