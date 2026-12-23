import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ClarifyCard, Conclusion, Failure } from './AnswerCards'
import { Run } from '../api'
import { Timeline } from './Timeline'
afterEach(cleanup)
describe('工作台卡片', () => {
  it('提交选项与自由说明', () => {
    const submit = vi.fn()
    render(
      <ClarifyCard
        request={{
          ambiguity_type: 'time_range',
          question: '哪段时间？',
          options: ['30 天', '90 天'],
        }}
        disabled={false}
        submit={submit}
      />,
    )
    fireEvent.click(screen.getByText('30 天'))
    fireEvent.change(screen.getByLabelText('补充说明'), {
      target: { value: '  上季度  ' },
    })
    fireEvent.click(screen.getByText('提交说明'))
    expect(submit.mock.calls).toEqual([['30 天'], ['上季度']])
  })
  it('展示结论、数字、口径与置信度', () => {
    render(
      <Conclusion
        answer={{
          conclusion: '车型 A 成交量最高',
          confidence: 'medium',
          key_numbers: [
            {
              name: '车型 A',
              value: 123,
              unit: 'count',
              sample_size: null,
              result_ref: null,
            },
          ],
          caveats: ['覆盖稀疏'],
          metrics_used: ['deal_count'],
          time_range_used: '90 天',
          evidence: [],
        }}
        run={{ tokens: 15, cost_estimate: 0 } as Run}
      />,
    )
    for (const text of ['车型 A 成交量最高', '置信度 · 中', '覆盖稀疏', '123'])
      expect(screen.getByText(text)).toBeTruthy()
  })
  it('按序号去重后渲染工具时间线', () => {
    const connection = new EventTarget()
    const close = vi.fn()
    class Source {
      addEventListener = connection.addEventListener.bind(connection)
      close = close
    }
    vi.stubGlobal('EventSource', Source)
    try {
      const run = {
        id: 'live',
        status: 'running',
        config: { max_seconds: 120 },
      } as Run
      const view = render(
        <QueryClientProvider client={new QueryClient()}>
          <Timeline run={run} />
        </QueryClientProvider>,
      )
      act(() => {
        for (const seq of [1, 2, 1, 2, 3]) {
          connection.dispatchEvent(
            new MessageEvent('tool_call', {
              data: JSON.stringify({
                seq,
                tool: 'run_sql',
                phase: 'execute',
                ok: true,
                elapsed_s: 0.1,
              }),
            }),
          )
        }
      })
      expect(screen.getAllByText('run_sql')).toHaveLength(3)
      view.unmount()
      expect(close).toHaveBeenCalledOnce()
    } finally {
      vi.unstubAllGlobals()
    }
  })
  it('错误态显示原因与类别', () => {
    render(
      <Failure
        run={
          {
            status: 'budget_exceeded',
            error_category: 'budget',
            error_type: 'ConnectionError',
          } as Run
        }
      />,
    )
    expect(screen.getByRole('alert').textContent).toContain('budget')
    expect(screen.getByText('最后一次异常：ConnectionError')).toBeTruthy()
  })
})
