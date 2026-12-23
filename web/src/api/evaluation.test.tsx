import { describe, expect, it } from 'vitest'
import { majorityAccuracy, rate, repeatRates, Scored } from './evaluation'
describe('评测聚合口径', () => {
  const sample = (repeat: number, correct: boolean | null) =>
    ({ repeat, correct }) as Scored
  it('Judge 无判分不进入分母，没有样本保留 null', () => {
    expect(rate([sample(1, null)])).toBeNull()
    expect(rate([sample(1, true), sample(1, false), sample(1, null)])).toBe(0.5)
  })
  it('按题投票，平票判错，排除全无判分题', () => {
    const rows = (task_id: string, scores: (boolean | null)[]) =>
      scores.map((correct, i) => ({ ...sample(i + 1, correct), task_id }))
    const scored = [
      ...rows('a', [true, null, false]),
      ...rows('b', [true, true, false]),
      ...rows('c', [null]),
    ]
    expect(majorityAccuracy(scored)).toBe(0.5)
    expect(rate(scored)).toBe(0.6)
    expect(majorityAccuracy(rows('a', [null]))).toBeNull()
  })
  it('保留各次重复准确率，忽略无判分轮次', () => {
    expect(
      repeatRates([
        sample(1, true),
        sample(1, false),
        sample(2, false),
        sample(3, null),
      ]),
    ).toEqual([0.5, 0])
  })
})
