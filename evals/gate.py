"""独立回归门禁，阈值单位为百分点。"""
import argparse
import json
from pathlib import Path
from evals.report import gate_metrics


def compare(baseline, candidate, threshold_pp=3):
    failures = []
    candidates = {(g['model'], g['config']): g for g in candidate['groups']}
    for base in baseline['groups']:
        key = base['model'], base['config']
        if key not in candidates:
            failures.append(f'{key}: candidate 缺少该模型配置')
            continue
        before, after = gate_metrics(base), gate_metrics(candidates[key])
        for metric, value in before.items():
            if value is None:
                continue
            if after[metric] is None:
                failures.append(f'{key} {metric}: candidate 无样本')
                continue
            worse = (after[metric] - value) if metric == 'false_clarify_rate' else (value - after[metric])
            if worse * 100 > threshold_pp + 1e-10:
                failures.append(f'{key} {metric}: 恶化 {worse * 100:.2f}pp')
    return failures


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('--baseline', required=True)
    p.add_argument('--candidate', required=True)
    p.add_argument('--threshold-pp', type=float, default=3)
    args = p.parse_args(argv)
    if args.threshold_pp < 0:
        p.error('threshold-pp 不能为负数')
    failures = compare(json.loads(Path(args.baseline).read_text()), json.loads(Path(args.candidate).read_text()), args.threshold_pp)
    print('\n'.join(failures) if failures else 'PASS')
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())
