import React, { useEffect, useRef, useState } from "react";
import { Button, Image, Input, Space, Table, Typography, message } from "antd";
import { CopyOutlined } from "@ant-design/icons";
import {
  fetchRunResultPreview,
  getRunChartUrl,
  type ResultTablePreview,
  type RunRecord,
  type KeyNumber,
} from "../api";
import { displayUnit } from "../display";
import { followupLines } from "../followup";

interface RunTurnCardProps {
  run: RunRecord;
  onFollowup?: (run: RunRecord) => void;
  disabledActions?: boolean;
  onSelectClarification: (runId: string, answer: string) => void;
  onRetryQuestion: (question: string) => void;
  onEditQuestion: (question: string) => void;
}

/**
 * 格式化数值：添加千分位分隔符，严格保留接口返回的原始小数精度，不四舍五入或补零
 */
function formatExactNumber(val: number | string): string {
  if (typeof val === "string") return val;
  if (!Number.isFinite(val)) return String(val);
  const raw = String(val);
  if (raw.includes("e") || raw.includes("E")) {
    return val.toLocaleString("en-US");
  }
  const [intPart, decPart] = raw.split(".");
  const formattedInt = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return decPart !== undefined ? `${formattedInt}.${decPart}` : formattedInt;
}

function displayValue(number: KeyNumber): string {
  if (number.unit === "ratio") {
    const value = Number(number.value);
    if (Number.isFinite(value))
      return new Intl.NumberFormat("en-US", {
        style: "percent",
        maximumSignificantDigits: 15,
      }).format(value);
  }
  return formatExactNumber(number.value);
}
function showSample(number: KeyNumber): boolean {
  return (
    typeof number.sample_size === "number" &&
    !(number.unit === "count" && number.sample_size === Number(number.value))
  );
}

function formatConfidenceText(confidence?: string): string | null {
  if (!confidence) return null;
  const key = confidence.toLowerCase();
  if (key === "high") return "把握度：高";
  if (key === "medium") return "把握度：中等";
  if (key === "low") return "把握度：偏低";
  return `把握度：${confidence}`;
}

