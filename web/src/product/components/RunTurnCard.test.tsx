import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { RunTurnCard } from "./RunTurnCard";
import type { KeyNumber, RunRecord } from "../api";
afterEach(cleanup);
it("中文单位、百分比和样本去重仅影响显示，其他单位样本保留", () => {
  const numbers: KeyNumber[] = [
    { name: "成交量", value: 1200, unit: "count", sample_size: 1200 },
    { name: "子集", value: 5, unit: "count", sample_size: 10 },
    { name: "价格", value: 12.5, unit: "USD", sample_size: 12.5 },
    { name: "里程", value: 100, unit: "miles" },
    { name: "车龄", value: 3, unit: "years" },
    { name: "评分", value: 4, unit: "score" },
    { name: "占比", value: 0.2599, unit: "ratio" },
    { name: "负比率", value: -0.02, unit: "ratio" },
    { name: "其他", value: 9, unit: "other" },
  ];
  const before = JSON.stringify(numbers);
  const run: RunRecord = {
    id: "display",
    question: "问题",
    status: "answered",
    answer: { conclusion: "结论", key_numbers: numbers },
    steps: [],
    charts: [],
    resultRefs: [],
    sqlQueries: [],
  };
  const { container } = render(
    <RunTurnCard
      run={run}
      onSelectClarification={() => {}}
      onRetryQuestion={() => {}}
      onEditQuestion={() => {}}
    />,
  );
  const rows = Array.from(
    container.querySelectorAll(".analyst-ledger tr"),
    (r) => r.textContent,
  );
  expect(rows).toEqual([
    "成交量1,200笔",
    "子集5笔样本 10 条",
    "价格12.5美元样本 12.5 条",
    "里程100英里",
    "车龄3年",
    "评分4分",
    "占比25.99%",
    "负比率-2%",
    "其他9",
  ]);
  expect(JSON.stringify(numbers)).toBe(before);
});
