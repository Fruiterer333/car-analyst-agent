import React, { useEffect, useRef, useState } from "react";
import {
  Button,
  Input,
  InputNumber,
  Popover,
  Select,
  Switch,
  Tag,
  Tooltip,
} from "antd";
import type { TextAreaRef } from "antd/es/input/TextArea";
import {
  ArrowUpOutlined,
  BookOutlined,
  EditOutlined,
  SettingOutlined,
  BarChartOutlined,
  CalendarOutlined,
  QuestionCircleOutlined,
  ArrowRightOutlined,
  DatabaseOutlined,
} from "@ant-design/icons";
import {
  DEFAULT_AGENT_CONFIG,
  type AgentConfig,
  type MetaInfo,
  type RunRecord,
} from "../api";
import { VehicleSketch } from "./VehicleSketch";
import { RunTurnCard } from "./RunTurnCard";

interface ChatWorkspaceProps {
  dataset?: "v1" | "v2";
  onChangeDataset?: (dataset: "v1" | "v2") => void;
  sessionId: string | null;
  sessionTitle: string;
  runs: RunRecord[];
  meta: MetaInfo;
  selectedModel: string;
  config: AgentConfig;
  isBusy: boolean;
  onChangeModel: (model: string) => void;
  onChangeConfig: (next: AgentConfig) => void;
  onSubmitQuestion: (question: string, contextRunId?: string) => void;
  onSelectClarification: (runId: string, answer: string) => void;
  onOpenDataRef: () => void;
}

const EXAMPLE_ICONS = [
  BarChartOutlined,
  CalendarOutlined,
  QuestionCircleOutlined,
];
const EXAMPLE_CATEGORY_TAGS = [
  "90 天成交排行",
  "30 天成交排行",
  "时间范围确认",
];

