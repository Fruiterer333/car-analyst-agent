import React, { useCallback, useEffect, useRef, useState } from "react";
import { Alert, message } from "antd";
import {
  DEFAULT_AGENT_CONFIG,
  PROMPT_EXAMPLE_QUESTIONS,
  fetchMeta,
  fetchSessionDetail,
  fetchSessions,
  submitClarification,
  submitRun,
  subscribeRunEvents,
  type AgentConfig,
  type MetaInfo,
  type RunRecord,
  type SessionSummary,
} from "./api";
import { Sidebar } from "./components/Sidebar";
import { ChatWorkspace } from "./components/ChatWorkspace";
import { DataReferenceDrawer } from "./components/DataReferenceDrawer";
import { EvalPage } from "./components/EvalPage";

const INITIAL_META: MetaInfo = {
  models: [],
  default_model: "",
  default_config: { ...DEFAULT_AGENT_CONFIG },
  coverage: {},
  sparse_periods: [],
  example_questions: PROMPT_EXAMPLE_QUESTIONS,
};

export const App: React.FC = () => {
  const [initError, setInitError] = useState(false);
  const [meta, setMeta] = useState<MetaInfo>(INITIAL_META);
  const [dataset, setDataset] = useState<"v1" | "v2">("v1");
  const [selectedModel, setSelectedModel] = useState<string>("");
  const [config, setConfig] = useState<AgentConfig>({
    ...DEFAULT_AGENT_CONFIG,
  });

  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [sessionTitle, setSessionTitle] = useState<string>("新建分析对话");
  const [runs, setRuns] = useState<RunRecord[]>([]);

  const [activeView, setActiveView] = useState<"chat" | "eval">("chat");
  const [dataRefOpen, setDataRefOpen] = useState<boolean>(false);

  const navigation = useRef(0);
  const submitting = useRef(false);
  const [sessionLoading, setSessionLoading] = useState(false);
  const [pending, setPending] = useState(false);
  const streamUnsubMap = useRef<Map<string, () => void>>(new Map());

  const clearAllStreams = useCallback(() => {
    streamUnsubMap.current.forEach((unsub) => unsub());
    streamUnsubMap.current.clear();
  }, []);

  useEffect(() => {
    return () => clearAllStreams();
  }, [clearAllStreams]);

  const attachRunStream = useCallback((runId: string) => {
    const existing = streamUnsubMap.current.get(runId);
    if (existing) existing();

    const unsub = subscribeRunEvents(runId, {
      onStatus: (status) =>
        setRuns((prev) =>
          prev.map((r) => (r.id === runId ? { ...r, status } : r)),
        ),
      onStep: (liveSteps) => {
        setRuns((prev) =>
          prev.map((r) =>
            r.id === runId
              ? {
                  ...r,
                  status: "running",
                  steps: liveSteps,
                  connectionWarning: undefined,
                }
              : r,
          ),
        );
      },
      onComplete: (completedRun) => {
        streamUnsubMap.current.delete(runId);
        setRuns((prev) => prev.map((r) => (r.id === runId ? completedRun : r)));
        void fetchSessions()
          .then(setSessions)
          .catch(() => undefined);
      },
      onStreamError: () => {
        setRuns((prev) =>
          prev.map((r) =>
            r.id === runId
              ? {
                  ...r,
                  connectionWarning: "实时连接中断，正在尝试读取运行状态…",
                }
              : r,
          ),
        );
      },
    });

    streamUnsubMap.current.set(runId, unsub);
  }, []);

  const loadSessionById = useCallback(
    async (sessionId: string) => {
      const version = ++navigation.current;
      clearAllStreams();
      setRuns([]);
      setSessionTitle("加载会话…");
      setSessionLoading(true);
      setActiveView("chat");
      setActiveSessionId(sessionId);
      try {
        const detail = await fetchSessionDetail(sessionId);
        if (version !== navigation.current) return;
        setSessionTitle(detail.title);
        setRuns(detail.runs);

        detail.runs.forEach((r) => {
          if (r.status === "queued" || r.status === "running") {
            attachRunStream(r.id);
          }
        });
      } catch {
        if (version === navigation.current) {
          setSessionTitle("加载历史会话失败");
          message.error("加载历史会话失败");
        }
      } finally {
        if (version === navigation.current) setSessionLoading(false);
      }
    },
    [attachRunStream, clearAllStreams],
  );

  // 初始化加载元信息与会话列表
  useEffect(() => {
    let cancelled = false;
    const version = navigation.current;
    Promise.all([fetchMeta(), fetchSessions()])
      .then(([metaRes, sessionList]) => {
        if (cancelled) return;
        setMeta(metaRes);
        setDataset(metaRes.dataset || "v1");
        setSelectedModel(metaRes.default_model);
        setConfig(metaRes.default_config);
        setSessions(sessionList);

        // 若已有历史会话，默认打开第一条便于直接查看；点击“新建分析对话”可随时体验空白态
        if (sessionList.length > 0 && navigation.current === version) {
          void loadSessionById(sessionList[0].id);
        }
      })
      .catch(() => {
        if (!cancelled) setInitError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [loadSessionById]);

  const handleNewChat = () => {
    navigation.current++;
    clearAllStreams();
    setActiveView("chat");
    setActiveSessionId(null);
    setSessionTitle("新建分析对话");
    setSessionLoading(false);
    setRuns([]);
  };

  const handleSubmitQuestion = async (question: string, contextRunId?: string) => {
    const trimmed = question.trim();
    if (!trimmed || !selectedModel || submitting.current) return;
    submitting.current = true;
    setPending(true);
    const version = navigation.current;

    try {
      const res = await submitRun({
        question: trimmed,
        dataset,
        model: selectedModel,
        config,
        session_id: activeSessionId || undefined,
        ...(contextRunId ? { context_run_id: contextRunId } : {}),
      });

      if (version !== navigation.current) {
        void fetchSessions()
          .then(setSessions)
          .catch(() => undefined);
        return;
      }
      const nextSessionId = res.session_id;
      if (!activeSessionId) {
        setActiveSessionId(nextSessionId);
        setSessionTitle(trimmed.slice(0, 28));
      }

      const optimisticRun: RunRecord = {
        id: res.run_id,
        session_id: nextSessionId,
        question: trimmed,
        dataset,
        status: "queued",
        sqlQueries: [],
        resultRefs: [],
        charts: [],
        steps: [],
      };

      setRuns((prev) => [...prev, optimisticRun]);
      attachRunStream(res.run_id);

      setSessions((prev) => {
        const exists = prev.some((s) => s.id === nextSessionId);
        if (exists) {
          return prev.map((s) =>
            s.id === nextSessionId
              ? { ...s, runCount: (s.runCount || 0) + 1 }
              : s,
          );
        }
        return [
          {
            id: nextSessionId,
            title: trimmed.slice(0, 28),
            runCount: 1,
          },
          ...prev,
        ];
      });
    } catch (err) {
      const errMsg =
        err instanceof Error ? err.message : "提交问题失败，请稍后重试";
      const localFailRun: RunRecord = {
        id: `local-err-${Date.now()}`,
        question: trimmed,
        dataset,
        status: "error",
        errorMessage: errMsg,
        sqlQueries: [],
        resultRefs: [],
        charts: [],
        steps: [],
      };
      if (version === navigation.current)
        setRuns((prev) => [...prev, localFailRun]);
    } finally {
      submitting.current = false;
      setPending(false);
    }
  };

  const handleSelectClarification = async (runId: string, answer: string) => {
    if (submitting.current) return;
    submitting.current = true;
    setPending(true);
    const version = navigation.current;
    const targetRun = runs.find((r) => r.id === runId);
    setRuns((prev) =>
      prev.map((r) =>
        r.id === runId ? { ...r, selectedClarification: answer } : r,
      ),
    );

    try {
      const res = await submitClarification(runId, answer);
      if (version !== navigation.current) return;
      const followUpQuestion = targetRun
        ? `${targetRun.question}（确认范围：${answer}）`
        : answer;

      const nextRun: RunRecord = {
        id: res.run_id,
        session_id: res.session_id || activeSessionId || undefined,
        question: followUpQuestion,
        status: "queued",
        sqlQueries: [],
        resultRefs: [],
        charts: [],
        steps: [],
      };

      setRuns((prev) => [...prev, nextRun]);
      attachRunStream(res.run_id);
    } catch (err) {
      const errMsg =
        err instanceof Error ? err.message : "提交澄清选项失败，请重试";
      message.error(errMsg);
      setRuns((prev) =>
        prev.map((r) =>
          r.id === runId ? { ...r, selectedClarification: undefined } : r,
        ),
      );
    } finally {
      submitting.current = false;
      setPending(false);
    }
  };

  const isBusy = runs.some(
    (r) => r.status === "queued" || r.status === "running",
  );

  return (
    <div className="app-shell">
      <Sidebar
        sessions={sessions}
        activeSessionId={activeSessionId}
        activeView={activeView}
        onNewChat={handleNewChat}
        onSelectSession={(sid) => void loadSessionById(sid)}
        onOpenDataRef={() => setDataRefOpen(true)}
        onSwitchView={setActiveView}
      />

      {initError ? (
        <div className="workspace-main disconnected">
          <Alert showIcon type="warning" message="后端连接失败，请检查服务后刷新页面。" />
          <ChatWorkspace
            sessionId={null}
            sessionTitle="新建分析对话"
            runs={[]}
            meta={meta}
            selectedModel=""
            config={config}
            isBusy={true}
            onChangeModel={setSelectedModel}
            onChangeConfig={setConfig}
            onSubmitQuestion={() => undefined}
            onSelectClarification={() => undefined}
            onOpenDataRef={() => setDataRefOpen(true)}
          />
        </div>
      ) : activeView === "chat" ? (
        <ChatWorkspace
          dataset={dataset}
          onChangeDataset={(value) => { setDataset(value); void fetchMeta(value).then(setMeta).catch(() => message.error("数据集不可用")); }}
          sessionId={activeSessionId}
          sessionTitle={sessionTitle}
          runs={runs}
          meta={meta}
          selectedModel={selectedModel}
          config={config}
          isBusy={isBusy || pending || sessionLoading || !selectedModel}
          onChangeModel={setSelectedModel}
          onChangeConfig={setConfig}
          onSubmitQuestion={(q, source) => void handleSubmitQuestion(q, source)}
          onSelectClarification={(runId, ans) =>
            void handleSelectClarification(runId, ans)
          }
          onOpenDataRef={() => setDataRefOpen(true)}
        />
      ) : (
        <EvalPage onBackToChat={() => setActiveView("chat")} />
      )}

      <DataReferenceDrawer
        dataset={dataset}
        open={dataRefOpen}
        meta={meta}
        onClose={() => setDataRefOpen(false)}
      />
    </div>
  );
};

export default App;
