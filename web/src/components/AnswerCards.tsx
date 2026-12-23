import { useState } from 'react'
import { Button, Input } from 'antd'
import { Answer, Clarification, labels, Run } from '../api'

export function ClarifyCard({
  request,
  submit,
  disabled,
}: {
  request: Clarification
  submit: (answer: string) => void
  disabled: boolean
}) {
  const [text, setText] = useState('')
  return (
    <section className="clarify">
      <strong>需要澄清</strong>
      <p>{request.question}</p>
      <div className="choices">
        {request.options.map((o) => (
          <Button key={o} disabled={disabled} onClick={() => submit(o)}>
            {o}
          </Button>
        ))}
      </div>
      {!disabled && (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (text.trim()) submit(text.trim())
          }}
        >
          <Input
            aria-label="补充说明"
            placeholder="或输入其他说明…"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <Button htmlType="submit" disabled={!text.trim()}>
            提交说明
          </Button>
        </form>
      )}
    </section>
  )
}
export function Conclusion({
  answer,
  run,
  currency,
}: {
  answer: Answer
  run: Run
  currency?: string
}) {
  return (
    <section className="answer">
      <div className="heading">
        <h3>分析结论</h3>
        <span className="confidence">
          置信度 · {{ high: '高', medium: '中', low: '低' }[answer.confidence]}
        </span>
      </div>
      <p className="lead">{answer.conclusion}</p>
      <div className="numbers">
        {answer.key_numbers.map((k, i) => (
          <div key={i}>
            <small>{k.name}</small>
            <b>
              {k.value.toLocaleString()}{' '}
              <em>{k.unit === 'count' ? '笔' : k.unit}</em>
            </b>
          </div>
        ))}
      </div>
      {answer.caveats.map((c, i) => (
        <p className="note" key={i}>
          {c}
        </p>
      ))}
      <div className="facts">
        指标 {answer.metrics_used.join('、') || '—'} ·{' '}
        {answer.time_range_used || '未指定时间范围'}
        <br />
        {run.latency_s?.toFixed(2)} 秒 · LLM{' '}
        {run.result?.state.budget.llm_calls} 次 · {run.tokens} tokens · 估算{' '}
        {run.cost_estimate?.toLocaleString(undefined, {
          maximumFractionDigits: 7,
        }) ?? '—'}{' '}
        {currency}
      </div>
    </section>
  )
}
export function Failure({ run }: { run: Run }) {
  return (
    <section role="alert" className="failure">
      <strong>
        {labels[run.status]} · {run.status}
      </strong>
      <p>错误类别 · {run.error_category ?? '—'}</p>
      <p>最后一次异常：{run.error_type ?? '无记录'}</p>
      {run.error || run.result?.state.stop_reason || '运行未能完成'}
    </section>
  )
}
