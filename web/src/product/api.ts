/**
 * 集中式数据访问层（唯一包含接口请求、SSE 订阅、图表地址拼接与后端数据映射的文件）
 * 严格遵循：不修改后端接口（统一前缀 /api），不内置示例回答、数字或工具记录。
 */

export type RunStatus =
  | "queued"
  | "running"
  | "answered"
  | "clarification_needed"
  | "budget_exceeded"
  | "error";

export interface AgentConfig {
  semantic_layer: boolean;
  clarify: boolean;
  self_check: boolean;
  max_seconds: number;
}

export interface ModelOption {
  id: string;
  label: string;
  description?: string;
}

export interface SparsePeriod {
  label: string;
  start?: string;
  end?: string;
  note?: string;
}

export interface MetaInfo {
  dataset?: "v1" | "v2"
  fake?: boolean;
  models: ModelOption[];
  default_model: string;
  default_config: AgentConfig;
  coverage: {
    start?: string;
    end?: string;
    total_records?: number;
    summary?: string;
  };
  sparse_periods: SparsePeriod[];
  example_questions: string[];
}

export interface MetricItem {
  name: string;
  label: string;
  description?: string;
  unit?: string;
  sql?: string;
  notes?: string | string[];
}

export interface DimensionItem {
  name: string;
  label: string;
  description?: string;
  data_type?: string;
  queryable?: boolean;
  sample_values?: string[];
}

export interface MetricsCatalog {
  tables?: Record<string, unknown>[];
  relationships?: Record<string, unknown>[];
  time_fields?: Record<string, unknown>[];
  metrics: MetricItem[];
  dimensions: DimensionItem[];
}

export interface WeeklyVolumePoint {
  week: string;
  volume: number;
  is_sparse?: boolean;
}

export interface DimensionValueItem {
  value: string;
  count?: number;
}

export interface KeyNumber {
  name: string;
  value: number | string;
  unit?: string;
  sample_size?: number;
}

export interface RunAnswer {
  conclusion: string;
  key_numbers?: KeyNumber[];
  caveats?: string[];
  confidence?: string;
}

export interface RunClarification {
  question: string;
  options: string[];
}

export interface SqlSnippet {
  title?: string;
  sql: string;
  ref?: string;
}

export interface ResultTablePreview {
  ref: string;
  title?: string;
  columns: string[];
  rows: unknown[][];
  total?: number;
  loaded?: boolean;
}

export interface ChartAttachment {
  file: string;
  title?: string;
}

export interface RunStepEvent {
  id: string;
  label: string;
  detail?: string;
  status: "running" | "done" | "error";
  timestamp: number;
}

export interface RunRecord {
  dataset?: "v1" | "v2";
  metricLabels?: Record<string, string>;
  contextRunId?: string;
  contextSnapshot?: import('../api').FollowupSnapshot;
  followup?: import('../api').FollowupResult;
  followupCandidate?: import('../api').FollowupCandidate;
  id: string;
  session_id?: string;
  question: string;
  status: RunStatus;
  answer?: RunAnswer;
  clarification?: RunClarification;
  selectedClarification?: string;
  sqlQueries: SqlSnippet[];
  resultRefs: ResultTablePreview[];
  charts: ChartAttachment[];
  steps: RunStepEvent[];
  errorMessage?: string;
  connectionWarning?: string;
  createdAt?: string;
  durationSeconds?: number;
}

export interface SessionSummary {
  id: string;
  title: string;
  updatedAt?: string;
  runCount?: number;
  isSample?: boolean;
}

export interface SessionDetail {
  id: string;
  title: string;
  runs: RunRecord[];
}

export interface EvalRunItem {
  label?: string;
  name: string;
  createdAt?: string;
  model?: string;
  total?: number;
  accuracy?: number;
}

export interface EvalCategoryStat {
  category: string;
  total?: number;
  passed?: number;
  accuracy: number;
}

export interface EvalSummary {
  name: string;
  total?: number;
  passed?: number;
  accuracy?: number;
  categories: EvalCategoryStat[];
  extraMetrics: Array<{ label: string; value: string | number }>;
}

export interface EvalRecordItem {
  id: string;
  question: string;
  category?: string;
  passed?: boolean;
  statusLabel?: string;
  score?: number;
  expected?: string;
  actual?: string;
  reason?: string;
  sql?: string;
  durationSeconds?: number;
  raw: Record<string, unknown>;
}

