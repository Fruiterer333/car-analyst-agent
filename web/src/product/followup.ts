import type { RunRecord } from './api';

export function followupLines(run: RunRecord): { text: string; warning: boolean }[] {
  if (!run.contextRunId) return [];
  if (!run.followup && (run.status === 'queued' || run.status === 'running')) return [];
  return (['time', 'metric'] as const).map((item) => {
    const label = item === 'time' ? '时间' : '指标';
    const result = run.followup?.[item];
    let used = '';
    if (item === 'time' && run.followup?.time.used) {
      used = `${run.followup.time.used.start} 至 ${run.followup.time.used.end}`;
    } else if (item === 'metric' && run.followup?.metric.used) {
      used = run.metricLabels?.[run.followup.metric.used] || run.followup.metric.used;
    }
    if (item === 'metric' && result?.status === 'inherited' && !used) {
      used = run.contextSnapshot?.metric?.label || '';
    }
    switch (result?.status) {
      case 'inherited': return { text: `沿用${label} ${used}`, warning: false };
      case 'overridden': return { text: item === 'metric' ? `指标已改为 ${used || '本次指定指标'}` : `${label}已按本次问题改为${used}`, warning: false };
      case 'not_used': return { text: `未沿用${label}（与上一条分析不一致）`, warning: true };
      case 'absent': return { text: `上一条分析中${label}无法核实，未沿用`, warning: true };
      case 'pending': return { text: `${label}待澄清，尚未取数`, warning: false };
      default: return { text: `${label}沿用情况无法核实`, warning: true };
    }
  });
}
