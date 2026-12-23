import { useEffect, useState } from 'react'
import { active, labels, Run, Step, usePreview } from '../api'
import { useRunEvents } from '../hooks/useRunEvents'

function PreviewTable({ rid, refId }: { rid: string; refId: string }) {
  const q = usePreview(rid, refId)
  if (!q.data) return <p>{q.error?.message || '读取数据中…'}</p>
  if (!q.data.rows.length) return <p>查询结果为空</p>
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            {q.data.columns.map((c) => (
              <th key={c}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {q.data.rows.map((r, i) => (
            <tr key={i}>
              {q.data.columns.map((c) => (
                <td key={c}>
                  {typeof r[c] === 'object'
                    ? JSON.stringify(r[c])
                    : String(r[c] ?? '—')}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
const sqlToken =
  /(\b(?:SELECT|WITH|FROM|AS|WHERE|BETWEEN|AND|IS|NOT|NULL|GROUP|BY|ORDER|DESC|LIMIT|COUNT|AVG)\b|'[^']*')/gi
function StepDetails({ step, rid }: { step: Step; rid: string }) {
  const [open, set] = useState(false)
  const sql = step.args.sql
  return (
    <li>
      <b>{step.tool}</b>
      <span className={'outcome ' + (!step.ok ? 'bad' : '')}>
        {step.ok ? '成功' : '失败'}
      </span>
      <small>
        {step.phase} · {step.elapsed_s.toFixed(2)} 秒
      </small>
      {typeof sql === 'string' ? (
        <pre className="sql">
          {sql
            .split(sqlToken)
            .map((part, i) => (i % 2 ? <strong key={i}>{part}</strong> : part))}
        </pre>
      ) : (
        <details>
          <summary>参数</summary>
          <pre>{JSON.stringify(step.args, null, 2)}</pre>
        </details>
      )}
      {step.result_ref && (
        <>
          <button
            className="text"
            aria-expanded={open}
            onClick={() => set(!open)}
          >
            {open ? '收起预览' : '数据预览（50 行）'}
          </button>
          {open && <PreviewTable rid={rid} refId={step.result_ref} />}
        </>
      )}
    </li>
  )
}
export function Timeline({
  run,
  onContent,
}: {
  run?: Run
  onContent?: () => void
}) {
  const live = useRunEvents(run?.id || '', active(run?.status))
  useEffect(() => {
    if (live.events.length) onContent?.()
  }, [live.events.length, onContent])
  const state = run?.result?.state
  const budget = state?.budget
  return (
    <aside className="panel timeline">
      <div className="paneltitle">
        <h2>执行时间线</h2>
        <span className="signal">
          {live.reconnecting
            ? '正在重连'
            : active(run?.status)
              ? '● 实时'
              : run
                ? labels[run.status]
                : '待运行'}
        </span>
      </div>
      <div className="panelbody">
        {!run ? (
          <p className="muted">
            发送问题后，可在这里查看工具调用、SQL 和数据预览。
          </p>
        ) : (
          <>
            {state?.plan.length ? (
              <section>
                <h4>执行计划</h4>
                <ol>
                  {state.plan.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ol>
              </section>
            ) : null}
            {active(run.status) && (
              <>
                <p>{live.status ? labels[live.status] : '连接事件流…'}</p>
                <ul className="steps" aria-live="polite">
                  {live.events.map((e) => (
                    <li key={e.seq}>
                      {e.message || (
                        <>
                          <b>{e.tool}</b>
                          <small>
                            {e.phase || '阶段待确认'} ·{' '}
                            {e.elapsed_s?.toFixed(2)} 秒 ·{' '}
                            {e.ok ? '成功' : '失败'}
                          </small>
                        </>
                      )}
                    </li>
                  ))}
                </ul>
              </>
            )}
            {state && (
              <ul className="steps">
                {state.steps.map((s) => (
                  <StepDetails key={s.index} step={s} rid={run.id} />
                ))}
              </ul>
            )}
            {state && (
              <section>
                <h4>自校验</h4>
                <b>
                  {state.check
                    ? state.check.passed
                      ? '通过'
                      : '发现问题'
                    : run.config.self_check
                      ? '未执行'
                      : '已关闭'}
                </b>
                {state.check?.issues.map((i, n) => (
                  <p className="note" key={n}>
                    {i.severity} · {i.message}
                  </p>
                ))}
              </section>
            )}
            <section className="budget">
              <h4>运行预算</h4>
              {[
                [
                  '执行工具调用',
                  (state?.steps ?? live.events).filter(
                    (e) => e.phase === 'execute',
                  ).length,
                  15,
                ],
                ['LLM 调用', budget?.llm_calls, 20],
                [
                  '耗时（秒）',
                  budget ? Math.round(budget.elapsed_s) : undefined,
                  run.config.max_seconds,
                ],
              ].map(([label, n, max]) => (
                <div key={label}>
                  <div>
                    {label}
                    <span>
                      {n ?? '—'} / {max}
                    </span>
                  </div>
                  <progress
                    aria-label={String(label)}
                    value={Number(n || 0)}
                    max={Number(max)}
                  />
                </div>
              ))}
            </section>
          </>
        )}
      </div>
    </aside>
  )
}
