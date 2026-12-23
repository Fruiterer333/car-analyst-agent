import { api } from './index'
export interface Archive {
  name: string
  models: string[]
  configs: string[]
  task_count: number
  started_at: string | null
  ended_at: string | null
  git_commit: string
  contract_version: string
}
export interface Scored {
  run_id: string
  task_id: string
  model: string
  category: string
  config_name: string
  judge_failed: boolean
  correct: boolean | null
  repeat: number
  failure_type: string | null
  error_category: string | null
  failure_bucket: string | null
  error_category_present: boolean
  status: string
  latency_s: number
}
interface ScorePair {
  majority: number | null
  per_run: number | null
}
type Indicators = Record<
  'completion_rate' | 'clarify_recall' | 'false_clarify_rate',
  number | null
>
export type AblationMetric =
  | 'L1'
  | 'L2'
  | 'clarify_recall'
  | 'false_clarify_rate'
  | 'syn_consistency'
export interface Group {
  model: string
  config: string
  majority: Indicators
  per_run: Indicators
  syn_consistency: ScorePair
  mean_latency_s: number | null
  cost: {
    currency: string
    cached?: number | null
    cached_total?: number | null
    ordinary_total: number | null
  }
}
export interface Summary {
  main_table: {
    model: string
    config: string
    category: string
    majority: number | null
    per_run: number | null
  }[]
  ablations: {
    model: string
    config: string
    delta_pp: Record<AblationMetric, number | null>
  }[]
  groups: Group[]
}
export interface Detail {
  record: {
    final: { conclusion: string; key_numbers: unknown[] }
    scores: {
      match_ratio: unknown
      match_transform: unknown
      rubric: unknown
      constraints: unknown
    }
  }
  task: { question: string; gold: Record<string, unknown> } | null
  tool_calls: { tool: string; ok: boolean; elapsed_s: number; args: unknown }[]
}
export const pct = (value: number | null) =>
  value === null ? '无样本' : (100 * value).toFixed(2) + '%'
export function rate(rows: Scored[]) {
  const scored = rows.filter((r) => r.correct !== null)
  return scored.length
    ? scored.filter((r) => r.correct).length / scored.length
    : null
}
export function majorityAccuracy(rows: Scored[]) {
  const tasks = new Map<string, { right: number; count: number }>()
  for (const row of rows) {
    if (row.correct === null) continue
    const score = tasks.get(row.task_id) ?? { right: 0, count: 0 }
    score.count++
    if (row.correct) score.right++
    tasks.set(row.task_id, score)
  }
  if (!tasks.size) return null
  return (
    [...tasks.values()].filter((s) => s.right > s.count / 2).length / tasks.size
  )
}
export function repeatRates(rows: Scored[]) {
  return [...new Set(rows.map((row) => row.repeat))]
    .map((n) => rate(rows.filter((row) => row.repeat === n)))
    .filter((v): v is number => v !== null)
}

export async function allRecords(name: string) {
  const rows: Scored[] = []
  for (let page = 1; ; page++) {
    const data = await api<{ total: number; items: Scored[] }>(
      `/eval/${encodeURIComponent(name)}/records?page=${page}&page_size=500`,
    )
    rows.push(...data.items)
    if (rows.length >= data.total || !data.items.length) return rows
  }
}
