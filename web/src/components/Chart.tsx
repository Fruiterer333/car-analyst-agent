import { lazy, Suspense, useState } from 'react'
import type { Step } from '../api'
import type { Spec } from './Interactive'
const Interactive = lazy(() => import('./Interactive'))

export function Chart({ step, rid }: { step: Step; rid: string }) {
  const [interactive, set] = useState(false),
    [failed, setFailed] = useState(false)
  const spec = step.args.chart_spec as Spec | undefined
  let file = ''
  try {
    file = JSON.parse(step.summary).chart_path.split('/').pop()
  } catch {
    /* 旧日志可能被截断 */
  }
  if (!spec || !step.args.result_ref) return null
  return (
    <section className="chartbox">
      <div className="heading">
        <h3>{spec.title}</h3>
        <div className="seg">
          {['原始 PNG', '交互图'].map((v, i) => (
            <button
              key={v}
              aria-pressed={interactive === !!i}
              onClick={() => set(!!i)}
            >
              {v}
            </button>
          ))}
        </div>
      </div>
      {interactive ? (
        <Suspense fallback={<p>加载交互图…</p>}>
          <Interactive
            rid={rid}
            refId={String(step.args.result_ref)}
            spec={spec}
          />
        </Suspense>
      ) : file && !failed ? (
        <img
          alt={spec.title + '原始 PNG'}
          src={`/api/runs/${rid}/charts/${encodeURIComponent(file)}`}
          onError={() => setFailed(true)}
        />
      ) : (
        <p>原始图片不可用</p>
      )}
    </section>
  )
}
