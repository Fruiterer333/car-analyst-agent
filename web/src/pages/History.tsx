import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQueries } from '@tanstack/react-query'
import { labels, Meta, sessionQuery, useSessions } from '../api'
export function History({
  meta,
  rerun,
  busy,
}: {
  meta?: Meta
  rerun: (id: string) => void
  busy: boolean
}) {
  const sessions = useSessions(),
    qs = useQueries({
      queries: (sessions.data ?? []).map((s) => ({
        ...sessionQuery(s.id),
        refetchInterval: 3000,
      })),
    })
  const [status, setStatus] = useState(''),
    [model, setModel] = useState('')
  const all = qs
    .flatMap((q) =>
      (q.data?.runs ?? []).map((r) => ({ ...r, sid: q.data!.id })),
    )
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
  const entries = all.filter(
    (r) => (!status || r.status === status) && (!model || r.model === model),
  )
  const error = sessions.error || qs.find((q) => q.error)?.error
  return (
    <main className="history panel">
      <div className="heading">
        <h1>运行历史</h1>
        <span>{all.length} 条运行</span>
      </div>
      <div className="filters">
        <label>
          状态{' '}
          <select
            aria-label="状态"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
          >
            <option value="">全部状态</option>
            {Object.entries(labels).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <label>
          模型{' '}
          <select
            aria-label="筛选模型"
            value={model}
            onChange={(e) => setModel(e.target.value)}
          >
            <option value="">全部模型</option>
            {[
              ...new Set([
                ...Object.keys(meta?.models ?? {}),
                ...all.map((r) => r.model),
              ]),
            ].map((m) => (
              <option key={m}>{m}</option>
            ))}
          </select>
        </label>
      </div>
      {error && <p role="alert">{error.message}</p>}
      {sessions.isPending || qs.some((q) => q.isPending) ? (
        <p>加载运行记录…</p>
      ) : entries.length === 0 ? (
        <p>没有符合条件的运行</p>
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                {['问题', '数据集', '状态', '模型', '创建时间（UTC）', '操作'].map(
                  (v) => (
                    <th key={v}>{v}</th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {entries.map((r) => (
                <tr key={r.id}>
                  <td>
                    <Link to={'/s/' + r.sid + '?run=' + r.id}>
                      {r.question}
                    </Link>
                  </td>
                  <td>{r.dataset === "v2" ? "v2 多表" : "v1 单表"}</td>
                  <td>{labels[r.status]}</td>
                  <td>{r.model}</td>
                  <td>{r.created_at}</td>
                  <td>
                    <button
                      className="text"
                      disabled={busy || !meta?.models[r.model]?.configured}
                      onClick={() => rerun(r.id)}
                    >
                      相同问题重跑
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </main>
  )
}
