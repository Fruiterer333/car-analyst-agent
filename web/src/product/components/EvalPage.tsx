import React, { useEffect, useMemo, useState } from "react";
import {
  Button,
  Drawer,
  Empty,
  Input,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
  message,
} from "antd";
import {
  ArrowLeftOutlined,
  CheckCircleFilled,
  CloseCircleFilled,
  ReloadOutlined,
  SearchOutlined,
} from "@ant-design/icons";
import type { EChartsOption } from "echarts";
import {
  fetchEvalRecords,
  fetchEvalRecordDetail,
  fetchEvalRuns,
  fetchEvalSummary,
  type EvalRecordItem,
  type EvalRunItem,
  type EvalSummary,
} from "../api";
import { EChartBox } from "./EChartBox";

interface EvalPageProps {
  onBackToChat: () => void;
}

function toPercentText(val?: number): string {
  if (typeof val !== "number" || !Number.isFinite(val)) return "—";
  const pct = val <= 1 ? val * 100 : val;
  return `${pct.toFixed(1)}%`;
}

function toPercentNumber(val: number): number {
  if (!Number.isFinite(val)) return 0;
  return Number((val <= 1 ? val * 100 : val).toFixed(1));
}

export const EvalPage: React.FC<EvalPageProps> = ({ onBackToChat }) => {
  const [runsLoading, setRunsLoading] = useState<boolean>(false);
  const [detailLoading, setDetailLoading] = useState<boolean>(false);
  const [evalRuns, setEvalRuns] = useState<EvalRunItem[]>([]);
  const [loadError, setLoadError] = useState(false);
  const [selectedRunName, setSelectedRunName] = useState<string>("");

  const [summary, setSummary] = useState<EvalSummary | null>(null);
  const [records, setRecords] = useState<EvalRecordItem[]>([]);

  // 逐题筛选状态
  const [categoryFilter, setCategoryFilter] = useState<string>("ALL");
  const [resultFilter, setResultFilter] = useState<"ALL" | "PASS" | "FAIL">(
    "ALL",
  );
  const [searchText, setSearchText] = useState<string>("");
  const [activeRecord, setActiveRecord] = useState<EvalRecordItem | null>(null);

  const loadRuns = async () => {
    setRunsLoading(true);
    try {
      const res = await fetchEvalRuns();
      setEvalRuns(res.runs);
      setLoadError(false);
      if (res.runs.length > 0 && !selectedRunName) {
        setSelectedRunName(res.runs[0].name);
      }
    } catch {
      setLoadError(true);
      message.error("加载评测运行列表失败");
    } finally {
      setRunsLoading(false);
    }
  };

  useEffect(() => {
    void loadRuns();
  }, []);

  useEffect(() => {
    if (!selectedRunName) return;
    let cancelled = false;
    setSummary(null);
    setRecords([]);
    setActiveRecord(null);
    setDetailLoading(true);
    Promise.all([
      fetchEvalSummary(selectedRunName),
      fetchEvalRecords(selectedRunName),
    ])
      .then(([sum, recs]) => {
        if (cancelled) return;
        setSummary(sum);
        setRecords(recs);
        setCategoryFilter("ALL");
        setResultFilter("ALL");
      })
      .catch(() => {
        message.error("加载评测汇总或逐题记录失败");
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedRunName]);

  const categoryOptions = useMemo(() => {
    const set = new Set<string>();
    summary?.categories.forEach((c) => set.add(c.category));
    records.forEach((r) => {
      if (r.category) set.add(r.category);
    });
    return Array.from(set);
  }, [summary, records]);

  const filteredRecords = useMemo(() => {
    const kw = searchText.trim().toLowerCase();
    return records.filter((rec) => {
      if (categoryFilter !== "ALL" && rec.category !== categoryFilter) {
        return false;
      }
      if (resultFilter === "PASS" && rec.passed !== true) return false;
      if (resultFilter === "FAIL" && rec.passed !== false) return false;
      if (kw && !rec.question.toLowerCase().includes(kw)) return false;
      return true;
    });
  }, [records, categoryFilter, resultFilter, searchText]);

  const categoryChartOption = useMemo<EChartsOption>(() => {
    const cats = summary?.categories || [];
    return {
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const first = arr[0] as { dataIndex?: number } | undefined;
          const idx = first?.dataIndex ?? 0;
          const item = cats[idx];
          if (!item) return "";
          const countPart =
            typeof item.passed === "number" && typeof item.total === "number"
              ? `（${item.passed}/${item.total}）`
              : "";
          return `${item.category}：${toPercentText(item.accuracy)}${countPart}`;
        },
      },
      grid: { left: 120, right: 48, top: 12, bottom: 24 },
      xAxis: {
        type: "value",
        max: 100,
        axisLabel: { formatter: "{value}%", color: "#6b7280", fontSize: 11 },
        splitLine: { lineStyle: { color: "#f1f5f9" } },
      },
      yAxis: {
        type: "category",
        data: cats.map((c) => c.category),
        axisLabel: { color: "#374151", fontSize: 12 },
        axisLine: { lineStyle: { color: "#e5e7eb" } },
      },
      series: [
        {
          type: "bar",
          barMaxWidth: 20,
          data: cats.map((c) => toPercentNumber(c.accuracy)),
          itemStyle: {
            color: "#2563eb",
            borderRadius: [0, 4, 4, 0],
          },
          label: {
            show: true,
            position: "right",
            formatter: "{c}%",
            fontSize: 11.5,
            color: "#374151",
          },
        },
      ],
    };
  }, [summary]);

  return (
    <main className="workspace-main">
      <header className="workspace-header">
        <div className="workspace-header-left">
          <Button
            size="small"
            type="text"
            icon={<ArrowLeftOutlined />}
            onClick={onBackToChat}
          >
            返回对话
          </Button>
          <span style={{ color: "#d1d5db" }}>|</span>
          <div className="workspace-title">评测记录</div>
        </div>

        <div className="workspace-header-right">
          {evalRuns.length > 0 && (
            <Select
              size="small"
              aria-label="评测运行"
              value={selectedRunName}
              onChange={setSelectedRunName}
              options={evalRuns.map((r) => ({
                value: r.name,
                label:
                  typeof r.accuracy === "number"
                    ? `${r.name}（${toPercentText(r.accuracy)}）`
                    : r.label || r.name,
              }))}
              style={{ minWidth: 220 }}
            />
          )}
          <Button
            size="small"
            icon={<ReloadOutlined />}
            onClick={() => void loadRuns()}
          >
            刷新
          </Button>
        </div>
      </header>

      <div className="eval-scroll-area">
        <Spin spinning={runsLoading || detailLoading}>
          <div className="eval-container">
            {evalRuns.length === 0 ? (
              <div
                style={{
                  background: "#ffffff",
                  border: "1px solid #e5e7eb",
                  borderRadius: 14,
                  padding: "56px 24px",
                }}
              >
                <Empty
                  description={
                    <div
                      style={{
                        maxWidth: 460,
                        margin: "8px auto 0",
                        color: "#4b5563",
                      }}
                    >
                      <div
                        style={{
                          fontWeight: 600,
                          fontSize: 14.5,
                          marginBottom: 4,
                        }}
                      >
                        暂无可展示的评测记录
                      </div>
                      <div
                        style={{
                          fontSize: 13,
                          color: "#6b7280",
                          lineHeight: 1.6,
                        }}
                      >
                        {loadError
                          ? "加载评测运行列表失败，请检查后端后重试。"
                          : "后端尚未产生历史评测运行记录。"}
                      </div>
                    </div>
                  }
                >
                  <Space>
                    <Button type="primary" onClick={() => void loadRuns()}>
                      重新检测接口
                    </Button>
                    <Button onClick={onBackToChat}>返回分析对话</Button>
                  </Space>
                </Empty>
              </div>
            ) : (
              <>
                {/* 1. 总体准确率（按题多数）与分题型准确率汇总 */}
                {summary && (
                  <div
                    style={{
                      display: "grid",
                      gridTemplateColumns:
                        summary.categories.length > 0 ? "300px 1fr" : "1fr",
                      gap: 16,
                    }}
                  >
                    <div
                      style={{
                        background: "#ffffff",
                        border: "1px solid #e5e7eb",
                        borderRadius: 14,
                        padding: "20px 22px",
                        display: "flex",
                        flexDirection: "column",
                        justifyContent: "space-between",
                        gap: 14,
                      }}
                    >
                      <div>
                        <div
                          style={{
                            fontSize: 12.5,
                            color: "#6b7280",
                            fontWeight: 600,
                          }}
                        >
                          总体准确率（按题多数）
                        </div>
                        <div
                          className="tabular-nums"
                          style={{
                            fontSize: 36,
                            fontWeight: 700,
                            color: "#1d4ed8",
                            marginTop: 6,
                            letterSpacing: "-0.02em",
                          }}
                        >
                          {toPercentText(summary.accuracy)}
                        </div>
                      </div>

                      <div
                        style={{
                          display: "flex",
                          flexDirection: "column",
                          gap: 6,
                          fontSize: 13,
                          color: "#4b5563",
                          borderTop: "1px solid #f1f5f9",
                          paddingTop: 12,
                        }}
                      >
                        {typeof summary.total === "number" && (
                          <div className="tabular-nums">
                            评测总题数：<strong>{summary.total}</strong> 题
                          </div>
                        )}
                        {typeof summary.passed === "number" && (
                          <div className="tabular-nums">
                            通过题数：<strong>{summary.passed}</strong> 题
                          </div>
                        )}
                        {summary.extraMetrics.map((em) => (
                          <div key={em.label} className="tabular-nums">
                            {em.label}：<strong>{em.value}</strong>
                          </div>
                        ))}
                      </div>
                    </div>

                    {summary.categories.length > 0 && (
                      <div
                        style={{
                          background: "#ffffff",
                          border: "1px solid #e5e7eb",
                          borderRadius: 14,
                          padding: "18px 22px",
                        }}
                      >
                        <div
                          style={{
                            fontSize: 13.5,
                            fontWeight: 600,
                            color: "#111827",
                            marginBottom: 8,
                          }}
                        >
                          各类题目准确率
                        </div>
                        <EChartBox
                          option={categoryChartOption}
                          height={Math.max(
                            180,
                            summary.categories.length * 38 + 40,
                          )}
                        />
                      </div>
                    )}
                  </div>
                )}

                {/* 2. 逐题筛选与列表 */}
                <div
                  style={{
                    background: "#ffffff",
                    border: "1px solid #e5e7eb",
                    borderRadius: 14,
                    padding: "18px 20px",
                  }}
                >
                  <div
                    style={{
                      display: "flex",
                      flexWrap: "wrap",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 12,
                      marginBottom: 14,
                    }}
                  >
                    <span style={{ fontSize: 14, fontWeight: 600 }}>
                      逐次评测记录（{filteredRecords.length} / {records.length}
                      ）
                    </span>

                    <Space wrap>
                      <Select
                        size="small"
                        aria-label="题目类别"
                        value={categoryFilter}
                        onChange={setCategoryFilter}
                        style={{ minWidth: 140 }}
                        options={[
                          { value: "ALL", label: "全部题目类别" },
                          ...categoryOptions.map((c) => ({
                            value: c,
                            label: c,
                          })),
                        ]}
                      />
                      <Select
                        size="small"
                        aria-label="判定结果"
                        value={resultFilter}
                        onChange={setResultFilter}
                        style={{ width: 116 }}
                        options={[
                          { value: "ALL", label: "全部结果" },
                          { value: "PASS", label: "仅看通过" },
                          { value: "FAIL", label: "仅看未通过" },
                        ]}
                      />
                      <Input
                        size="small"
                        allowClear
                        prefix={<SearchOutlined style={{ color: "#9ca3af" }} />}
                        placeholder="搜索题号…"
                        value={searchText}
                        onChange={(e) => setSearchText(e.target.value)}
                        style={{ width: 220 }}
                      />
                    </Space>
                  </div>

                  <Table<EvalRecordItem>
                    rowKey="id"
                    size="small"
                    dataSource={filteredRecords}
                    pagination={{ pageSize: 12, showSizeChanger: false }}
                    columns={[
                      {
                        title: "编号",
                        dataIndex: ["raw", "task_id"],
                        width: 84,
                      },
                      {
                        title: "类别",
                        dataIndex: "category",
                        width: 130,
                        render: (cat?: string) =>
                          cat ? <Tag bordered={false}>{cat}</Tag> : "—",
                      },
                      {
                        title: "题号与轮次（详情查看问题）",
                        dataIndex: "question",
                        ellipsis: true,
                      },
                      {
                        title: "判定结果",
                        dataIndex: "passed",
                        width: 105,
                        render: (passed?: boolean, row?: EvalRecordItem) => {
                          if (passed === true) {
                            return (
                              <Tag color="success" bordered={false}>
                                <CheckCircleFilled style={{ marginRight: 4 }} />
                                通过
                              </Tag>
                            );
                          }
                          if (passed === false) {
                            return (
                              <Tag color="error" bordered={false}>
                                <CloseCircleFilled style={{ marginRight: 4 }} />
                                未通过
                              </Tag>
                            );
                          }
                          return row?.statusLabel || "—";
                        },
                      },
                      {
                        title: "耗时",
                        dataIndex: "durationSeconds",
                        width: 88,
                        render: (sec?: number) =>
                          typeof sec === "number" ? (
                            <span className="tabular-nums">
                              {sec.toFixed(1)}s
                            </span>
                          ) : (
                            "—"
                          ),
                      },
                      {
                        title: "操作",
                        key: "action",
                        width: 88,
                        render: (_, rec) => (
                          <Button
                            type="link"
                            size="small"
                            style={{ padding: 0 }}
                            onClick={() => {
                              setActiveRecord(rec);
                              void fetchEvalRecordDetail(selectedRunName, rec)
                                .then((d) =>
                                  setActiveRecord((current) =>
                                    current?.id === d.id ? d : current,
                                  ),
                                )
                                .catch(() => message.error("加载题目详情失败"));
                            }}
                          >
                            查看详情
                          </Button>
                        ),
                      },
                    ]}
                  />
                </div>
              </>
            )}
          </div>
        </Spin>
      </div>

      {/* 单题详情抽屉 */}
      <Drawer
        title={activeRecord ? `题目详情 #${activeRecord.id}` : "题目详情"}
        width="min(620px, 92vw)"
        open={Boolean(activeRecord)}
        onClose={() => setActiveRecord(null)}
      >
        {activeRecord && (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              {activeRecord.category && <Tag>{activeRecord.category}</Tag>}
              {activeRecord.passed === true && <Tag color="success">通过</Tag>}
              {activeRecord.passed === false && <Tag color="error">未通过</Tag>}
              {typeof activeRecord.score === "number" && (
                <Tag color="blue">得分：{activeRecord.score}</Tag>
              )}
            </div>

            <div>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                评测问题
              </Typography.Text>
              <div style={{ fontSize: 14.5, fontWeight: 600, marginTop: 4 }}>
                {activeRecord.question}
              </div>
            </div>

            {activeRecord.expected && (
              <div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  参考标准答案
                </Typography.Text>
                <div
                  style={{
                    marginTop: 4,
                    padding: "10px 12px",
                    background: "#f8fafc",
                    borderRadius: 8,
                    border: "1px solid #e5e7eb",
                    fontSize: 13.5,
                    whiteSpace: "pre-wrap",
                  }}
                >
                  {activeRecord.expected}
                </div>
              </div>
            )}

            {activeRecord.actual && (
              <div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  Agent 实际回答
                </Typography.Text>
                <div
                  style={{
                    marginTop: 4,
                    padding: "10px 12px",
                    background: "#ffffff",
                    borderRadius: 8,
                    border: "1px solid #e5e7eb",
                    fontSize: 13.5,
                    whiteSpace: "pre-wrap",
                  }}
                >
                  {activeRecord.actual}
                </div>
              </div>
            )}

            {activeRecord.reason && (
              <div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  判定说明
                </Typography.Text>
                <div
                  style={{
                    marginTop: 4,
                    padding: "10px 12px",
                    background: "#fffbeb",
                    borderRadius: 8,
                    border: "1px solid #fde68a",
                    fontSize: 13,
                    whiteSpace: "pre-wrap",
                  }}
                >
                  {activeRecord.reason}
                </div>
              </div>
            )}

            {activeRecord.sql && (
              <div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  执行的 SQL
                </Typography.Text>
                <pre className="sql-code-block" style={{ marginTop: 6 }}>
                  {activeRecord.sql}
                </pre>
              </div>
            )}
          </div>
        )}
      </Drawer>
    </main>
  );
};