export const ChatWorkspace: React.FC<ChatWorkspaceProps> = ({
  dataset = "v1",
  onChangeDataset,
  sessionId,
  sessionTitle,
  runs,
  meta,
  selectedModel,
  config,
  isBusy,
  onChangeModel,
  onChangeConfig,
  onSubmitQuestion,
  onSelectClarification,
  onOpenDataRef,
}) => {
  const [reference, setReference] = useState<{
    id: string;
    session: string | null;
  } | null>(null);
  const selectedReference =
    reference?.session === sessionId
      ? runs.find((r) => r.id === reference.id)
      : undefined;
  useEffect(() => {
    if (!selectedReference) setReference(null);
  }, [selectedReference]);
  useEffect(() => {
    setReference(null);
  }, [dataset]);
  const [draft, setDraft] = useState<string>("");
  const [settingsOpen, setSettingsOpen] = useState<boolean>(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<TextAreaRef | null>(null);
  const prevSessionRef = useRef<string | null | undefined>(undefined);

  // 切换会话或进入空白新建对话时回到顶部；同一会话内新增提问或实时流更新时平滑滚到底部
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;

    if (prevSessionRef.current !== sessionId || runs.length === 0) {
      prevSessionRef.current = sessionId;
      if (isBusy) {
        el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
      } else {
        el.scrollTo({ top: 0, behavior: "auto" });
      }
      return;
    }

    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, [
    sessionId,
    isBusy,
    runs.length,
    runs[runs.length - 1]?.status,
    runs[runs.length - 1]?.steps.length,
  ]);

  const running = runs.some(
    (run) => run.status === "queued" || run.status === "running",
  );

  const handleSend = () => {
    const q = draft.trim();
    if (!q || isBusy) return;
    setDraft("");
    onSubmitQuestion(q, selectedReference?.id);
    setReference(null);
  };

  const handleEditQuestion = (question: string) => {
    setDraft(question);
    window.setTimeout(() => {
      inputRef.current?.focus();
    }, 50);
  };

  const advancedSettingsContent = (
    <div style={{ width: 296, padding: "4px 2px" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: 12,
        }}
      >
        <span style={{ fontWeight: 600, fontSize: 13.5, color: "#111827" }}>
          高级分析选项
        </span>
        <Button
          type="link"
          size="small"
          style={{ padding: 0, fontSize: 12 }}
          onClick={() => onChangeConfig({ ...DEFAULT_AGENT_CONFIG })}
        >
          恢复默认
        </Button>
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 13 }}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
          }}
        >
          <div>
            <div style={{ fontSize: 13, fontWeight: 500 }}>统一指标口径</div>
            <div style={{ fontSize: 11.5, color: "#6b7280" }}>
              优先按标准指标与字段定义生成查询
            </div>
          </div>
          <Switch
            size="small"
            checked={config.semantic_layer}
            onChange={(checked) =>
              onChangeConfig({ ...config, semantic_layer: checked })
            }
          />
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
          }}
        >
          <div>
            <div style={{ fontSize: 13, fontWeight: 500 }}>模糊问题先追问</div>
            <div style={{ fontSize: 11.5, color: "#6b7280" }}>
              时间范围或统计口径不明确时先让你选择
            </div>
          </div>
          <Switch
            size="small"
            checked={config.clarify}
            onChange={(checked) =>
              onChangeConfig({ ...config, clarify: checked })
            }
          />
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
          }}
        >
          <div>
            <div style={{ fontSize: 13, fontWeight: 500 }}>结果自动自检</div>
            <div style={{ fontSize: 11.5, color: "#6b7280" }}>
              输出前核对样本量、异常值与边界说明
            </div>
          </div>
          <Switch
            size="small"
            checked={config.self_check}
            onChange={(checked) =>
              onChangeConfig({ ...config, self_check: checked })
            }
          />
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            paddingTop: 8,
            borderTop: "1px solid #f1f5f9",
          }}
        >
          <div>
            <div style={{ fontSize: 13, fontWeight: 500 }}>单次最大耗时</div>
            <div style={{ fontSize: 11.5, color: "#6b7280" }}>
              在执行节点之间检查耗时预算（秒）
            </div>
          </div>
          <InputNumber
            size="small"
            min={15}
            max={300}
            step={5}
            value={config.max_seconds}
            onChange={(val) => {
              if (typeof val === "number" && val >= 15) {
                onChangeConfig({ ...config, max_seconds: val });
              }
            }}
            style={{ width: 78 }}
          />
        </div>
      </div>
    </div>
  );

  const composer = (
    <div className="composer-dock">
      {selectedReference && (
        <div className="followup-reference" role="status">
          <span>基于：{selectedReference.question.slice(0, 80)}</span>
          <button
            type="button"
            aria-label="取消引用"
            onClick={() => setReference(null)}
          >
            ×
          </button>
          <div>
            将沿用：
            {selectedReference.followupCandidate?.time
              ? `时间 ${selectedReference.followupCandidate.time.start} 至 ${selectedReference.followupCandidate.time.end}`
              : "时间未核实"}
            {selectedReference.followupCandidate?.metric
              ? ` · 指标 ${selectedReference.followupCandidate.metric.label}`
              : " · 指标未核实"}
          </div>
          <small>车型、地区等筛选条件不会自动带入，请在追问里写明。</small>
        </div>
      )}
      <div className="composer-card">
        <Input.TextArea
          aria-label="分析问题"
          ref={inputRef}
          variant="borderless"
          autoSize={{ minRows: 1, maxRows: 5 }}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="输入分析问题，按 Enter 发送，Shift + Enter 换行"
          style={{ padding: "2px 0", fontSize: 14.5, resize: "none" }}
          onKeyDown={(e) => {
            if (
              e.key === "Enter" &&
              !e.shiftKey &&
              !e.nativeEvent.isComposing
            ) {
              e.preventDefault();
              handleSend();
            }
          }}
        />
        <div className="composer-bottom-bar">
          <span className="composer-hint">
            {!selectedModel
              ? "当前无法提交，可先编辑问题。"
              : running
                ? "正在执行当前分析，请稍候…"
                : meta.fake
                  ? "离线演示不支持追问；每个问题独立分析"
                  : "普通输入独立分析；点回答上的「基于此追问」可沿用已核实时间和指标"}
          </span>
          <Button
            type="primary"
            icon={<ArrowUpOutlined />}
            disabled={!draft.trim() || isBusy}
            loading={isBusy && Boolean(selectedModel)}
            onClick={handleSend}
          >
            提问分析
          </Button>
        </div>
      </div>
    </div>
  );

  return (
    <main className="workspace-main">
      <header className="workspace-header">
        <div className="workspace-header-left">
          <DatabaseOutlined className="dataset-icon" />
          <Select
            variant="borderless"
            aria-label="数据集"
            value={dataset}
            disabled={isBusy}
            onChange={onChangeDataset}
            options={[
              { value: "v1", label: "v1 单表" },
              { value: "v2", label: "v2 多表" },
            ]}
          />

          <div className="workspace-title">{sessionTitle}</div>
          {meta.fake && (
            <Tooltip title="后端离线模式：脚本调用真实数据库与工具，不调用模型">
              <Tag
                color="blue"
                bordered={false}
                style={{
                  margin: 0,
                  cursor: "help",
                  fontSize: 11.5,
                  flexShrink: 0,
                }}
              >
                离线演示
              </Tag>
            </Tooltip>
          )}
        </div>

        <div className="workspace-header-right">
          <Button
            className="reference-button"
            type="text"
            icon={<BookOutlined />}
            onClick={onOpenDataRef}
            style={{ borderRadius: 8 }}
          >
            数据与指标参考
          </Button>

          <Select
            aria-label="分析模型"
            placeholder="暂无可用模型"
            disabled={!meta.models.length}
            value={selectedModel || undefined}
            onChange={onChangeModel}
            options={meta.models.map((m) => ({
              value: m.id,
              label: m.label,
            }))}
            className="model-picker"
            popupMatchSelectWidth={false}
          />

          <Popover
            trigger="click"
            placement="bottomRight"
            open={settingsOpen}
            onOpenChange={setSettingsOpen}
            content={advancedSettingsContent}
          >
            <Button
              size="small"
              type="text"
              icon={<SettingOutlined />}
              title="高级分析选项"
              aria-label="高级设置"
              style={{ color: "#6b7280" }}
            />
          </Popover>
        </div>
      </header>

      <div className="chat-scroll-area" ref={scrollRef}>
        {runs.length === 0 ? (
          <div className="empty-welcome">
            <div className="welcome-intro">
              <div>
                <div className="empty-hero-badge">
                  <BarChartOutlined /> 车辆拍卖分析
                </div>
                <h1 className="empty-hero-title">想了解哪些成交规律？</h1>
                <p className="empty-hero-desc">
                  用中文提问，查看成交数据、可视化图表与查询依据。
                </p>
                {meta.coverage.start && meta.coverage.end && (
                  <div className="coverage">
                    <CalendarOutlined /> 数据范围　{meta.coverage.start} 至{" "}
                    {meta.coverage.end}
                  </div>
                )}
              </div>
              <VehicleSketch />
            </div>
            {composer}
            {meta.example_questions.length > 0 && (
              <section className="examples">
                <h2>试试这些问题</h2>
                <div className="sample-grid">
                  {meta.example_questions.slice(0, 4).map((q, idx) => {
                    const Icon = EXAMPLE_ICONS[idx] || BarChartOutlined;
                    return (
                      <div key={q} className="sample-card">
                        <button
                          type="button"
                          className="sample-submit"
                          disabled={isBusy}
                          onClick={() => onSubmitQuestion(q)}
                        >
                          <span className="sample-label">
                            <Icon />
                            {EXAMPLE_CATEGORY_TAGS[idx] || "数据分析示例"}
                          </span>
                          <span className="sample-card-text">{q}</span>
                          <ArrowRightOutlined className="sample-arrow" />
                        </button>
                        <Tooltip title="填入输入框编辑后再发送">
                          <Button
                            size="small"
                            type="text"
                            className="sample-edit"
                            aria-label={`编辑问题：${q}`}
                            icon={<EditOutlined />}
                            onClick={() => handleEditQuestion(q)}
                          />
                        </Tooltip>
                      </div>
                    );
                  })}
                </div>
              </section>
            )}
          </div>
        ) : (
          <div className="chat-container">
            {runs.map((run) => (
              <RunTurnCard
                key={run.id}
                run={run}
                disabledActions={isBusy}
                onSelectClarification={onSelectClarification}
                onFollowup={
                  !meta.fake && (run.dataset || "v1") === dataset
                    ? (r) => {
                        setReference({ id: r.id, session: sessionId });
                        inputRef.current?.focus();
                      }
                    : undefined
                }
                onRetryQuestion={(q) => {
                  setReference(null);
                  onSubmitQuestion(q);
                }}
                onEditQuestion={handleEditQuestion}
              />
            ))}
          </div>
        )}
      </div>

      {runs.length > 0 && composer}
    </main>
  );
};