import {
  api,
  type Meta,
  type Run,
  type SessionDetail as BackendSession,
  type Start,
  type Job,
  type Preview,
} from "../api";
import {
  allRecords,
  type Archive,
  type Scored,
  type Summary,
  type Detail,
} from "../api/evaluation";
export const DEFAULT_AGENT_CONFIG: AgentConfig = {
  semantic_layer: true,
  clarify: true,
  self_check: true,
  max_seconds: 120,
};
export const PROMPT_EXAMPLE_QUESTIONS = [
  "最近90天成交量前五的车型有哪些？",
  "最近30天成交量前五的车型有哪些？",
  "最近卖得好的车型有哪些？",
];
const enc = encodeURIComponent;
export async function fetchMeta(dataset?: string): Promise<MetaInfo> {
  const m = await api<Meta>("/meta" + (dataset ? `?dataset=${enc(dataset)}` : ""));
  const candidates = m.fake
    ? [{ id: "demo", label: "离线演示" }]
    : [
        { id: "deepseek", label: "DeepSeek Flash" },
        { id: "deepseek-v4-pro", label: "DeepSeek V4 Pro" },
      ];
  const models = candidates.filter(({ id }) => m.models[id]?.configured);
  return {
    models,
    default_model: models[0]?.id || "",
    default_config: m.config,
    coverage: { start: m.data_min_date, end: m.data_max_date },
    sparse_periods: m.sparse_periods.map((p) => ({
      ...p,
      label: `${p.start} 至 ${p.end}`,
    })),
    example_questions: PROMPT_EXAMPLE_QUESTIONS,
    fake: m.fake,
    dataset: m.dataset,
  };
}
export async function fetchSessions(): Promise<SessionSummary[]> {
  return api("/sessions");
}
export function mapRun(r: Run): RunRecord {
  const state = r.result?.state;
  const steps = state?.steps || [];
  const refs = [
    ...new Set(
      steps
        .filter((s) => s.ok && s.tool === "run_sql" && s.result_ref)
        .map((s) => s.result_ref!),
    ),
  ];
  return {
    id: r.id,
    dataset: r.dataset,
    contextRunId: r.context_run_id || undefined,
    contextSnapshot: r.context_snapshot || undefined,
    followup: state?.followup,
    followupCandidate: r.followup_candidate,
    session_id: r.session_id,
    question: r.question,
    status: r.status,
    answer: state?.answer
      ? {
          ...state.answer,
          key_numbers: state.answer.key_numbers.map((k) => ({
            ...k,
            sample_size: k.sample_size ?? undefined,
          })),
        }
      : undefined,
    clarification: state?.clarification || undefined,
    createdAt: r.created_at,
    durationSeconds: r.latency_s ?? undefined,
    errorMessage: r.error || state?.stop_reason || undefined,
    sqlQueries: steps
      .filter((s) => typeof s.args.sql === "string")
      .map((s) => ({
        sql: String(s.args.sql),
        ref: s.result_ref || undefined,
      })),
    resultRefs: refs.map((ref) => ({ ref, columns: [], rows: [] })),
    charts: steps.flatMap((s) => {
      if (s.tool !== "make_chart" || !s.ok) return [];
      try {
        const file = JSON.parse(s.summary).chart_path?.split("/").pop();
        const spec = s.args.chart_spec as { title?: string } | undefined;
        return /^[a-f0-9]{32}\.png$/.test(file)
          ? [{ file, title: spec?.title }]
          : [];
      } catch {
        return [];
      }
    }),
    steps: steps.map((s) => ({
      id: String(s.index),
      label: `${s.tool}${s.ok ? "" : " · 失败"}`,
      detail: s.summary,
      status: s.ok ? "done" : "error",
      timestamp: 0,
    })),
  };
}
export async function fetchRun(id: string) {
  const run = mapRun(await api<Run>(`/runs/${enc(id)}`));
  if (run.contextRunId) run.metricLabels = await metricLabelsFor(run.dataset);
  return run;
}
export async function fetchSessionDetail(id: string): Promise<SessionDetail> {
  const s = await api<BackendSession>(`/sessions/${enc(id)}`);
  const raw = await Promise.all(
    s.runs.map((r) => api<Run>(`/runs/${enc(r.id)}`)),
  );
  const labels = new Map<string, Record<string, string>>();
  for (const row of raw.filter((r) => r.context_run_id)) {
    const dataset = row.dataset || 'v1';
    if (!labels.has(dataset)) labels.set(dataset, await metricLabelsFor(dataset));
  }
  return {
    id: s.id,
    title: s.title,
    runs: raw.map((r) => ({
      ...mapRun(r),
      ...(r.context_run_id ? {metricLabels: labels.get(r.dataset || "v1")} : {}),
      selectedClarification:
        raw.find((c) => c.parent_run_id === r.id)?.clarification_answer ||
        undefined,
    })),
  };
}
export const submitRun = (body: Start) => api<Job>("/runs", body);
export const submitClarification = (id: string, answer: string) =>
  api<Job>(`/runs/${enc(id)}/clarify`, { answer });
