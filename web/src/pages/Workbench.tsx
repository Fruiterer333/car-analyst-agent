import { useState, useLayoutEffect, useRef, useCallback } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Button, Input } from 'antd'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import {
  active,
  Entry,
  labels,
  Meta,
  sessionQuery,
  useRun,
  useSessions,
} from '../api'
import { ClarifyCard, Conclusion, Failure } from '../components/AnswerCards'
import { Timeline } from '../components/Timeline'
import { Chart } from '../components/Chart'

function Turn({
  entry,
  answered,
  chosen,
  meta,
  onPick,
  onClarify,
  busy,
}: {
  entry: Entry
  answered: boolean
  chosen: boolean
  meta?: Meta
  onPick: () => void
  onClarify: (id: string, text: string) => void
  busy: boolean
}) {
  const q = useRun(entry.id),
    run = q.data
  const state = run?.result?.state
  return (
    <article className="turn" data-selected={chosen}>
      <div className="turnhead">
        <button className="text" aria-pressed={chosen} onClick={onPick}>
          {chosen ? '当前执行记录' : '查看执行记录'}
        </button>
        <small>
          {entry.model} · {labels[run?.status ?? entry.status]}
        </small>
      </div>
      <p className="bubble">{run?.clarification_answer || entry.question}</p>
      {q.error && <p role="alert">{q.error.message}</p>}
      {(!run || active(run.status)) && !q.error && (
        <p className="muted">正在分析…</p>
      )}
      {state?.clarification && (
        <ClarifyCard
          request={state.clarification}
          disabled={answered || busy}
          submit={(a) => onClarify(entry.id, a)}
        />
      )}
      {run && (run.status === 'error' || run.status === 'budget_exceeded') && (
        <Failure run={run} />
      )}
      {run?.status === 'answered' && state?.answer && (
        <Conclusion
          answer={state.answer}
          run={run}
          currency={meta?.models[run.model]?.currency}
        />
      )}
      {state?.steps
        .filter((s) => s.ok && s.tool === 'make_chart')
        .map((s) => (
          <Chart key={s.index} step={s} rid={entry.id} />
        ))}
    </article>
  )
}
export interface Actions {
  busy: boolean
  send: (question: string, sid?: string) => void
  clarify: (id: string, answer: string) => void
}
const suggestions = [
  '最近卖得好的车有哪些？',
  '最近 30 天成交量前五的车型',
  '演示错误场景',
]
type WorkbenchProps = { meta?: Meta; actions: Actions; canSend: boolean }
export function Workbench(props: WorkbenchProps) {
  const { sid } = useParams()
  return <Conversation key={sid} {...props} />
}
function Conversation({ meta, actions, canSend }: WorkbenchProps) {
  const { sid = '' } = useParams(),
    [params, setParams] = useSearchParams(),
    [text, setText] = useState('')
  const sessions = useSessions(),
    session = useQuery({ ...sessionQuery(sid), enabled: !!sid })
  const runs = session.data?.runs ?? [],
    target = params.get('run') || runs.at(-1)?.id || ''
  const selected = useRun(target)
  const dialog = useRef<HTMLDivElement>(null)
  const following = useRef(true)
  const lastTop = useRef(0)
  const [unread, setUnread] = useState(false)
  const reveal = useCallback(() => {
    const pane = dialog.current
    const turn = pane?.querySelector('.turn[data-selected="true"]')
    if (!pane || !turn) return
    if (!following.current) {
      setUnread(true)
      return
    }
    // Scroll only the conversation pane, keeping the question above its new card.
    pane.scrollTop +=
      turn.getBoundingClientRect().top - pane.getBoundingClientRect().top - 12
    lastTop.current = pane.scrollTop
    setUnread(false)
  }, [])
  useLayoutEffect(reveal, [reveal, target, selected.data?.status, runs.length])
  function trackScroll() {
    const pane = dialog.current
    if (!pane) return
    const distance = pane.scrollHeight - pane.clientHeight - pane.scrollTop
    if (distance <= 120) {
      following.current = true
      setUnread(false)
    } else if (pane.scrollTop < lastTop.current) {
      following.current = false
    }
    lastTop.current = pane.scrollTop
  }
  return (
    <main className="workspace">
      <aside className="panel sessions">
        <div className="paneltitle">
          <h2>会话</h2>
          <span>{sessions.data?.length ?? '—'}</span>
        </div>
        <div className="panelbody">
          <Link className="new" to="/">
            ＋ 新建会话
          </Link>
          {sessions.isPending && <p>正在加载…</p>}
          {sessions.error && <p role="alert">{sessions.error.message}</p>}
          {sessions.data?.length === 0 && <p className="muted">暂无会话</p>}
          {sessions.data?.map((s) => (
            <Link
              className={'session ' + (sid === s.id ? 'selected' : '')}
              key={s.id}
              to={'/s/' + s.id}
            >
              <b>{s.title}</b>
              <small>{s.created_at.slice(0, 10)}</small>
            </Link>
          ))}
        </div>
      </aside>
      <section className="panel conversation">
        <div className="paneltitle">
          <h2>分析工作台</h2>
          <span>{runs.length} 条运行</span>
        </div>
        <div className="dialog" ref={dialog} onScroll={trackScroll}>
          {sid && session.isPending ? (
            <p>正在加载会话…</p>
          ) : session.error ? (
            <p role="alert">{session.error.message}</p>
          ) : !runs.length ? (
            <div className="welcome">
              <div className="welcomeicon" aria-hidden>
                ▥
              </div>
              <h1>从一个问题开始分析</h1>
              <p>查询二手车成交数据，查看指标、图表和执行过程。</p>
              <div className="suggestions">
                {(meta?.fake ? suggestions : suggestions.slice(0, 2)).map(
                  (s, i) => (
                    <button key={s} onClick={() => setText(s)}>
                      <span>{['车型排名', '区间分析', '错误演示'][i]}</span>
                      {s}
                      <i>↗</i>
                    </button>
                  ),
                )}
              </div>
            </div>
          ) : (
            runs.map((r) => (
              <Turn
                key={r.id}
                entry={r}
                meta={meta}
                chosen={target === r.id}
                onPick={() => {
                  following.current = true
                  setParams({ run: r.id })
                }}
                answered={runs.some((x) => x.parent_run_id === r.id)}
                onClarify={actions.clarify}
                busy={actions.busy}
              />
            ))
          )}
        </div>
        {unread && (
          <button
            className="new-content"
            onClick={() => {
              following.current = true
              reveal()
            }}
          >
            有新内容 ↓
          </button>
        )}
        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault()
            if (text.trim() && canSend) {
              actions.send(text.trim(), sid || undefined)
              setText('')
            }
          }}
        >
          <Input
            aria-label="分析问题"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="输入你的分析问题…"
          />
          <Button
            type="primary"
            htmlType="submit"
            loading={actions.busy}
            disabled={!canSend || !text.trim()}
          >
            发送 ↑
          </Button>
        </form>
      </section>
      <Timeline key={target} run={selected.data} onContent={reveal} />
    </main>
  )
}
