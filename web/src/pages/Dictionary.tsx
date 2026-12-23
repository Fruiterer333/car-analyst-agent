import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, Meta } from '../api'
interface Definition {
  name: string
  label: string
  synonyms: string[]
  notes: string
  sql: string
}
interface Dictionary {
  metrics: Definition[]
  dimensions: { name: string; label: string }[]
}
interface Week {
  week: string
  count: number
}
function Weekly({ meta }: { meta: Meta }) {
  const q = useQuery({
    queryKey: ['weekly'],
    queryFn: () => api<Week[]>('/data/weekly'),
  })
  if (!q.data) return <p>{q.error?.message || '加载周成交量…'}</p>
  if (!q.data.length) return <p>暂无成交数据</p>
  const start = Date.parse(q.data[0].week),
    span = q.data.length * 7 * 86400000,
    scale = (d: string) => ((Date.parse(d) - start) / span) * 1000
  const max = Math.max(1, ...q.data.map((w) => w.count))
  return (
    <>
      <p>
        {meta.data_min_date} 至 {meta.data_max_date} · 周峰值{' '}
        {max.toLocaleString()} 笔
      </p>
      <svg
        className="weeks"
        viewBox="0 0 1000 130"
        preserveAspectRatio="none"
        role="img"
        aria-label="按周成交量与稀疏区间"
      >
        {meta.sparse_periods.map((p) => (
          <rect
            className="sparse-band"
            key={p.start}
            x={scale(p.start)}
            y="0"
            width={scale(p.end) - scale(p.start) + (1000 * 86400000) / span}
            height="130"
            fill="#ffe2ad"
          >
            <title>
              {p.start} 至 {p.end}
            </title>
          </rect>
        ))}
        {q.data.map((w) => (
          <rect
            key={w.week}
            x={scale(w.week)}
            y={130 - (120 * w.count) / max}
            width={Math.max(1, 1000 / q.data.length - 2)}
            height={(120 * w.count) / max}
            fill="#6156af"
          >
            <title>
              {w.week} 当周 · {w.count} 笔
            </title>
          </rect>
        ))}
      </svg>
      <div className="heading">
        <small>{meta.data_min_date}</small>
        <small>{meta.data_max_date}</small>
      </div>
      <p className="note">稀疏区间 · 采集空缺，不代表市场变化</p>
    </>
  )
}
export default function DictionaryPage({ meta }: { meta?: Meta }) {
  const [term, setTerm] = useState(''),
    [chosen, setChosen] = useState('')
  const q = useQuery({
    queryKey: ['metrics'],
    queryFn: () => api<Dictionary>('/metrics'),
  })
  const dim = chosen || q.data?.dimensions[0]?.name || ''
  const values = useQuery({
    queryKey: ['dimension', dim],
    enabled: !!dim,
    queryFn: () =>
      api<{
        source: string
        values: { value: string; label: string | null }[]
      }>('/data/dimensions/' + dim),
  })
  const filtered = q.data?.metrics.filter((m) =>
    [m.name, m.label, ...m.synonyms, m.sql, m.notes]
      .join(' ')
      .toLowerCase()
      .includes(term.trim().toLowerCase()),
  )
  return (
    <main className="m3">
      <h1>指标字典与数据概览</h1>
      <section className="module">
        <h2>数据覆盖 · 每周成交量</h2>
        {meta ? <Weekly meta={meta} /> : <p>等待数据覆盖信息</p>}
      </section>
      <section className="module">
        <div className="heading">
          <h2>指标口径</h2>
          <input
            aria-label="搜索指标"
            placeholder="搜索指标、同义词或 SQL"
            value={term}
            onChange={(e) => setTerm(e.target.value)}
          />
        </div>
        {q.error ? (
          <p role="alert">{q.error.message}</p>
        ) : !filtered ? (
          <p>加载指标…</p>
        ) : !filtered.length ? (
          <p>没有匹配指标</p>
        ) : (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  {['指标', '同义词', 'SQL 口径', '说明'].map((v) => (
                    <th key={v}>{v}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {filtered.map((m) => (
                  <tr key={m.name}>
                    <td>
                      <strong>{m.label}</strong>
                      <br />
                      <code>{m.name}</code>
                    </td>
                    <td>{m.synonyms.join('、')}</td>
                    <td>
                      <code>{m.sql}</code>
                    </td>
                    <td>{m.notes}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <section className="module">
        <div className="heading">
          <h2>维度取值</h2>
          <select
            aria-label="维度"
            value={dim}
            onChange={(e) => setChosen(e.target.value)}
          >
            {q.data?.dimensions.map((d) => (
              <option key={d.name} value={d.name}>
                {d.label} · {d.name}
              </option>
            ))}
          </select>
        </div>
        {!dim ? (
          <p>暂无维度</p>
        ) : values.error ? (
          <p>{values.error.message}</p>
        ) : !values.data ? (
          <p>加载取值…</p>
        ) : (
          <>
            <small>
              {values.data.source === 'semantic'
                ? '语义层定义'
                : '只读 DISTINCT · 最多 50 项'}
            </small>
            <p className="chips">
              {values.data.values.map((v) => (
                <span key={v.value}>
                  {v.value}
                  {v.label ? ' · ' + v.label : ''}
                </span>
              ))}
              {!values.data.values.length && '没有非空取值'}
            </p>
          </>
        )}
      </section>
    </main>
  )
}
