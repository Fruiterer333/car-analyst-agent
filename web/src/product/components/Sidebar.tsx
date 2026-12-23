import React from "react";
import {
  PlusOutlined,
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

export const Sidebar: React.FC<SidebarProps> = ({
  sessions,
  activeSessionId,
  activeView,
  onNewChat,
  onSelectSession,
  onOpenDataRef,
  onSwitchView,
}) => {
  return (
    <aside className="sidebar">
      <div className="sidebar-brand">
        <div className="brand-mark" aria-hidden="true">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none">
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

      <div className="sidebar-section-label">历史会话</div>
      <div className="session-list">
        {sessions.length === 0 ? (
          <div
            style={{ padding: "14px 10px", fontSize: 12.5, color: "#6b7280" }}
          >
            暂无历史会话，提问后会自动保存在这里
          </div>
        ) : (
          sessions.map((s) => {
            const isActive = activeView === "chat" && activeSessionId === s.id;
            return (
              <button
                key={s.id}
                type="button"
                className={`session-item ${isActive ? "active" : ""}`}
                onClick={() => onSelectSession(s.id)}
              >
                <div className="session-item-title">{s.title}</div>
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
};
