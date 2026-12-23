import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { api, defaults, Job, labels, Options, Run, useRun } from '../api'
import { Timeline } from '../components/Timeline'
import { ClarifyCard, Failure } from '../components/AnswerCards'

const switches = {
  semantic_layer: '语义层',
  clarify: '澄清',
  self_check: '自校验',
} as const
const presets: Record<string, Options> = {
  full: defaults,
  no_semantic: { ...defaults, semantic_layer: false },
  no_clarify: { ...defaults, clarify: false },
  no_self_check: { ...defaults, self_check: false },
  all_off: {
    ...defaults,
    semantic_layer: false,
    clarify: false,
    self_check: false,
  },
}
function presetName(config: Options) {
  return (
    Object.keys(presets).find((name) =>
      (Object.keys(switches) as (keyof typeof switches)[]).every(
        (k) => config[k] === presets[name][k],
      ),
    ) ?? 'custom'
  )
}
function Column({
  run,
  other,
  replace,
}: {
  run: Run
  other?: Run
  replace: (id: string) => void
}) {
  const clarify = useMutation({
    mutationFn: (answer: string) =>
      api<Job>('/runs/' + run.id + '/clarify', { answer }),
    onSuccess: (j) => replace(j.run_id),
  })
  const state = run.result?.state,
    answer = state?.answer,
    peer = other?.result?.state.answer
  const changed = (flag: boolean | null | undefined) =>
    flag ? 'difference' : ''
  return (
    <>
      <div className="heading">
        <strong className={changed(other && run.status !== other.status)}>
          {labels[run.status]}
        </strong>
        <small>{run.model}</small>
      </div>
      {state?.clarification && (
        <ClarifyCard
          request={state.clarification}
          submit={(a) => clarify.mutate(a)}
          disabled={clarify.isPending}
        />
      )}
      {clarify.error && <p role="alert">{clarify.error.message}</p>}
      {['error', 'budget_exceeded'].includes(run.status) && (
        <Failure run={run} />
      )}
      {answer && (
        <>
          <h3>结论</h3>
          <p>{answer.conclusion}</p>
          <div className="numbers">
            {answer.key_numbers.map((k, i) => (
              <div
                key={i}
                className={changed(
                  peer &&
                    !peer.key_numbers.some(
                      (p) =>
                        p.name === k.name &&
                        p.unit === k.unit &&
                        p.value === k.value,
                    ),
                )}
              >
                <small>{k.name}</small>
                <b>
                  {k.value.toLocaleString()} <em>{k.unit}</em>
                </b>
              </div>
            ))}
          </div>
          <p>
            使用指标　
            {answer.metrics_used.length
              ? answer.metrics_used.map((m) => (
                  <span
                    key={m}
                    className={changed(peer && !peer.metrics_used.includes(m))}
                  >
                    {m}{' '}
                  </span>
                ))
              : '无'}
          </p>
        </>
      )}
      <p className="facts">
        <span
          className={changed(
            !!state &&
              !!other?.result &&
              state.steps.length !== other.result.state.steps.length,
          )}
        >
          步骤 {state?.steps.length ?? '—'}
        </span>
        　耗时 {run.latency_s?.toFixed(2) ?? '—'} 秒　tokens {run.tokens ?? '—'}
      </p>
      <Timeline run={run} />
    </>
  )
}
export default function Compare({
  model,
  seconds,
}: {
  model: string
  seconds: number
}) {
  const [question, setQuestion] = useState(''),
    [configs, setConfigs] = useState<Options[]>([
      { ...defaults, max_seconds: seconds },
      { ...defaults, max_seconds: seconds, semantic_layer: false },
    ])
  const [ids, setIds] = useState(['', ''])
  const [left, right] = [useRun(ids[0]), useRun(ids[1])]
  const start = useMutation({
    mutationFn: () =>
      api<{ run_ids: string[] }>('/compare', {
        question: question.trim(),
        model,
        configs,
      }),
    onSuccess: (d) => setIds(d.run_ids),
  })
  return (
    <main className="m3">
      <h1>配置对比</h1>
      <form
        className="querybar"
        onSubmit={(e) => {
          e.preventDefault()
          start.mutate()
        }}
      >
        <input
          aria-label="对比问题"
          placeholder="输入要对比的分析问题…"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
        />
        <button
          className="primary"
          disabled={!question.trim() || !model || start.isPending}
        >
          开始对比
        </button>
      </form>
      {start.error && <p role="alert">{start.error.message}</p>}
      <div className="pair">
        {[left, right].map((q, i) => (
          <section className="module" key={i}>
            <div className="heading">
              <h2>配置 {i ? 'B' : 'A'}</h2>
              <select
                aria-label={'预设配置 ' + (i ? 'B' : 'A')}
                value={presetName(configs[i])}
                onChange={(e) => {
                  const preset = presets[e.target.value]
                  setConfigs((old) =>
                    old.map((c, j) =>
                      j === i ? { ...preset, max_seconds: c.max_seconds } : c,
                    ),
                  )
                }}
              >
                {Object.keys(presets).map((key) => (
                  <option key={key}>{key}</option>
                ))}
                <option value="custom" disabled>
                  自定义
                </option>
              </select>
            </div>
            <fieldset>
              <legend>下一次运行配置</legend>
              {(Object.keys(switches) as (keyof typeof switches)[]).map((k) => (
                <label key={k}>
                  <input
                    type="checkbox"
                    checked={configs[i][k]}
                    onChange={(e) =>
                      setConfigs((old) =>
                        old.map((c, j) =>
                          i === j ? { ...c, [k]: e.target.checked } : c,
                        ),
                      )
                    }
                  />
                  {switches[k]}
                </label>
              ))}
              <label>
                最大耗时{' '}
                <input
                  aria-label={'配置 ' + (i ? 'B' : 'A') + ' 最大耗时'}
                  type="number"
                  min={1}
                  max={600}
                  value={configs[i].max_seconds}
                  onChange={(e) => {
                    const seconds = Math.min(
                      600,
                      Math.max(1, Math.round(Number(e.target.value) || 1)),
                    )
                    setConfigs((old) =>
                      old.map((c, j) =>
                        j === i ? { ...c, max_seconds: seconds } : c,
                      ),
                    )
                  }}
                />{' '}
                秒
              </label>
            </fieldset>
            {q.error ? (
              <p role="alert">{q.error.message}</p>
            ) : q.data ? (
              <>
                <small>
                  本次运行 ·{' '}
                  {Object.entries(switches)
                    .map(
                      ([k, v]) =>
                        v + (q.data.config[k as keyof Options] ? '开' : '关'),
                    )
                    .join(' / ')}
                </small>
                <Column
                  key={q.data.id}
                  run={q.data}
                  other={(i ? left : right).data}
                  replace={(id) =>
                    setIds((old) =>
                      old.map((x, j) => (i === j && x === q.data.id ? id : x)),
                    )
                  }
                />
              </>
            ) : (
              <p className="muted">{ids[i] ? '加载运行…' : '等待提交问题'}</p>
            )}
          </section>
        ))}
      </div>
    </main>
  )
}
