import { useEffect, useRef } from 'react'
import { usePreview } from '../api'
import * as echarts from 'echarts/core'
import { BarChart, LineChart, ScatterChart } from 'echarts/charts'
import {
  GridComponent,
  TooltipComponent,
  LegendComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
echarts.use([
  BarChart,
  LineChart,
  ScatterChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  CanvasRenderer,
])
export interface Spec {
  title: string
  x: string
  y: string
  type: 'bar' | 'line' | 'scatter'
  series: string | null
}
export default function Interactive({
  rid,
  refId,
  spec,
}: {
  rid: string
  refId: string
  spec: Spec
}) {
  const preview = usePreview(rid, refId, 500),
    host = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!host.current || !preview.data?.rows.length) return
    const ch = echarts.init(host.current),
      rows = preview.data.rows
    const names = spec.series
      ? [...new Set(rows.map((r) => String(r[spec.series!])))]
      : [spec.y]
    const categories = [...new Set(rows.map((r) => String(r[spec.x])))]
    const numeric =
      spec.type === 'scatter' &&
      rows.every((r) => typeof r[spec.x] === 'number')
    ch.setOption({
      color: ['#6558c9', '#318678', '#b46e43'],
      tooltip: { trigger: 'item', renderMode: 'richText' },
      legend: { show: !!spec.series },
      grid: { left: 55, right: 14, top: 28, bottom: 38 },
      xAxis: numeric
        ? { type: 'value' }
        : { type: 'category', data: categories },
      yAxis: { type: 'value', splitLine: { lineStyle: { color: '#e9ebf2' } } },
      series: names.map((name) => ({
        name,
        type: spec.type,
        barMaxWidth: 45,
        data: rows
          .filter((r) => !spec.series || String(r[spec.series]) === name)
          .map((r) => [numeric ? r[spec.x] : String(r[spec.x]), r[spec.y]]),
      })),
    })
    const observer = new ResizeObserver(() => ch.resize())
    observer.observe(host.current)
    return () => {
      observer.disconnect()
      ch.dispose()
    }
  }, [preview.data, spec])
  if (preview.isPending) return <p>正在加载图表…</p>
  if (preview.error) return <p role="alert">{preview.error.message}</p>
  if (!preview.data.rows.length) return <p>没有可绘制的数据</p>
  return (
    <div
      className="chart"
      ref={host}
      role="img"
      aria-label={spec.title + '交互图'}
    />
  )
}
