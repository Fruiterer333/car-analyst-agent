import { useQuery } from '@tanstack/react-query'

export const labels = {
  queued: '排队中',
  running: '运行中',
  answered: '已作答',
  clarification_needed: '待澄清',
  budget_exceeded: '预算耗尽',
  error: '出错',
} as const
export type Status = keyof typeof labels
export const active = (s?: Status) => s === 'queued' || s === 'running'
export interface Options {
  semantic_layer: boolean
  clarify: boolean
  self_check: boolean
  max_seconds: number
}
export const defaults: Options = {
  semantic_layer: true,
  clarify: true,
  self_check: true,
  max_seconds: 120,
}
export interface Meta {
  dataset?: "v1" | "v2"
  fake?: boolean
  models: Record<string, { configured: boolean; currency?: string }>
  config: Options
  data_min_date: string
  data_max_date: string
  sparse_periods: { start: string; end: string }[]
}
export interface Session {
  id: string
  title: string
  created_at: string
}
export interface Entry {
  dataset?: "v1" | "v2"
  id: string
  question: string
  status: Status
  parent_run_id: string | null
  model: string
  created_at: string
}
export interface SessionDetail extends Session {
  runs: Entry[]
}
export interface Clarification {
  ambiguity_type: string
  question: string
  options: string[]
}
export interface Answer {
  conclusion: string
  key_numbers: {
    name: string
    value: number
    unit: string
    sample_size: number | null
    result_ref: string | null
  }[]
  confidence: 'high' | 'medium' | 'low'
  caveats: string[]
  time_range_used: string | null
  metrics_used: string[]
  evidence: Record<string, unknown>[]
}
export interface Call {
  tool: string
  phase: string | null
  ok: boolean
  elapsed_s: number
  error_type: string | null
  result_ref: string | null
}
export interface Step extends Call {
  index: number
  args: Record<string, unknown>
  summary: string
}
type ErrorCategory = 'network' | 'budget' | 'agent' | null
export interface FollowupTime { start: string; end: string; label?: string | null }
export interface FollowupMetric { id: string; label: string }
export interface FollowupSnapshot {
  source_run_id: string; source_question: string
  time: FollowupTime | null; metric: FollowupMetric | null
}
export type FollowupStatus = 'inherited' | 'overridden' | 'not_used' | 'unknown' | 'absent' | 'pending'
export interface FollowupResult {
  source_run_id: string
  time: { status: FollowupStatus; used: FollowupTime | null; explicit: boolean; silent_expansion: boolean }
  metric: { status: FollowupStatus; used: string | null; explicit: boolean }
}
export interface FollowupCandidate {
  eligible: boolean; reason: string | null; time: FollowupTime | null; metric: FollowupMetric | null
}
export interface State {
  followup?: FollowupResult
  error_category?: ErrorCategory
  error_type?: string | null
  answer: Answer | null
  clarification: Clarification | null
  budget: {
    tokens: number
    llm_calls: number
    tool_calls: number
    elapsed_s: number
  }
  plan: string[]
  steps: Step[]
  check: {
    passed: boolean
    action: string
    issues: { check: string; message: string; severity: string }[]
  } | null
  stop_reason: string | null
}
export interface Run extends Entry {
  context_run_id?: string | null
  context_snapshot?: FollowupSnapshot | null
  followup_candidate?: FollowupCandidate
  session_id: string
  config: Options
  clarification_answer: string | null
  result: {
    state: State
    status: Status
    latency_s: number
    tokens: number
    trace_id: string | null
  } | null
  latency_s: number | null
  tokens: number | null
  cost_estimate: number | null
  error_type: string | null
  error_category: ErrorCategory
  error: string | null
  agent_session_dir: string
  trace_id: string | null
  finished_at: string | null
}
export interface Start {
  dataset?: "v1" | "v2"
  question: string
  model: string
  config: Options
  session_id?: string
  context_run_id?: string
}
export interface Job {
  run_id: string
  session_id: string
}
export interface Preview {
  columns: string[]
  rows: Record<string, unknown>[]
}
export async function api<T>(path: string, body?: unknown): Promise<T> {
  const r = await fetch(
    '/api' + path,
    body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        },
  )
  if (!r.ok) {
    const e = await r.json().catch(() => ({}))
    throw new Error(
      typeof e.detail === 'string' ? e.detail : '请求失败 · HTTP ' + r.status,
    )
  }
  return r.json()
}
export const useSessions = () =>
  useQuery({
    queryKey: ['sessions'],
    queryFn: () => api<Session[]>('/sessions'),
  })
export const sessionQuery = (id: string) => ({
  queryKey: ['session', id],
  queryFn: () => api<SessionDetail>('/sessions/' + id),
})
export const useRun = (id: string) =>
  useQuery({
    queryKey: ['run', id],
    queryFn: () => api<Run>('/runs/' + id),
    enabled: !!id,
    refetchInterval: (q) => (active(q.state.data?.status) ? 2500 : false),
  })
export const usePreview = (rid: string, ref: string, limit = 50) =>
  useQuery({
    queryKey: ['preview', rid, ref, limit],
    queryFn: () =>
      api<Preview>(
        `/runs/${rid}/results/${encodeURIComponent(ref)}?limit=${limit}`,
      ),
  })
