import React, { useState } from "react";
import { Drawer, Grid } from "antd";
import {
  PlusOutlined,
  MenuOutlined,
  HistoryOutlined,
  BookOutlined,
  CheckSquareOutlined,
} from "@ant-design/icons";
import type { SessionSummary } from "../api";

interface SidebarProps {
  sessions: SessionSummary[];
  activeSessionId: string | null;
  activeView: "chat" | "eval";
  onNewChat: () => void;
  onSelectSession: (sessionId: string) => void;
  onOpenDataRef: () => void;
  onSwitchView: (view: "chat" | "eval") => void;
}

function sessionInfo(session: SessionSummary & { created_at?: string }) {
  const info: string[] = [];
  const created = session.created_at?.replace(
    /^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)$/,
    "$1T$2Z",
  );
  const date = session.updatedAt || created;
  if (date && Number.isFinite(Date.parse(date))) {
    const time = new Date(date).toLocaleString("zh-CN", {
      dateStyle: "short",
      timeStyle: "short",
    });
    info.push(`${session.updatedAt ? "更新" : "创建"}于 ${time}`);
  }
  if (typeof session.runCount === "number") info.push(`${session.runCount} 轮`);
  return info.join(" · ");
}

export const Sidebar: React.FC<SidebarProps> = ({
  sessions,
  activeSessionId,
  activeView,
  onNewChat,
  onSelectSession,
  onOpenDataRef,
  onSwitchView,
}) => {
  const [open, setOpen] = useState(false);
  const compact = !Grid.useBreakpoint().md;
  const content = (
    <aside
      className="sidebar"
      onClick={(event) => {
        if ((event.target as Element).closest("button")) setOpen(false);
      }}
    >
      <div className="sidebar-brand">
        <div className="brand-mark" aria-hidden="true">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
            <path
              d="M4 15.5L8.5 10L13 13.5L20 6.5"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <path
              d="M16 6.5H20V10.5"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <path
              d="M4 19.5H20"
              stroke="currentColor"
              strokeWidth="1.8"
              strokeLinecap="round"
              opacity="0.7"
            />
          </svg>
        </div>
        <div>
          <div className="brand-title">车拍分析助手</div>
          <div className="brand-subtitle">美国二手车拍卖成交数据</div>
        </div>
      </div>

      <div className="sidebar-new-btn-wrap">
        <button type="button" className="new-chat-btn" onClick={onNewChat}>
          <PlusOutlined />
          <span>新建分析对话</span>
        </button>
      </div>

      <div className="sidebar-section-label">
        <HistoryOutlined /> 历史会话
      </div>
      <div className="session-list">
        {sessions.length === 0 ? (
          <div className="session-empty">
            暂无历史会话
            <br />
            提问后会自动保存在这里
          </div>
        ) : (
          sessions.map((s) => {
            const isActive = activeView === "chat" && activeSessionId === s.id;
            const info = sessionInfo(s);
            return (
              <button
                key={s.id}
                type="button"
                className={`session-item ${isActive ? "active" : ""}`}
                onClick={() => onSelectSession(s.id)}
              >
                <div className="session-item-title" title={s.title}>
                  {s.title}
                </div>
                {info && <div className="session-item-meta">{info}</div>}
              </button>
            );
          })
        )}
      </div>

      <div className="sidebar-footer">
        <button
          type="button"
          className="sidebar-nav-btn"
          onClick={onOpenDataRef}
        >
          <BookOutlined />
          <span>数据与指标参考</span>
        </button>
        <button
          type="button"
          className={`sidebar-nav-btn ${activeView === "eval" ? "active" : ""}`}
          onClick={() => onSwitchView(activeView === "eval" ? "chat" : "eval")}
        >
          <CheckSquareOutlined />
          <span>评测记录</span>
        </button>
      </div>
    </aside>
  );
  if (!compact) return content;
  return (
    <>
      <button
        className="mobile-menu"
        aria-label="会话导航"
        aria-expanded={open}
        onClick={() => setOpen(true)}
      >
        <MenuOutlined />
      </button>
      <Drawer
        placement="left"
        width={272}
        open={open}
        onClose={() => setOpen(false)}
        title="会话导航"
        styles={{ body: { padding: 0 } }}
      >
        {content}
      </Drawer>
    </>
  );
};
