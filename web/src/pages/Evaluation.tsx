import { useState, useRef, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api'
import {
  allRecords,
  Archive,
  AblationMetric,
  majorityAccuracy,
  Detail,
  Group,
  pct,
  rate,
  repeatRates,
  Scored,
  Summary,
} from '../api/evaluation'

const colors = [
  '#6255ae',
  '#d08a44',
  '#32877c',
  '#94709d',
  '#5882ac',
  '#9a965a',
]
function FailurePie({ rows }: { rows: Scored[] }) {
  const buckets = new Map<string, number>([['基础设施失败', 0]])
  for (const { failure_bucket: key } of rows) {
    if (!key) continue
    buckets.set(key, (buckets.get(key) || 0) + 1)
  }
  const total = [...buckets.values()].reduce((a, b) => a + b, 0)
  let end = 0
  const stops = [...buckets].map(([, n], i) => {
    const start = end
    end += total ? (360 * n) / total : 0
    return colors[i % colors.length] + ' ' + start + 'deg ' + end + 'deg'
  })
  return (
    <div className="pie-layout">
      {total > 0 ? (
        <div
          role="img"
          aria-label="失败分类饼图"
          className="pie"
          style={{ background: 'conic-gradient(' + stops.join(',') + ')' }}
        />
      ) : (
        <p>暂无失败记录</p>
      )}
      <ul>
        {[...buckets].map(([k, n], i) => (
          <li key={k}>
            <i style={{ background: colors[i % colors.length] }} />
            {k}　{n} 次
          </li>
        ))}
      </ul>
    </div>
  )
}
function Histogram({ rows }: { rows: Scored[] }) {
  const bins = [0, 5, 10, 20, 40, 60],
    counts = bins.map(
      (v, i) =>
        rows.filter(
          (r) => r.latency_s >= v && r.latency_s < (bins[i + 1] ?? Infinity),
        ).length,
    )
  return (
    <div className="hist">
      {bins.map((v, i) => (
        <div key={v}>
          <small>{counts[i]}</small>
          <b
            style={{ height: (80 * counts[i]) / Math.max(1, ...counts) + 'px' }}
          />
          <small>{bins[i + 1] ? v + '–' + bins[i + 1] : v + '+'} 秒</small>
        </div>
      ))}
    </div>
  )
}
const metricNames: Record<AblationMetric, string> = {
  L1: 'L1 准确率',
  L2: 'L2 准确率',
  clarify_recall: '澄清召回率',
  false_clarify_rate: '误澄清率',
  syn_consistency: 'SYN 口径一致率',
}
function pp(value: number | null | undefined) {
  return value == null
    ? '无样本'
    : (value >= 0 ? '+' : '') + value.toFixed(2) + 'pp'
}

function AblationTable({ s, group }: { s: Summary; group: Group }) {
  const matches = (entry: { model: string; config: string }) =>
    entry.model === group.model && entry.config === group.config
  const delta = s.ablations?.find(matches)
  const reference = group.config === 'full'
  const categories = s.main_table.filter(matches)
  if (!s.ablations?.some((a) => a.model === group.model)) return null
  return (
    <section className="module">
      <h2>消融差值 · {group.config}</h2>
      <table aria-label="消融差值">
        <thead>
          <tr>
            <th>指标</th>
            <th>多数口径</th>
            <th>逐次平均</th>
            <th>相对 full（百分点）</th>
          </tr>
        </thead>
        <tbody>
          {(Object.keys(metricNames) as AblationMetric[]).map((metric) => {
            const score =
              metric === 'L1' || metric === 'L2'
                ? categories.find((c) => c.category === metric)
                : metric === 'syn_consistency'
                  ? group.syn_consistency
                  : {
                      majority: group.majority[metric],
                      per_run: group.per_run[metric],
                    }
            return (
              <tr key={metric}>
                <th scope="row">{metricNames[metric]}</th>
                <td>{pct(score?.majority ?? null)}</td>
                <td>{pct(score?.per_run ?? null)}</td>
                <td>{reference ? '参照配置' : pp(delta?.delta_pp[metric])}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </section>
  )
}
function Breakdown({
  s,
  group,
  records,
}: {
  s: Summary
  group: Group
  records: Scored[]
}) {
  const rows = records.filter(
    (r) => r.model === group.model && r.config_name === group.config,
  )
  const groups = s.groups.filter((g) => g.model === group.model)
  const configRows = (key: string) =>
    records.filter((r) => r.model === group.model && r.config_name === key)
  const base = majorityAccuracy(configRows('full'))
  const cost = group.cost.cached_total ?? group.cost.cached
  return (
    <>
      <div className="kpis">
        {[
          [
            '总体准确率',
            pct(majorityAccuracy(rows)),
            '前端计算·多数口径',
            '逐次平均 ' + pct(rate(rows)),
          ],
          [
            '任务完成率',
            pct(group.majority.completion_rate),
            '多数口径',
            '逐次平均 ' + pct(group.per_run.completion_rate),
          ],
          [
            '平均耗时',
            group.mean_latency_s == null
              ? '无样本'
              : group.mean_latency_s.toFixed(3) + ' 秒',
            '每次运行',
          ],
          [
            'Agent费用估算',
            cost == null
              ? '无价格'
              : cost.toLocaleString('zh-CN', {
                  minimumSignificantDigits: 2,
                  maximumSignificantDigits: 4,
                }) +
                ' ' +
                group.cost.currency,
            '仅Agent已记录token · 不含Judge与未知usage预留',
          ],
        ].map(([k, v, source, auxiliary]) => (
          <section className="module" key={k}>
            <small>{k}</small>
            <strong
              title={
                k === 'Agent费用估算' && cost != null
                  ? cost + ' ' + group.cost.currency
                  : undefined
              }
            >
              {v}
            </strong>
            <small>{source}</small>
            {auxiliary && <small>{auxiliary}</small>}
          </section>
        ))}
      </div>
      <div className="pair">
        <section className="module">
          <h2>各类别准确率</h2>
          <small>
            多数口径 · {group.model} / {group.config}
          </small>
          {s.main_table
            .filter((x) => x.model === group.model && x.config === group.config)
            .map((x) => (
              <div key={x.category}>
                <div className="bargroup">
                  <span>{x.category}</span>
                  <div>
                    <i style={{ width: (x.majority ?? 0) * 100 + '%' }} />
                  </div>
                  <strong>{pct(x.majority)}</strong>
                </div>
                <small>逐次平均 {pct(x.per_run)}</small>
              </div>
            ))}
        </section>
        <section className="module">
          <h2>配置消融对比</h2>
          <small>总体准确率 · 前端计算·多数口径</small>
          {groups.map((g) => {
            const configRecords = configRows(g.config)
            const rates = repeatRates(configRecords)
            const majority = majorityAccuracy(configRecords)
            return (
              <div key={g.config}>
                <div className="bargroup">
                  <span>{g.config}</span>
                  <div>
                    <i style={{ width: (majority ?? 0) * 100 + '%' }} />
                  </div>
                  <strong>{pct(majority)}</strong>
                </div>
                <small>
                  逐次平均 {pct(rate(configRecords))} · 各次重复范围{' '}
                  {rates.length
                    ? pct(Math.min(...rates)) + ' 至 ' + pct(Math.max(...rates))
                    : '无样本'}
                </small>
                <small className="delta-overall">
                  {g.config === 'full'
                    ? '参照配置'
                    : base === null
                      ? '缺少 full 参照'
                      : '总体多数准确率相对 full ' +
                        pp(majority === null ? null : (majority - base) * 100)}
                </small>
              </div>
            )
          })}
        </section>
        <section className="module">
          <h2>失败分类</h2>
          <small>每次失败只计一次。旧记录按归档异常类名推断网络故障。</small>
          <FailurePie rows={rows} />
        </section>
        <section className="module">
          <h2>耗时分布</h2>
          <small>前端计算 · 秒 / 运行次数</small>
          {rows.length ? <Histogram rows={rows} /> : <p>暂无耗时样本</p>}
        </section>
      </div>
      <AblationTable s={s} group={group} />
    </>
  )
}
function RecordDetail({
  name,
  id,
  close,
}: {
  name: string
  id: string
  close: () => void
}) {
  const q = useQuery({
    queryKey: ['eval-detail', name, id],
    queryFn: () => api<Detail>(`/eval/${name}/records/${id}`),
  })
  const panel = useRef<HTMLElement>(null)
  useEffect(() => {
    panel.current?.scrollIntoView({ block: 'start' })
  }, [id])
  const d = q.data
  return (
    <section ref={panel} className="module detail" aria-label="错题详情">
      <div className="heading">
        <h2>错题详情</h2>
        <button onClick={close}>关闭详情</button>
      </div>
      {q.error ? (
        <p role="alert">{q.error.message}</p>
      ) : !d ? (
        <p>加载详情…</p>
      ) : (
        <>
          <p className="note">
            RunRecord 仅保存回答与工具日志，未保存完整执行状态。
          </p>
          <h3>题面</h3>
          <p>{d.task?.question || '归档中缺少题面'}</p>
          <h3>Gold 摘要</h3>
          <pre>{JSON.stringify(d.task?.gold ?? null, null, 2)}</pre>
          <h3>回答</h3>
          <p>{d.record.final.conclusion || '没有结论文本'}</p>
          <h4>key_numbers</h4>
          <pre>{JSON.stringify(d.record.final.key_numbers, null, 2)}</pre>
          <h3>判分与约束检查</h3>
          <pre>{JSON.stringify(d.record.scores, null, 2)}</pre>
          <h3>工具调用时间线</h3>
          {d.tool_calls.length ? (
            <ol className="steps">
              {d.tool_calls.map((c, i) => (
                <li key={i}>
                  <b>{c.tool}</b> · {c.ok ? '成功' : '失败'} ·{' '}
                  {c.elapsed_s.toFixed(2)} 秒
                  <details>
                    <summary>参数</summary>
                    <pre>{JSON.stringify(c.args, null, 2)}</pre>
                  </details>
                </li>
              ))}
            </ol>
          ) : (
            <p>无归档工具日志</p>
          )}
        </>
      )}
    </section>
  )
}
function errorLabel(r: Scored) {
  if (!r.error_category_present) return r.failure_bucket || '旧记录未分类'
  return r.error_category || '未记录'
}
function WrongList({ rows, name }: { rows: Scored[]; name: string }) {
  const [category, cat] = useState(''),
    [failure, setFailure] = useState(''),
    [error, setError] = useState(''),
    [id, setId] = useState(''),
    [page, setPage] = useState(1)
  const filtered = rows.filter(
    (r) =>
      (!category || r.category === category) &&
      (!failure || (r.failure_type || '未分类') === failure) &&
      (!error || errorLabel(r) === error),
  )
  return (
    <>
      <section className="module">
        <h2>错题列表</h2>
        <div className="filters">
          {(
            [
              ['类别', category, cat, rows.map((r) => r.category)],
              [
                '失败类型',
                failure,
                setFailure,
                rows.map((r) => r.failure_type || '未分类'),
              ],
              ['错误类别', error, setError, rows.map(errorLabel)],
            ] as const
          ).map(([label, current, set, options]) => (
            <label key={label}>
              {label}
              <select
                aria-label={label}
                value={current}
                onChange={(e) => {
                  set(e.target.value)
                  setPage(1)
                  setId('')
                }}
              >
                <option value="">全部</option>
                {[...new Set(options)].sort().map((o) => (
                  <option key={o}>{o}</option>
                ))}
              </select>
            </label>
          ))}
        </div>
        {filtered.length ? (
          <>
            <table>
              <thead>
                <tr>
                  <th>题号</th>
                  <th>类别</th>
                  <th>失败分类</th>
                  <th>耗时</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {filtered.slice((page - 1) * 12, page * 12).map((r) => (
                  <tr key={r.run_id}>
                    <td>{r.task_id}</td>
                    <td>{r.category}</td>
                    <td>{r.failure_bucket}</td>
                    <td>{r.latency_s.toFixed(2)} 秒</td>
                    <td>
                      <button className="text" onClick={() => setId(r.run_id)}>
                        查看详情
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="pager">
              <button disabled={page === 1} onClick={() => setPage(page - 1)}>
                上一页
              </button>{' '}
              {page} / {Math.ceil(filtered.length / 12)}{' '}
              <button
                disabled={page * 12 >= filtered.length}
                onClick={() => setPage(page + 1)}
              >
                下一页
              </button>
            </div>
          </>
        ) : (
          <p>没有匹配的错题</p>
        )}
      </section>
      {id && <RecordDetail name={name} id={id} close={() => setId('')} />}
    </>
  )
}
function Dashboard({ name }: { name: string }) {
  const s = useQuery({
    queryKey: ['eval-summary', name],
    queryFn: () => api<Summary>('/eval/' + name + '/summary'),
  })
  const records = useQuery({
    queryKey: ['eval-records', name],
    queryFn: () => allRecords(name),
  })
  const [selected, setIdx] = useState<number | null>(null)
  if (s.error || records.error)
    return <p role="alert">{(s.error || records.error)?.message}</p>
  if (!s.data || !records.data) return <p>加载报表与运行记录…</p>
  const idx =
    selected ??
    Math.max(
      0,
      s.data.groups.findIndex((g) => g.config === 'full'),
    )
  const group = s.data.groups[idx]
  if (!group) return <p>本次评测没有汇总数据</p>
  return (
    <>
      <label>
        报表分组　
        <select
          aria-label="报表分组"
          value={idx}
          onChange={(e) => setIdx(Number(e.target.value))}
        >
          {s.data.groups.map((g, i) => (
            <option value={i} key={i}>
              {g.model} / {g.config}
            </option>
          ))}
        </select>
      </label>
      <Breakdown group={group} s={s.data} records={records.data} />
      <WrongList
        key={idx}
        name={name}
        rows={records.data.filter(
          (r) =>
            r.model === group.model &&
            r.config_name === group.config &&
            r.correct === false,
        )}
      />
    </>
  )
}
export default function Evaluation() {
  const q = useQuery({
    queryKey: ['eval-runs'],
    queryFn: () => api<Archive[]>('/eval/runs'),
  })
  const [chosen, set] = useState('')
  const name =
    chosen ||
    q.data?.find((r) => r.name === 'regress_v125_deepseek_full_judge_v3')?.name ||
    q.data?.find((r) => /^baseline(?:_|$)/.test(r.name) && r.ended_at)?.name ||
    q.data?.find((r) => r.name === 'prebaseline_1111')?.name ||
    q.data?.[0]?.name
  return (
    <main className="m3">
      <div className="heading">
        <h1>评测看板</h1>
        {name && (
          <label>
            评测运行　
            <select
              aria-label="评测运行"
              value={name}
              onChange={(e) => set(e.target.value)}
            >
              {q.data?.map((r) => (
                <option key={r.name}>{r.name}</option>
              ))}
            </select>
          </label>
        )}
      </div>
      {q.error ? (
        <p role="alert">{q.error.message}</p>
      ) : !q.data ? (
        <p>加载运行列表…</p>
      ) : !name ? (
        <p>暂无评测运行</p>
      ) : (
        <>
          {name === 'prebaseline_1111' && (
            <p className="note">预基线，仅供参考</p>
          )}
          {name === 'regress_v125_deepseek_full' && (
            <p className="note">v2 原始回归 · 旧 Judge。选型与消融请使用 judge_v3 派生视图。</p>
          )}
          {name === 'regress_v125_deepseek_full_judge_v3' && (
            <p className="note">v2 full · 26 条 L3 作答采用已归档的 qwen4-max v3 重评；Agent回答保持原样。</p>
          )}
          {name === 'b6_flash_ablation' && (
            <p className="note">v2 消融 · full 对照在 regress_v125_deepseek_full_judge_v3 中；本归档只有两组消融，不把它们当作 full。</p>
          )}
          <Dashboard name={name} key={name} />
        </>
      )}
    </main>
  )
}
