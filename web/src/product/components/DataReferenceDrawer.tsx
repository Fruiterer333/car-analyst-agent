import { displayUnit } from "../display";
import React, { useEffect, useMemo, useState } from "react";
import {
  Button,
  Collapse,
  Drawer,
  Empty,
  Input,
  Spin,
  Tabs,
  Tag,
  Typography,
  message,
} from "antd";
import {
  CalendarOutlined,
  CodeOutlined,
  CopyOutlined,
  DatabaseOutlined,
  ReloadOutlined,
  SearchOutlined,
  WarningOutlined,
} from "@ant-design/icons";
import type { EChartsOption } from "echarts";
import {
  fetchDimensionValues,
  fetchMetrics,
  fetchWeeklyVolume,
  type DimensionValueItem,
  type MetaInfo,
  type MetricsCatalog,
  type WeeklyVolumePoint,
} from "../api";
import { EChartBox } from "./EChartBox";

function CatalogTable({
  title,
  rows,
  columns,
}: {
  title: string;
  rows?: Record<string, unknown>[];
  columns: Record<string, string>;
}) {
  if (!rows?.length) return null;
  return (
    <div className="catalog-table">
      <table>
        <caption>{title}</caption>
        <thead>
          <tr>
            {Object.entries(columns).map(([key, label]) => (
              <th key={key}>{label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={String(row.name)}>
              {Object.keys(columns).map((key) => (
                <td key={key}>
                  {Array.isArray(row[key])
                    ? row[key].join(", ")
                    : String(row[key] ?? "—")}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

interface DataReferenceDrawerProps {
  dataset?: "v1" | "v2";
  open: boolean;
  meta: MetaInfo;
  onClose: () => void;
}

export const DataReferenceDrawer: React.FC<DataReferenceDrawerProps> = ({
  dataset,
  open,
  meta,
  onClose,
}) => {
  const [loading, setLoading] = useState<boolean>(false);
  const [drawerVisible, setDrawerVisible] = useState(false);
  const [catalog, setCatalog] = useState<MetricsCatalog>({
    metrics: [],
    dimensions: [],
  });
  const [weeklyPoints, setWeeklyPoints] = useState<WeeklyVolumePoint[]>([]);
  const [keyword, setKeyword] = useState<string>("");

  const [selectedDim, setSelectedDim] = useState<string | null>(null);
  const [dimLoading, setDimLoading] = useState<boolean>(false);
  const [dimValues, setDimValues] = useState<
    Record<string, { values: DimensionValueItem[] }>
  >({});

  const loadReferenceData = async () => {
    setLoading(true);
    try {
      const [metricsRes, weeklyRes] = await Promise.all([
        fetchMetrics(dataset),
        fetchWeeklyVolume(dataset),
      ]);
      setCatalog(metricsRes);
      setWeeklyPoints(weeklyRes.points);
    } catch {
      message.error("加载数据与指标参考失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) {
      void loadReferenceData();
    }
  }, [open, dataset]);

  const handleInspectDimension = async (dimName: string) => {
    if (selectedDim === dimName) {
      setSelectedDim(null);
      return;
    }
    setSelectedDim(dimName);
    if (dimValues[dimName]) return;

    setDimLoading(true);
    try {
      const res = await fetchDimensionValues(dimName, dataset);
      setDimValues((prev) => ({ ...prev, [dimName]: res }));
    } catch {
      message.error("获取维度取值失败");
    } finally {
      setDimLoading(false);
    }
  };

  const weeklyChartOption = useMemo<EChartsOption>(() => {
    return {
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
      },
      grid: { containLabel: true, left: 12, right: 36, top: 20, bottom: 16 },
      xAxis: {
        type: "category",
        data: weeklyPoints.map((p) => p.week),
        axisLabel: {
          fontSize: 11,
          color: "#6b7280",
          rotate: weeklyPoints.length > 14 ? 30 : 0,
        },
        axisLine: { lineStyle: { color: "#e5e7eb" } },
      },
      yAxis: {
        type: "value",
        splitLine: { lineStyle: { color: "#f1f5f9" } },
        axisLabel: { fontSize: 11, color: "#6b7280" },
      },
      series: [
        {
          name: "成交笔数",
          type: "bar",
          barMaxWidth: 22,
          data: weeklyPoints.map((p) => ({
            value: p.volume,
            itemStyle: {
              color: p.is_sparse ? "#f59e0b" : "#2563eb",
              borderRadius: [4, 4, 0, 0],
            },
          })),
        },
      ],
    };
  }, [weeklyPoints]);

  const filteredDimensions = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    if (!kw) return catalog.dimensions;
    return catalog.dimensions.filter(
      (d) =>
        d.label.toLowerCase().includes(kw) ||
        d.name.toLowerCase().includes(kw) ||
        (d.description && d.description.toLowerCase().includes(kw)),
    );
  }, [catalog.dimensions, keyword]);

  const filteredMetrics = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    if (!kw) return catalog.metrics;
    return catalog.metrics.filter(
      (m) =>
        m.label.toLowerCase().includes(kw) ||
        m.name.toLowerCase().includes(kw) ||
        (m.description && m.description.toLowerCase().includes(kw)),
    );
  }, [catalog.metrics, keyword]);

  const copySql = async (sql: string) => {
    try {
      await navigator.clipboard.writeText(sql);
      message.success("已复制指标计算 SQL");
    } catch {
      message.warning("复制失败，请手动复制");
    }
  };

  return (
    <Drawer
      title={
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <DatabaseOutlined style={{ color: "#2563eb" }} />
          <span>数据与指标参考</span>
        </div>
      }
      extra={
        <Button
          size="small"
          icon={<ReloadOutlined />}
          onClick={() => void loadReferenceData()}
        >
          刷新
        </Button>
      }
      width="min(680px, 92vw)"
      open={open}
      afterOpenChange={setDrawerVisible}
      onClose={onClose}
    >
      <Spin spinning={loading}>
        <Tabs
          defaultActiveKey="overview"
          items={[
            {
              key: "overview",
              label: "数据范围与时间分布",
              children: (
                <div
                  style={{ display: "flex", flexDirection: "column", gap: 18 }}
                >
                  {catalog.tables && (
                    <section className="catalog" aria-label="多表字典">
                      <CatalogTable
                        title="表与粒度"
                        rows={catalog.tables}
                        columns={{
                          name: "表名",
                          grain: "粒度",
                          primary_key: "主键",
                        }}
                      />
                      <CatalogTable
                        title="声明关联"
                        rows={catalog.relationships}
                        columns={{
                          left: "左表字段",
                          right: "右表字段",
                          cardinality: "关联类型",
                        }}
                      />
                      <CatalogTable
                        title="时间字段"
                        rows={catalog.time_fields}
                        columns={{ label: "名称", column: "字段" }}
                      />
                    </section>
                  )}
                  {/* 覆盖区间卡片 */}
                  <div
                    style={{
                      background: "#f8fafc",
                      border: "1px solid #e5e7eb",
                      borderRadius: 12,
                      padding: "15px 18px",
                    }}
                  >
                    <div
                      style={{
                        fontSize: 12.5,
                        fontWeight: 600,
                        color: "#4b5563",
                        marginBottom: 8,
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                      }}
                    >
                      <CalendarOutlined />
                      <span>数据集覆盖情况</span>
                    </div>
                    <div
                      style={{
                        fontSize: 15,
                        fontWeight: 600,
                        color: "#111827",
                        lineHeight: 1.6,
                      }}
                    >
                      {meta.coverage.summary ||
                        (meta.coverage.start && meta.coverage.end
                          ? `时间范围：${meta.coverage.start} 至 ${meta.coverage.end}`
                          : "美国二手车拍卖成交数据集")}
                    </div>
                    {typeof meta.coverage.total_records === "number" && (
                      <div
                        className="tabular-nums"
                        style={{ fontSize: 13, color: "#4b5563", marginTop: 4 }}
                      >
                        总记录数：
                        {meta.coverage.total_records.toLocaleString("en-US")} 笔
                      </div>
                    )}
                  </div>

                  {/* 稀疏时段提示 */}
                  {meta.sparse_periods.length > 0 && (
                    <div className="caveats-box">
                      <div className="caveats-title">
                        <WarningOutlined />
                        <span>数据采集稀疏时段说明</span>
                      </div>
                      <ul className="caveats-list">
                        {meta.sparse_periods.map((sp, i) => (
                          <li key={i}>
                            <strong>{sp.label}</strong>
                            {sp.note ? `：${sp.note}` : ""}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {/* 按周成交量分布图 */}
                  <div
                    style={{
                      border: "1px solid #e5e7eb",
                      borderRadius: 12,
                      padding: "16px 18px",
                      background: "#ffffff",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        marginBottom: 10,
                      }}
                    >
                      <span style={{ fontSize: 13.5, fontWeight: 600 }}>
                        按周拍卖成交量分布
                      </span>
                      {weeklyPoints.some((p) => p.is_sparse) && (
                        <span style={{ fontSize: 12, color: "#92400e" }}>
                          橙色柱表示采集稀疏周
                        </span>
                      )}
                    </div>

                    {weeklyPoints.length > 0 ? (
                      <EChartBox
                        option={weeklyChartOption}
                        visible={drawerVisible}
                      />
                    ) : (
                      <Empty
                        image={Empty.PRESENTED_IMAGE_SIMPLE}
                        description={
                          <span style={{ fontSize: 13, color: "#6b7280" }}>
                            暂无按周成交量数据
                          </span>
                        }
                      />
                    )}
                  </div>
                </div>
              ),
            },
            {
              key: "fields",
              label: `包含字段与维度（${catalog.dimensions.length}）`,
              children: (
                <div
                  style={{ display: "flex", flexDirection: "column", gap: 14 }}
                >
                  <Input
                    allowClear
                    prefix={<SearchOutlined style={{ color: "#9ca3af" }} />}
                    placeholder="搜索字段名称或含义…"
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                  />

                  {filteredDimensions.length === 0 ? (
                    <Empty
                      image={Empty.PRESENTED_IMAGE_SIMPLE}
                      description="没有匹配的字段"
                    />
                  ) : (
                    <div
                      style={{
                        display: "grid",
                        gridTemplateColumns: "repeat(2, minmax(0, 1fr))",
                        gap: 10,
                      }}
                    >
                      {filteredDimensions.map((dim) => {
                        const isExpanded = selectedDim === dim.name;
                        const loadedVal = dimValues[dim.name];
                        return (
                          <div
                            key={dim.name}
                            style={{
                              gridColumn: isExpanded ? "1 / -1" : undefined,
                              border: `1px solid ${isExpanded ? "#93c5fd" : "#e5e7eb"}`,
                              borderRadius: 10,
                              padding: "11px 14px",
                              background: isExpanded ? "#f8fbff" : "#ffffff",
                            }}
                          >
                            <div
                              style={{
                                display: "flex",
                                alignItems: "center",
                                justifyContent: "space-between",
                                gap: 8,
                              }}
                            >
                              <div>
                                <span
                                  style={{
                                    fontSize: 14,
                                    fontWeight: 600,
                                    color: "#111827",
                                  }}
                                >
                                  {dim.label}
                                </span>
                                <Typography.Text
                                  code
                                  style={{ marginLeft: 6, fontSize: 11.5 }}
                                >
                                  {dim.name}
                                </Typography.Text>
                                {dim.data_type && (
                                  <Tag
                                    bordered={false}
                                    style={{ marginLeft: 6, fontSize: 11 }}
                                  >
                                    {dim.data_type}
                                  </Tag>
                                )}
                              </div>

                              <Button
                                type="link"
                                size="small"
                                style={{ padding: 0, fontSize: 12 }}
                                onClick={() =>
                                  void handleInspectDimension(dim.name)
                                }
                              >
                                {isExpanded ? "收起取值" : "查看取值"}
                              </Button>
                            </div>

                            {dim.description && (
                              <div
                                style={{
                                  fontSize: 12.5,
                                  color: "#4b5563",
                                  marginTop: 5,
                                }}
                              >
                                {dim.description}
                              </div>
                            )}

                            {isExpanded && (
                              <div
                                style={{
                                  marginTop: 10,
                                  paddingTop: 10,
                                  borderTop: "1px dashed #dbeafe",
                                }}
                              >
                                {dimLoading && !loadedVal ? (
                                  <Spin size="small" />
                                ) : loadedVal && loadedVal.values.length > 0 ? (
                                  <div
                                    style={{
                                      display: "flex",
                                      flexWrap: "wrap",
                                      gap: 6,
                                    }}
                                  >
                                    {loadedVal.values.slice(0, 50).map((v) => (
                                      <Tag
                                        key={v.value}
                                        style={{ margin: 0, fontSize: 12 }}
                                      >
                                        {v.value}
                                        {typeof v.count === "number"
                                          ? ` (${v.count.toLocaleString("en-US")})`
                                          : ""}
                                      </Tag>
                                    ))}
                                  </div>
                                ) : dim.sample_values &&
                                  dim.sample_values.length > 0 ? (
                                  <div
                                    style={{
                                      display: "flex",
                                      flexWrap: "wrap",
                                      gap: 6,
                                    }}
                                  >
                                    {dim.sample_values.map((sv) => (
                                      <Tag key={sv} style={{ margin: 0 }}>
                                        {sv}
                                      </Tag>
                                    ))}
                                  </div>
                                ) : (
                                  <span
                                    style={{ fontSize: 12.5, color: "#6b7280" }}
                                  >
                                    该字段为连续数值或暂无枚举取值预览。
                                  </span>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              ),
            },
            {
              key: "metrics",
              label: `标准指标口径（${catalog.metrics.length}）`,
              children: (
                <div
                  style={{ display: "flex", flexDirection: "column", gap: 14 }}
                >
                  <Input
                    allowClear
                    prefix={<SearchOutlined style={{ color: "#9ca3af" }} />}
                    placeholder="搜索标准指标名称或口径说明…"
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                  />

                  {filteredMetrics.length === 0 ? (
                    <Empty
                      image={Empty.PRESENTED_IMAGE_SIMPLE}
                      description={
                        <span style={{ fontSize: 13, color: "#6b7280" }}>
                          未找到匹配的标准指标
                        </span>
                      }
                    />
                  ) : (
                    <div
                      style={{
                        display: "flex",
                        flexDirection: "column",
                        gap: 12,
                      }}
                    >
                      {filteredMetrics.map((m) => (
                        <div
                          key={m.name}
                          style={{
                            border: "1px solid #e5e7eb",
                            borderRadius: 11,
                            padding: "13px 16px",
                            background: "#ffffff",
                          }}
                        >
                          <div
                            style={{
                              display: "flex",
                              alignItems: "center",
                              justifyContent: "space-between",
                              gap: 8,
                            }}
                          >
                            <div>
                              <span
                                style={{
                                  fontSize: 14.5,
                                  fontWeight: 600,
                                  color: "#111827",
                                }}
                              >
                                {m.label}
                              </span>
                              <Typography.Text
                                code
                                style={{ marginLeft: 8, fontSize: 11.5 }}
                              >
                                {m.name}
                              </Typography.Text>
                            </div>
                            {displayUnit(m.unit) && (
                              <Tag
                                color="blue"
                                bordered={false}
                                style={{ margin: 0 }}
                              >
                                单位：{displayUnit(m.unit)}
                              </Tag>
                            )}
                          </div>

                          {m.description && (
                            <div
                              style={{
                                fontSize: 13.5,
                                color: "#374151",
                                marginTop: 6,
                                lineHeight: 1.6,
                              }}
                            >
                              {m.description}
                            </div>
                          )}

                          {m.sql && (
                            <Collapse
                              size="small"
                              ghost
                              style={{ marginTop: 6 }}
                              items={[
                                {
                                  key: "sql",
                                  label: (
                                    <span
                                      style={{ fontSize: 12, color: "#6b7280" }}
                                    >
                                      <CodeOutlined
                                        style={{ marginRight: 5 }}
                                      />
                                      查看指标计算 SQL
                                    </span>
                                  ),
                                  children: (
                                    <div>
                                      <div
                                        style={{
                                          display: "flex",
                                          justifyContent: "flex-end",
                                          marginBottom: 4,
                                        }}
                                      >
                                        <Button
                                          size="small"
                                          type="text"
                                          icon={<CopyOutlined />}
                                          onClick={() => void copySql(m.sql!)}
                                        >
                                          复制
                                        </Button>
                                      </div>
                                      <pre className="sql-code-block">
                                        {m.sql}
                                      </pre>
                                    </div>
                                  ),
                                },
                              ]}
                            />
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ),
            },
          ]}
        />
      </Spin>
    </Drawer>
  );
};