export async function fetchRunResultPreview(
  id: string,
  ref: string,
): Promise<ResultTablePreview> {
  const p = await api<Preview>(`/runs/${enc(id)}/results/${enc(ref)}`);
  return {
    ref,
    columns: p.columns,
    rows: p.rows.map((r) => p.columns.map((c) => r[c])),
    loaded: true,
  };
}
export const getRunChartUrl = (id: string, file: string) =>
  `/api/runs/${enc(id)}/charts/${enc(file)}`;
export function subscribeRunEvents(
  id: string,
  h: {
    onStep: (s: RunStepEvent[]) => void;
    onStatus?: (s: RunStatus) => void;
    onComplete: (r: RunRecord) => void;
    onStreamError: () => void;
  },
) {
  let closed = false,
    polling = false,
    failures = 0,
    timer: ReturnType<typeof setTimeout> | undefined;
  const source = new EventSource(`/api/runs/${enc(id)}/events`);
  const steps = new Map<string, RunStepEvent>();
  const stop = () => {
    closed = true;
    source.close();
    clearTimeout(timer);
  };
  const poll = async () => {
    if (closed || polling) return;
    polling = true;
    try {
      const r = await fetchRun(id);
      failures = 0;
      if (closed) return;
      if (r.status !== "queued" && r.status !== "running") {
        stop();
        h.onComplete(r);
        return;
      }
      h.onStep(r.steps);
    } catch {
      failures++;
      h.onStreamError();
    } finally {
      polling = false;
      if (!closed)
        timer = setTimeout(
          () => void poll(),
          Math.min(1000 * 2 ** failures, 15000),
        );
    }
  };
  source.addEventListener("status", (event) => {
    if (closed) return;
    const e = JSON.parse((event as MessageEvent).data);
    if (e.status === "queued" || e.status === "running") h.onStatus?.(e.status);
  });
  source.addEventListener("tool_call", (event) => {
    if (closed) return;
    const e = JSON.parse((event as MessageEvent).data);
    const key = String(e.seq);
    steps.set(key, {
      id: key,
      label: `${e.tool}${e.ok ? "" : " · 失败"}`,
      status: e.ok ? "done" : "error",
      timestamp: Date.parse(e.ts),
    });
    h.onStep([...steps.values()]);
  });
  source.addEventListener("warning", (event) => {
    if (closed) return;
    const e = JSON.parse((event as MessageEvent).data);
    steps.set(String(e.seq), {
      id: String(e.seq),
      label: e.message,
      status: "error",
      timestamp: 0,
    });
    h.onStep([...steps.values()]);
  });
  source.addEventListener("done", () => {
    source.close();
    void poll();
  });
  source.onerror = () => {
    source.close();
    h.onStreamError();
    void poll();
  };
  return stop;
}
export async function fetchMetrics(dataset?: string): Promise<MetricsCatalog> {
  const c = await api<{
    tables?: Record<string, unknown>[];
    relationships?: Record<string, unknown>[];
    time_fields?: Record<string, unknown>[];
    metrics: MetricItem[];
    dimensions: (DimensionItem & { column?: string })[];
  }>("/metrics" + (dataset ? `?dataset=${enc(dataset)}` : ""));
  return {
    metrics: c.metrics.map((m) => ({
      ...m,
      description: Array.isArray(m.notes) ? m.notes.join("；") : m.notes,
    })),
    dimensions: c.dimensions,
    ...(c.tables ? {tables: c.tables, relationships: c.relationships, time_fields: c.time_fields} : {}),
  };
}
export async function fetchWeeklyVolume(dataset?: string) {
  const rows = await api<{ week: string; count: number }[]>("/data/weekly" + (dataset ? `?dataset=${enc(dataset)}` : ""));
  return { points: rows.map((r) => ({ week: r.week, volume: r.count })) };
}
export async function fetchDimensionValues(name: string, dataset?: string) {
  return {
    ...(await api<{ values: DimensionValueItem[] }>(
      `/data/dimensions/${enc(name)}` + (dataset ? `?dataset=${enc(dataset)}` : ""),
    )),
  };
}
// A selector represents exactly one archive/model/config; never pool ablations.
const selection = (key: string) => {
  const [name, model, config] = JSON.parse(key) as string[];
  return { name, model, config };
};
export async function fetchEvalRuns() {
  const archives = await api<Archive[]>("/eval/runs");
  return {
    runs: archives.flatMap((a) =>
      a.models.flatMap((model) =>
        a.configs.map((config) => ({
          name: JSON.stringify([a.name, model, config]),
          label: `${a.name} · ${model} · ${config}`,
        })),
      ),
    ),
  };
}
async function selectedRecords(key: string) {
  const s = selection(key);
  return (await allRecords(s.name)).filter(
    (r) => r.model === s.model && r.config_name === s.config,
  );
}
function tally(rows: Scored[]) {
  const groups = new Map<string, Scored[]>();
  for (const r of rows) {
    if (r.correct === null) continue;
    groups.set(r.task_id, [...(groups.get(r.task_id) || []), r]);
  }
  const total = groups.size,
    passed = [...groups.values()].filter(
      (rs) => rs.filter((r) => r.correct).length > rs.length / 2,
    ).length;
  return { total, passed, accuracy: total ? passed / total : undefined };
}
export async function fetchEvalSummary(key: string): Promise<EvalSummary> {
  const s = selection(key);
  const [summary, rows] = await Promise.all([
    api<Summary>(`/eval/${enc(s.name)}/summary`),
    selectedRecords(key),
  ]);
  const group = summary.groups.find(
    (g) => g.model === s.model && g.config === s.config,
  );
  return {
    name: s.name,
    ...tally(rows),
    categories: summary.main_table
      .filter(
        (c) =>
          c.model === s.model && c.config === s.config && c.majority !== null,
      )
      .map((c) => ({ category: c.category, accuracy: c.majority! })),
    extraMetrics: [
      { label: "判定口径", value: "按题多数；未判分记录不计入分母" },
      { label: "重复运行记录", value: rows.length },
      { label: "L3", value: "仅供参考；按当前归档 Judge 口径" },
      {
        label: "未判分记录",
        value: rows.filter((r) => r.correct === null).length,
      },
      ...(group?.mean_latency_s != null
        ? [{ label: "平均耗时（秒）", value: group.mean_latency_s.toFixed(1) }]
        : []),
    ],
  };
}
export async function fetchEvalRecords(key: string): Promise<EvalRecordItem[]> {
  return (await selectedRecords(key)).map((r) => ({
    id: r.run_id,
    question: `${r.task_id} · 第 ${r.repeat} 次`,
    category: r.category,
    passed: r.correct ?? undefined,
    statusLabel: r.judge_failed ? "Judge 失败（未判分）" : r.status,
    durationSeconds: r.latency_s,
    raw: { ...r },
  }));
}
export async function fetchEvalRecordDetail(
  key: string,
  rec: EvalRecordItem,
): Promise<EvalRecordItem> {
  const { name } = selection(key);
  const d = await api<Detail>(`/eval/${enc(name)}/records/${enc(rec.id)}`);
  return {
    ...rec,
    question: d.task?.question || rec.question,
    expected: d.task?.gold ? JSON.stringify(d.task.gold, null, 2) : undefined,
    actual: d.record.final
      ? JSON.stringify(d.record.final, null, 2)
      : undefined,
    reason: JSON.stringify(d.record.scores, null, 2),
    sql: d.tool_calls
      .filter((c) => c.tool === "run_sql")
      .map((c) => (c.args as { sql?: string })?.sql)
      .filter(Boolean)
      .join("\n\n"),
  };
}

async function metricLabelsFor(dataset = 'v1'): Promise<Record<string, string>> {
  const catalog = await fetchMetrics(dataset);
  return Object.fromEntries(catalog.metrics.map((metric) => [metric.name, metric.label]));
}