export const RunTurnCard: React.FC<RunTurnCardProps> = ({
  run,
  onFollowup,
  disabledActions = false,
  onSelectClarification,
  onRetryQuestion,
  onEditQuestion,
}) => {
  const isRunning = run.status === "queued" || run.status === "running";
  const [elapsed, setElapsed] = useState<number>(0);
  const [stepsExpanded, setStepsExpanded] = useState<boolean>(false);
  const [sqlExpanded, setSqlExpanded] = useState<boolean>(false);
  const [customClarifyOpen, setCustomClarifyOpen] = useState<boolean>(false);
  const [customClarifyText, setCustomClarifyText] = useState<string>("");
  const [loadedTables, setLoadedTables] = useState<
    Record<string, ResultTablePreview>
  >({});
  const attempted = useRef(new Set<string>());
  const [tableErrors, setTableErrors] = useState<Record<string, string>>({});
  const [loadingRefs, setLoadingRefs] = useState<Record<string, boolean>>({});

  useEffect(() => {
    if (!isRunning) return;
    setElapsed(0);
    const timer = window.setInterval(() => {
      setElapsed((prev) => prev + 1);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [isRunning, run.id]);

  // 自动拉取查询结果预览表（当接口返回了结果引用且尚未内联行数据时）
  useEffect(() => {
    run.resultRefs.forEach((item) => {
      if (
        item.loaded ||
        loadedTables[item.ref] ||
        attempted.current.has(item.ref)
      )
        return;
      attempted.current.add(item.ref);
      setLoadingRefs((prev) => ({ ...prev, [item.ref]: true }));
      fetchRunResultPreview(run.id, item.ref)
        .then((preview) => {
          setLoadedTables((prev) => ({ ...prev, [item.ref]: preview }));
        })
        .catch(() => {
          setTableErrors((prev) => ({
            ...prev,
            [item.ref]: "查询结果预览加载失败",
          }));
        })
        .finally(() => {
          setLoadingRefs((prev) => ({ ...prev, [item.ref]: false }));
        });
    });
  }, [run.id, run.resultRefs, loadedTables, loadingRefs]);

  const completedSteps = run.steps.filter((s) => s.status !== "running");
  const activeStep =
    run.steps.find((s) => s.status === "running") ||
    run.steps[run.steps.length - 1];

  const confidenceText = formatConfidenceText(run.answer?.confidence);
  const keyNumbers = run.answer?.key_numbers || [];
  const hasAnySampleSize = keyNumbers.some(showSample);
  const caveats = run.answer?.caveats || [];

  const hasMetaLinks =
    Boolean(confidenceText) ||
    (!isRunning && run.steps.length > 0) ||
    run.sqlQueries.length > 0;

  const handleCopySql = async (sqlText: string) => {
    try {
      await navigator.clipboard.writeText(sqlText);
      message.success("已复制 SQL");
    } catch {
      message.warning("复制失败，请手动选中复制");
    }
  };

  return (
    <div className="turn-block">
      <div className="user-question-row">
        <div className="user-question-bubble">{run.question} <span>{run.dataset === "v2" ? "v2 多表" : "v1 单表"}</span></div>
      </div>

      <div className="analyst-reply">
        {run.contextRunId && <div className="followup-summary">
          <div>基于：{run.contextSnapshot?.source_question || '上一条分析'}</div>
          {followupLines(run).map((line) => <div key={line.text} className={line.warning ? 'followup-warning' : ''}>{line.text}</div>)}
        </div>}
        {onFollowup && run.status === 'answered' && run.answer?.confidence !== 'low' && run.followupCandidate?.eligible &&
          <button type="button" className="analyst-action-link" disabled={disabledActions} onClick={() => onFollowup(run)}>基于此追问</button>}

        {run.connectionWarning && (
          <div role="status">{run.connectionWarning}</div>
        )}
        {/* 1. 分析进行中：轻量文字流，不套灰框 */}
        {isRunning && (
          <div className="analyst-running">
            {completedSteps.length > 0 && (
              <div className="analyst-step-history">
                {completedSteps.map((step) => (
                  <div key={step.id} className="analyst-step-done-line">
                    <span className="step-check">
                      {step.status === "error" ? "!" : "✓"}
                    </span>
                    <span>{step.label}</span>
                  </div>
                ))}
              </div>
            )}
            <div className="analyst-running-active">
              <span className="pulse-dot" />
              <span className="analyst-running-label">
                {activeStep?.label ||
                  (run.status === "queued"
                    ? "正在排队准备分析…"
                    : "正在查询与计算…")}
              </span>
              <span className="analyst-running-timer tabular-nums">
                本页等待 {elapsed}s
              </span>
            </div>
          </div>
        )}

        {/* 2. 追问澄清态：像真人分析师一样直接反问，给出干净的选项 */}
        {run.status === "clarification_needed" && run.clarification && (
          <div className="analyst-clarify">
            <p className="analyst-prose">{run.clarification.question}</p>

            <div className="analyst-choices">
              {run.clarification.options.map((opt) => {
                const isSelected = run.selectedClarification === opt;
                const isLocked =
                  Boolean(run.selectedClarification) || disabledActions;
                return (
                  <button
                    key={opt}
                    type="button"
                    className={`analyst-choice-btn ${isSelected ? "selected" : ""}`}
                    disabled={isLocked}
                    onClick={() => onSelectClarification(run.id, opt)}
                  >
                    {isSelected ? `✓ ${opt}` : opt}
                  </button>
                );
              })}

              {!run.selectedClarification && !customClarifyOpen && (
                <button
                  type="button"
                  className="analyst-choice-btn muted"
                  disabled={disabledActions}
                  onClick={() => setCustomClarifyOpen(true)}
                >
                  其他说明…
                </button>
              )}
            </div>

            {!run.selectedClarification && customClarifyOpen && (
              <Space.Compact
                style={{ marginTop: 10, width: "100%", maxWidth: 400 }}
              >
                <Input
                  size="small"
                  placeholder="补充具体的统计范围或口径"
                  value={customClarifyText}
                  onChange={(e) => setCustomClarifyText(e.target.value)}
                  onPressEnter={() => {
                    if (customClarifyText.trim() && !disabledActions) {
                      onSelectClarification(run.id, customClarifyText.trim());
                      setCustomClarifyOpen(false);
                    }
                  }}
                />
                <Button
                  size="small"
                  type="primary"
                  disabled={!customClarifyText.trim() || disabledActions}
                  onClick={() => {
                    onSelectClarification(run.id, customClarifyText.trim());
                    setCustomClarifyOpen(false);
                  }}
                >
                  继续
                </Button>
              </Space.Compact>
            )}
          </div>
        )}

        {/* 3. 正式回答：自然段落开篇 + 紧凑细线数据表 + 低调附注 */}
        {!isRunning && run.answer && (
          <>
            <p className="analyst-prose">{run.answer.conclusion}</p>

            {keyNumbers.length > 0 && (
              <table className="analyst-ledger">
                <tbody>
                  {keyNumbers.map((kn, idx) => (
                    <tr key={`${kn.name}-${idx}`}>
                      <td className="ledger-name">{kn.name}</td>
                      <td className="ledger-val tabular-nums">
                        <span className="ledger-num">{displayValue(kn)}</span>
                        {kn.unit !== "ratio" && displayUnit(kn.unit) && (
                          <span className="ledger-unit">
                            {displayUnit(kn.unit)}
                          </span>
                        )}
                      </td>
                      {hasAnySampleSize && (
                        <td className="ledger-sample tabular-nums">
                          {showSample(kn)
                            ? `样本 ${formatExactNumber(kn.sample_size!)} 条`
                            : ""}
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </>
        )}

        {/* 4. 图表（仅在接口返回图表时自然嵌入） */}
        {run.charts.length > 0 && (
          <Image.PreviewGroup>
            <div className="analyst-figures">
              {run.charts.map((ch, idx) => (
                <figure key={`${ch.file}-${idx}`} className="analyst-figure">
                  <Image
                    src={getRunChartUrl(run.id, ch.file)}
                    alt={ch.title || "分析图表"}
                    style={{ maxWidth: "100%", borderRadius: 6 }}
                  />
                  {ch.title && <figcaption>{ch.title}</figcaption>}
                </figure>
              ))}
            </div>
          </Image.PreviewGroup>
        )}

        {/* 5. 查询结果明细表（仅在接口返回结果表引用时渲染） */}
        {run.resultRefs.length > 0 && (
          <div className="analyst-tables">
            {run.resultRefs.map((refItem) => {
              const tableData = loadedTables[refItem.ref] || refItem;
              const isLoading = Boolean(loadingRefs[refItem.ref]);

              const columns = tableData.columns.map((col, colIdx) => ({
                title: col,
                dataIndex: String(colIdx),
                key: `${col}-${colIdx}`,
                render: (val: unknown) => {
                  if (val === null || val === undefined) {
                    return (
                      <Typography.Text type="secondary">—</Typography.Text>
                    );
                  }
                  if (typeof val === "number") {
                    return (
                      <span className="tabular-nums">
                        {formatExactNumber(val)}
                      </span>
                    );
                  }
                  return String(val);
                },
              }));

              const dataSource = tableData.rows.map((row, rIdx) => {
                const rowObj: Record<string, unknown> = { key: `${rIdx}` };
                row.forEach((cell, cIdx) => {
                  rowObj[String(cIdx)] = cell;
                });
                return rowObj;
              });

              return (
                <div key={refItem.ref} className="analyst-table-wrap">
                  {(tableData.title || typeof tableData.total === "number") && (
                    <div className="analyst-table-caption">
                      <span>{tableData.title || "查询结果明细"}</span>
                      {typeof tableData.total === "number" && (
                        <span className="tabular-nums">
                          共 {formatExactNumber(tableData.total)} 行
                        </span>
                      )}
                    </div>
                  )}
                  {tableErrors[refItem.ref] && (
                    <div role="alert">{tableErrors[refItem.ref]}</div>
                  )}
                  <Table
                    size="small"
                    loading={isLoading}
                    columns={columns}
                    dataSource={dataSource}
                    scroll={{ x: "max-content" }}
                    pagination={
                      dataSource.length > 10
                        ? {
                            pageSize: 10,
                            size: "small",
                            showSizeChanger: false,
                          }
                        : false
                    }
                  />
                </div>
              );
            })}
          </div>
        )}

        {/* 6. 数据边界与元信息尾注（无底色、无图标、无彩色胶囊） */}
        {!isRunning && (caveats.length > 0 || hasMetaLinks) && (
          <div className="analyst-footnote">
            {caveats.map((item, idx) => (
              <div key={idx} className="analyst-caveat-line">
                {item}
              </div>
            ))}

            {hasMetaLinks && (
              <div className="analyst-meta-bar">
                {confidenceText && <span>{confidenceText}</span>}

                {run.steps.length > 0 && (
                  <button
                    type="button"
                    className="analyst-meta-btn"
                    onClick={() => setStepsExpanded((v) => !v)}
                  >
                    {stepsExpanded
                      ? "收起步骤"
                      : `查看 ${run.steps.length} 条工具记录`}
                    {typeof run.durationSeconds === "number"
                      ? `（${run.durationSeconds.toFixed(1)}s）`
                      : ""}
                  </button>
                )}

                {run.sqlQueries.length > 0 && (
                  <button
                    type="button"
                    className="analyst-meta-btn"
                    onClick={() => setSqlExpanded((v) => !v)}
                  >
                    {sqlExpanded
                      ? "收起 SQL"
                      : run.sqlQueries.length > 1
                        ? `查看 SQL（${run.sqlQueries.length}）`
                        : "查看 SQL"}
                  </button>
                )}
              </div>
            )}

            {stepsExpanded && run.steps.length > 0 && (
              <div className="analyst-expanded-steps">
                {run.steps.map((st, idx) => (
                  <div key={st.id} className="analyst-step-done-line">
                    <span className="tabular-nums" style={{ color: "#9ca3af" }}>
                      {idx + 1}.
                    </span>
                    <span>{st.label}</span>
                  </div>
                ))}
              </div>
            )}

            {sqlExpanded && run.sqlQueries.length > 0 && (
              <div className="analyst-sql-drawer">
                {run.sqlQueries.map((sq, idx) => (
                  <div key={idx} className="analyst-sql-item">
                    <div className="analyst-sql-toolbar">
                      <span>
                        {sq.title ||
                          `查询语句 ${run.sqlQueries.length > 1 ? idx + 1 : ""}`}
                      </span>
                      <button
                        type="button"
                        className="analyst-meta-btn"
                        onClick={() => void handleCopySql(sq.sql)}
                      >
                        <CopyOutlined style={{ marginRight: 4 }} />
                        复制
                      </button>
                    </div>
                    <pre className="sql-code-block">{sq.sql}</pre>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* 7. 超时与异常：克制的左侧细线提示与轻量操作，不渲染刺眼红框 */}
        {(run.status === "budget_exceeded" || run.status === "error") && (
          <div className="analyst-error">
            <div className="analyst-error-text">
              {run.errorMessage ||
                (run.status === "budget_exceeded"
                  ? "本次分析预算已耗尽。"
                  : "查询过程中遇到了异常，暂时没能拿到结果，请稍后重试或调整提问方式。")}
            </div>
            <div className="analyst-error-actions">
              <button
                type="button"
                className="analyst-action-link primary"
                disabled={disabledActions}
                onClick={() => onRetryQuestion(run.question)}
              >
                重新提交
              </button>
              <span className="analyst-dot-sep">·</span>
              <button
                type="button"
                className="analyst-action-link"
                onClick={() => onEditQuestion(run.question)}
              >
                修改问题重问
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
