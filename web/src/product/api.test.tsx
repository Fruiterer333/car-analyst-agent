import { afterEach, describe, it, expect, vi } from "vitest";
import {
  fetchMeta,
  fetchSessionDetail,
  fetchRunResultPreview,
  fetchMetrics,
  submitClarification,
  fetchEvalSummary,
  mapRun,
  subscribeRunEvents,
} from "./api";
import type { Run } from "../api";
afterEach(() => vi.unstubAllGlobals());
function mock(routes: Record<string, unknown>) {
  const f = vi.fn(async (url: string) => ({
    ok: true,
    json: async () => routes[url],
  }));
  vi.stubGlobal("fetch", f);
  return f;
}
const raw = {
  id: "r1",
  question: "问题",
  status: "answered",
  session_id: "s1",
  result: {
    state: {
      answer: {
        conclusion: "结论",
        key_numbers: [{ name: "数量", value: 42, sample_size: null }],
      },
      steps: [
        {
          index: 1,
          tool: "run_sql",
          ok: true,
          args: { sql: "SELECT 42" },
          result_ref: "ref1",
          summary: "{}",
        },
        {
          index: 2,
          tool: "make_chart",
          ok: true,
          args: { chart_spec: { title: "真实图" } },
          summary: JSON.stringify({
            chart_path: "/runs/a/" + "a".repeat(32) + ".png",
          }),
        },
      ],
    },
  },
} as unknown as Run;
describe("真实后端映射", () => {
  it("读取键值模型，仅选已配置模型，不制造 default", async () => {
    mock({
      "/api/meta": {
        models: {
          demo: { configured: true },
          deepseek: { configured: true },
          "deepseek-v4-pro": { configured: true },
          off: { configured: false },
        },
        config: { max_seconds: 120 },
        sparse_periods: [],
        fake: true,
      },
    });
    expect((await fetchMeta()).models).toEqual([
      { id: "demo", label: "离线演示" },
    ]);
  });
  it("真实模式排除评分与旧对照模型，优先Flash且只显示有密钥的模型", async () => {
    const models = {
      qwen4: { configured: true },
      qwen: { configured: true },
      "deepseek-v4-pro": { configured: true },
      deepseek: { configured: true },
    };
    const meta = {
      models,
      config: { max_seconds: 120 },
      sparse_periods: [],
      fake: false,
    };
    mock({ "/api/meta": meta });
    expect((await fetchMeta()).models).toEqual([
      { id: "deepseek", label: "DeepSeek Flash" },
      { id: "deepseek-v4-pro", label: "DeepSeek V4 Pro" },
    ]);
    expect((await fetchMeta()).default_model).toBe("deepseek");
    models.deepseek.configured = false;
    expect((await fetchMeta()).models).toEqual([
      { id: "deepseek-v4-pro", label: "DeepSeek V4 Pro" },
    ]);
    models["deepseek-v4-pro"].configured = false;
    expect((await fetchMeta()).models).toEqual([]);
  });
  it("历史逐条取详情并恢复父运行的澄清选择", async () => {
    mock({
      "/api/sessions/s1": {
        id: "s1",
        title: "会话",
        runs: [{ id: "r1" }, { id: "r2" }],
      },
      "/api/runs/r1": raw,
      "/api/runs/r2": {
        ...raw,
        id: "r2",
        parent_run_id: "r1",
        clarification_answer: "90天",
      },
    });
    const s = await fetchSessionDetail("s1");
    expect(s.runs[0].answer?.conclusion).toBe("结论");
    expect(s.runs[0].selectedClarification).toBe("90天");
  });
  it("仅从成功工具读取真实图名、SQL和结果引用", () => {
    const r = mapRun(raw);
    expect(r.sqlQueries[0].sql).toBe("SELECT 42");
    expect(r.charts[0].file).toBe("a".repeat(32) + ".png");
    expect(r.resultRefs[0].ref).toBe("ref1");
  });
  it("按列顺序映射行对象；notes 是字符串", async () => {
    mock({
      "/api/runs/r/results/ref": {
        columns: ["b", "a"],
        rows: [{ a: 1, b: 2 }],
      },
      "/api/metrics": {
        metrics: [{ name: "x", notes: "真实口径" }],
        dimensions: [],
      },
    });
    expect((await fetchRunResultPreview("r", "ref")).rows).toEqual([[2, 1]]);
    expect((await fetchMetrics()).metrics[0].description).toBe("真实口径");
  });
  it("澄清只提交 answer", async () => {
    const f = mock({ "/api/runs/r/clarify": { run_id: "new" } });
    await submitClarification("r", "90天");
    expect(
      JSON.parse(
        (f.mock.calls[0] as unknown as [string, { body: string }])[1].body,
      ),
    ).toEqual({ answer: "90天" });
  });
  it("多数口径按题且分离配置，Judge 未判分不入分母", async () => {
    const rows = [true, true, false].map((correct, i) => ({
      task_id: "A",
      run_id: String(i),
      model: "m",
      config_name: "full",
      correct,
    }));
    mock({
      "/api/eval/a/summary": { groups: [], main_table: [] },
      "/api/eval/a/records?page=1&page_size=500": {
        total: 5,
        items: [
          ...rows,
          { task_id: "B", model: "m", config_name: "full", correct: null },
          {
            task_id: "C",
            model: "m",
            config_name: "no_clarify",
            correct: false,
          },
        ],
      },
    });
    const r = await fetchEvalSummary(JSON.stringify(["a", "m", "full"]));
    expect([r.total, r.passed, r.accuracy]).toEqual([1, 1, 1]);
  });
  it("命名 SSE 重放去重，done 后加载完整结果并关闭", async () => {
    const instances: EventSourceMock[] = [];
    class EventSourceMock {
      listeners: Record<string, (e: { data: string }) => void> = {};
      onerror: unknown;
      close = vi.fn();
      constructor() {
        instances.push(this);
      }
      addEventListener(k: string, f: (e: { data: string }) => void) {
        this.listeners[k] = f;
      }
    }
    vi.stubGlobal("EventSource", EventSourceMock);
    mock({ "/api/runs/r1": raw });
    const complete = vi.fn(),
      step = vi.fn();
    const stop = subscribeRunEvents("r1", {
      onStep: step,
      onComplete: complete,
      onStreamError: vi.fn(),
    });
    const e = { data: JSON.stringify({ seq: 1, tool: "run_sql", ok: true }) };
    instances[0].listeners.tool_call(e);
    instances[0].listeners.tool_call(e);
    expect(step.mock.lastCall?.[0]).toHaveLength(1);
    instances[0].listeners.done({ data: "{}" });
    await vi.waitFor(() => expect(complete).toHaveBeenCalled());
    expect(complete.mock.calls[0][0].answer.conclusion).toBe("结论");
    expect(instances[0].close).toHaveBeenCalled();
    stop();
  });
});
