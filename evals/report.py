"""按模型、配置独立汇总，保留逐次指标和多数指标。"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import itertools
import json
from pathlib import Path
import yaml
from evals.schema import RunRecord, read_jsonl
from evals.judge import agreement
from evals.graders import candidates as scaled


def mean(values):
    return sum(values) / len(values) if values else None


def judge_failed(row):
    return 'judge_error' in (row['scores'].get('rubric') or {})


def correct(row):
    """L3 以 rubric.passed 为准；Judge 失败返回 None（不计入准确率分母，契约 6.4 v1.18）。"""
    rubric = row['scores'].get('rubric')
    if judge_failed(row):
        return None
    return rubric['passed'] if rubric is not None else row['scores']['correct']


def majority(values):
    return sum(values) > len(values) / 2


def vote(values):
    """多数投票时忽略 None（Judge 失败）；全部为 None 时该题不参与统计。"""
    known = [v for v in values if v is not None]
    return majority(known) if known else None


def indicators(rows, tasks):
    expected = [r for r in rows if not tasks[r['task_id']]['expect_clarify']]
    amb = [r for r in rows if tasks[r['task_id']]['category'] == 'AMB']
    wrong, right = [r for r in rows if r['correct'] is False], [r for r in rows if r['correct'] is True]
    return dict(completion_rate=mean([r['answered'] for r in expected]),
                clarify_recall=mean([r['clarified'] and r['correct'] for r in amb]),
                false_clarify_rate=mean([r['clarified'] for r in expected]),
                error_interception=mean([r['low'] for r in wrong]),
                false_interception=mean([r['low'] for r in right]))


def main_answer(row, gold):
    """主答案（契约 6.7）：key_numbers 中与 gold 误差最小的那个数（与判分相同，每个值同时尝试原值、×100、÷100，
    compare_abs 时取绝对值）。values 类型对每个 item 各取一个主答案。没有 key_numbers 返回 None。"""
    candidates = []
    for n in row['final']['key_numbers']:
        candidates += [abs(v) if gold.get('compare_abs') else v for v in scaled(n['value'])]
    if not candidates:
        return None
    targets = [gold['value']] if gold['type'] == 'value' else [i['value'] for i in gold['items']]
    targets = [abs(t) if gold.get('compare_abs') else t for t in targets]
    return [min(candidates, key=lambda v: abs(v - t)) for t in targets]


def close(x, y, tolerance):
    # 对称比较，任一方向相对误差超限都不算一致；两个零相等。
    return x == y or abs(x - y) <= tolerance * min(abs(x), abs(y))


def numeric_consistency(rows, tasks):
    groups = defaultdict(list)
    for row in rows:
        task = tasks[row['task_id']]
        if task['category'] == 'SYN':
            groups[(task['group_id'], row['repeat'])].append(row)
    results, unsupported = defaultdict(list), set()
    for (group, repeat), members in groups.items():
        golds = [tasks[r['task_id']]['gold'] for r in members]
        if any(g['type'] not in ('value', 'values') for g in golds):
            unsupported.add(group)   # 主答案只对数值类参考答案有定义
            continue
        expected = {t['task_id'] for t in tasks.values() if t['category'] == 'SYN' and t['group_id'] == group}
        ok = {r['task_id'] for r in members} == expected and len(expected) >= 2
        answers = []
        for row, gold in zip(members, golds):
            main = main_answer(row, gold) if row['status'] == 'answered' else None
            if main is None:
                ok = False   # 没有 key_numbers 或未作答的运行视为不一致
            answers.append(main)
        tolerance = min(g.get('tolerance', .01) for g in golds)
        for a, b in itertools.combinations([a for a in answers if a is not None], 2):
            if len(a) != len(b) or not all(close(x, y, tolerance) for x, y in zip(a, b)):
                ok = False
        results[group].append(ok)
    return dict(majority=mean([majority(v) for v in results.values()]),
                per_run=mean([v for values in results.values() for v in values]), groups=dict(results),
                unsupported_groups=sorted(unsupported))


def conversions(transform):
    """match_transform 中用到的换算方式（composite 为列表，逐个展开）。"""
    values = transform if isinstance(transform, list) else [transform]
    return sorted({t for t in values if t in ('x100', 'div100')})


def unit_conversions(rows):
    """正确判定中依赖 ×100 / ÷100 换算的运行（契约 6.4 v1.20），列出 task_id 便于抽查。"""
    right = [r for r in rows if correct(r) is True]
    hits = [r for r in right if conversions(r['scores'].get('match_transform'))]
    return dict(count=len(hits), correct_runs=len(right), rate=len(hits) / len(right) if right else None,
                by_transform={t: sum(t in conversions(r['scores'].get('match_transform')) for r in hits) for t in ('x100', 'div100')},
                task_ids=sorted({r['task_id'] for r in hits}),
                runs=[dict(task_id=r['task_id'], run_id=r['run_id'], match_transform=r['scores'].get('match_transform')) for r in hits])


def constraint_violations(rows, tasks):
    """每种约束分别统计：不满足的运行数 / 带该约束的运行数，不论答案对错（契约 6.7 v1.18）。"""
    counts = defaultdict(lambda: [0, 0])
    for row in rows:
        for constraint in tasks[row['task_id']]['constraints']:
            ok = row['scores']['constraints'].get(constraint)
            if ok is None:
                continue   # 评测失败、未做约束检查的运行
            counts[constraint][0] += not ok
            counts[constraint][1] += 1
    return {k: dict(violated=v, runs=n, rate=v / n) for k, (v, n) in sorted(counts.items())}


def money(value, currency):
    # 用定点小数显示，避免 5.4e-05 这类科学计数法。
    return '无价格' if value is None else (f'{value:.10f}'.rstrip('0').rstrip('.') or '0') + f' {currency}'


def costs(rows, price):
    inputs = sum(r['tokens']['input'] for r in rows)
    outputs = sum(r['tokens']['output'] for r in rows)
    hits = sum(min(r['tokens']['cache_hit'], r['tokens']['input']) for r in rows)
    ip, op = price.get('price_per_1m_input_tokens'), price.get('price_per_1m_output_tokens')
    cp = price.get('price_per_1m_cache_hit_input_tokens')
    normal = (inputs * ip + outputs * op) / 1e6 if ip is not None and op is not None else None
    cached = ((inputs - hits) * ip + hits * (ip if cp is None else cp) + outputs * op) / 1e6 if normal is not None else None
    # *_total 为本模型配置全部运行的合计，*_mean 为每次运行的平均金额（契约 6.7 报告平均金额）。
    return dict(currency=price.get('price_currency'), runs=len(rows), ordinary_total=normal, cached_total=cached,
                ordinary_mean=normal / len(rows) if normal is not None else None,
                cached_mean=cached / len(rows) if cached is not None else None,
                cache_fallback=cp is None, note='缓存单价为空，按普通输入价回退' if cp is None else '使用注册表缓存命中单价；不建模分时段优惠')


def judge_global_audit(records, tasks):
    audited_records = 0
    flagged_records, total_flags = Counter(), Counter()
    for row in records:
        if tasks[row['task_id']]['category'] != 'L3':
            continue
        violations = (row['scores'].get('rubric') or {}).get('global_violations')
        if violations is None:
            continue
        audited_records += 1
        checks = [violation['check'] for violation in violations]
        flagged_records.update(set(checks))
        total_flags.update(checks)
    return dict(audited_records=audited_records, **{
        check: dict(flagged_records=flagged_records[check], total_flags=total_flags[check])
        for check in ('numeric_consistency', 'unsupported_facts')
    })


def summarize(records, tasks, registry, labels=()):
    by_config = defaultdict(list)
    for row in records:
        by_config[(row['config']['model'], row['config_name'])].append(row)
    groups, table = [], []
    for (model, config), rows in sorted(by_config.items()):
        per_task = defaultdict(list)
        simple = []
        for r in rows:
            s = dict(task_id=r['task_id'], correct=correct(r), answered=r['status'] == 'answered',
                     clarified=r['clarified'], low=r['confidence'] == 'low')
            simple.append(s)
            per_task[r['task_id']].append(s)
        voted = [dict(task_id=tid, correct=vote([r['correct'] for r in rs]),
                      **{k: majority([r[k] for r in rs]) for k in ('answered', 'clarified', 'low')})
                 for tid, rs in per_task.items()]
        accuracies = {}
        for category in ('L1', 'L2', 'L3', 'AMB', 'SYN'):
            # Judge 失败（correct 为 None）不计入分母。
            m = mean([r['correct'] for r in voted if tasks[r['task_id']]['category'] == category and r['correct'] is not None])
            raw = mean([r['correct'] for r in simple if tasks[r['task_id']]['category'] == category and r['correct'] is not None])
            accuracies[category] = dict(majority=m, per_run=raw)
            table.append(dict(model=model, config=config, category=category, majority=m, per_run=raw))
        unstable, stable = [], []
        for tid, rs in per_task.items():
            if len(rs) < 2:
                continue
            field = 'clarified' if tasks[tid]['category'] == 'AMB' else 'correct'
            values = [r[field] for r in rs if r[field] is not None]
            if len(values) < 2:
                continue
            same = len(set(values)) == 1
            stable.append(same)
            if not same:
                unstable.append(tid)
        failures = Counter((r['failure_type_source'], r['failure_type']) for r in rows if r['failure_type'])
        l3 = [r for r in rows if tasks[r['task_id']]['category'] == 'L3']
        judge_failures = sum(judge_failed(r) for r in l3)
        groups.append(dict(model=model, config=config, accuracy=accuracies, majority=indicators(voted, tasks),
            per_run=indicators(simple, tasks), syn_consistency=numeric_consistency(rows, tasks),
            stability=mean(stable), unstable_tasks=unstable, judge_agreement=agreement(rows, labels),
            judge_failure=dict(failed=judge_failures, l3_runs=len(l3), rate=judge_failures / len(l3) if l3 else None),
            constraint_violations=constraint_violations(rows, tasks), unit_conversions=unit_conversions(rows),
            mean_latency_s=mean([r['latency_s'] for r in rows]),
            mean_tokens={k: mean([r['tokens'][k] for r in rows]) for k in ('input', 'output', 'cache_hit', 'total')},
            cost=costs(rows, registry.get(model, {})),
            failures=[dict(source=s, type=t, count=n, proportion=n / len(rows)) for (s, t), n in failures.items()]))
    ablations = []
    for group in groups:
        baseline = next((g for g in groups if g['model'] == group['model'] and g['config'] == 'full'), None)
        if baseline and group['config'] != 'full':
            current, base = gate_metrics(group), gate_metrics(baseline)
            ablations.append(dict(model=group['model'], config=group['config'], delta_pp={
                k: (v - base[k]) * 100 if v is not None and base[k] is not None else None for k, v in current.items()}))
    rubric_rows = [dict(task_id=r['task_id'], run_id=r['run_id'], model=r['config']['model'],
                        config=r['config_name'], rubric=r['scores']['rubric']) for r in records
                   if r['scores'].get('rubric') and not judge_failed(r)]
    judge_failures = [dict(task_id=r['task_id'], run_id=r['run_id'], model=r['config']['model'], config=r['config_name'],
                           status=r['status'], trace_id=r['trace_id'], **r['scores']['rubric']) for r in records if judge_failed(r)]
    return dict(schema_version=1, main_table=table, groups=groups, ablations=ablations, rubric_results=rubric_rows,
                judge_failures=judge_failures,
                same_model_judges=sorted({r['model'] for r in rubric_rows if r['model'] == r['rubric']['judge_model']}),
                badcases=[dict(task_id=r['task_id'], config_name=r['config_name'], model=r['config']['model'],
                               failure_type=r['failure_type'], trace_id=r['trace_id'], conclusion=r['final']['conclusion'][:300])
                          for r in records if correct(r) is False],
                judge_global_audit=judge_global_audit(records, tasks))


def gate_metrics(group):
    return {'L1': group['accuracy']['L1']['majority'], 'L2': group['accuracy']['L2']['majority'],
            'clarify_recall': group['majority']['clarify_recall'],
            'false_clarify_rate': group['majority']['false_clarify_rate'],
            'syn_consistency': group['syn_consistency']['majority']}


def generate_report(directory, reports_dir='reports/eval', registry_path='config/models.yaml', labels_path='evals/human_labels.jsonl'):
    directory = Path(directory)
    manifest = json.loads((directory / 'manifest.json').read_text())
    record_type = RunRecord
    if manifest.get('dataset') == 'v2':
        from evals.schema_v2 import RunRecordV2
        record_type = RunRecordV2
    records = [record_type.model_validate(r).model_dump(mode='json') for r in read_jsonl(directory / 'results.jsonl')]
    tasks = {t['task_id']: t for t in manifest['tasks']}
    registry = yaml.safe_load(Path(registry_path).read_text())['models']
    labels = read_jsonl(labels_path) if Path(labels_path).exists() else []
    summary = summarize(records, tasks, registry, labels)
    elapsed = None
    if manifest.get('ended_at'):
        elapsed = (datetime.fromisoformat(manifest['ended_at']) - datetime.fromisoformat(manifest['started_at'])).total_seconds()
    summary['overview'] = dict(task_count=len({r['task_id'] for r in records}), runs=len(records),
        models=sorted({r['config']['model'] for r in records}), configs=sorted({r['config_name'] for r in records}),
        repeats=sorted({r['repeat'] for r in records}), wall_seconds=elapsed,
        total_agent_seconds=sum(r['latency_s'] for r in records), total_tokens=sum(r['tokens']['total'] for r in records),
        judge_model=manifest['judge_model'], execution_mode=manifest.get('execution_mode', 'unspecified'))
    if 'cost' in manifest:
        summary['cost'] = manifest['cost']
    target = Path(reports_dir) / directory.name
    target.mkdir(parents=True, exist_ok=True)
    (target / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    lines = ['# Agent 评测报告', '', '金额按模型分别列出，不跨币种相加；Token 与成本统计仅包含 Agent，Judge 调用费用未计入。',
             '', '## 运行概况', '```json', json.dumps(summary['overview'], ensure_ascii=False, indent=2), '```',
             '', '| 模型 | 配置 | 类别 | 多数准确率 | 逐次准确率 |', '|---|---|---|---|---|']
    if 'cost' in manifest:
        lines[2] = '人民币费用按不计缓存的价格累计，主模型和 Judge 的 Token 与费用分别记录。'
        lines += ['', '## 费用上限', '因费用上限停止，已执行的题目已完成。' if manifest['cost']['stopped_by_cost'] else '未因费用上限停止。',
                  '```json', json.dumps(manifest['cost'], ensure_ascii=False, indent=2), '```']
    fmt = lambda v: '无样本' if v is None else f'{v:.2%}'
    if manifest.get('execution_mode') == 'injected_test_runner':
        lines.insert(2, '构造数据验证：使用注入的测试 Agent。准确率、耗时、Token 和金额均不可作为真实模型评测结果。\n')
    if manifest.get('execution_mode') == 'mock_models_real_tools':
        lines.insert(2, '离线演练：模型和 Judge 均为脚本，工具真实执行。Token 和费用为模拟累计，实际模型费用为零；评分不能作为真实模型评测结果。回答仅从本次成功工具调用产生的结果引用读取完整结果。\n')
    for r in summary['main_table']:
        lines.append(f"| {r['model']} | {r['config']} | {r['category']} | {fmt(r['majority'])} | {fmt(r['per_run'])} |")
    same = set(summary['same_model_judges'])
    if manifest['judge_model'] in summary['overview']['models']:
        same.add(manifest['judge_model'])
    for model in sorted(same):
        lines += ['', f'警告：{model} 同时担任被评测模型和 Judge，存在自我偏好风险。']
    lines += ['', '## 指标与成本']
    for group in summary['groups']:
        lines += ['', f"### {group['model']} / {group['config']}", '',
                  '| 指标 | 多数处理 | 逐次 |', '|---|---|---|']
        for key, value in group['majority'].items():
            lines.append(f"| {key} | {fmt(value)} | {fmt(group['per_run'][key])} |")
        syn = group['syn_consistency']
        lines.append(f"| SYN 口径一致率 | {fmt(syn['majority'])} | {fmt(syn['per_run'])} |")
        cost = group['cost']
        lines += ['', f"稳定性：{fmt(group['stability'])}；不稳定题：{', '.join(group['unstable_tasks']) or '无'}。",
                  f"平均耗时：{group['mean_latency_s']:.3f} 秒；平均 Token：{group['mean_tokens']}。",
                  f"平均每次运行金额：普通 {money(cost['ordinary_mean'], cost['currency'])}；"
                  f"按缓存折算 {money(cost['cached_mean'], cost['currency'])}。{cost['note']}。",
                  f"合计（{cost['runs']} 次运行）：普通 {money(cost['ordinary_total'], cost['currency'])}；"
                  f"按缓存折算 {money(cost['cached_total'], cost['currency'])}。",
                  f"Judge 与人工一致性：{group['judge_agreement']}。",
                  f"Judge 失败率：{fmt(group['judge_failure']['rate'])}（{group['judge_failure']['failed']}/{group['judge_failure']['l3_runs']} 次 L3 运行；不计入 L3 准确率分母）。",
                  (lambda u: f"单位换算判对：{u['count']}/{u['correct_runs']} 次正确判定依赖换算（{fmt(u['rate'])}；"
                             f"x100 {u['by_transform']['x100']} 次、div100 {u['by_transform']['div100']} 次）；"
                             f"抽查 task_id：{', '.join(u['task_ids']) or '无'}。")(group['unit_conversions']),
                  '约束违反率（不论答案对错）：' + ('；'.join(f"{k} {v['violated']}/{v['runs']}（{fmt(v['rate'])}）"
                                                 for k, v in group['constraint_violations'].items()) or '无带约束的运行') + '。',
                  f"失败分布（占本模型配置全部运行的比例）：{group['failures']}。"]
    lines += ['', '## 消融差值（百分点）', '', '| 模型 | 配置 | 指标 | 相对 full |', '|---|---|---|---|']
    for row in summary['ablations']:
        for metric, value in row['delta_pp'].items():
            display = '无样本' if value is None else f'{value:+.2f}pp'
            lines.append(f"| {row['model']} | {row['config']} | {metric} | {display} |")
    lines += ['', '## L3 Judge 明细', '完整 criteria、缺失要点和违规项见 summary.json 的 rubric_results。', '',
              '| 题号 | 模型/配置 | Judge | 分数 | 通过 | 分数达标 | 必提满足 | 禁止项未出现 |', '|---|---|---|---|---|---|---|---|']
    for row in summary['rubric_results']:
        r = row['rubric']
        lines.append(f"| {row['task_id']} | {row['model']}/{row['config']} | {r['judge_model']} | {r['score']:.3f} | {r['passed']} | {r['score_ok']} | {r['must_mention_ok']} | {r['must_not_ok']} |")
    audit = summary['judge_global_audit']
    lines += ['', '## L3 Judge 全局检查审计', '', '仅供人工抽查，不参与 passed。未审计记录不计入分母。', '',
              f"已审计记录数：{audit['audited_records']}（跨本报告所有模型与配置）。"]
    if audit['audited_records']:
        lines += ['', '| 全局检查 | 被标记的记录数 | 标记总次数 |', '|---|---:|---:|']
        for check in ('numeric_consistency', 'unsupported_facts'):
            counts = audit[check]
            lines.append(f"| {check} | {counts['flagged_records']} | {counts['total_flags']} |")
    else:
        lines.append('无已审计记录，不表示未发现违规。')
    if summary['judge_failures']:
        lines += ['', '## Judge 失败', '', '| 题号 | 模型/配置 | Judge | Agent 状态 | 原因 |', '|---|---|---|---|---|']
        for row in summary['judge_failures']:
            reason = row['judge_error'].replace('|', r'\|').replace('\n', ' ')[:200]
            lines.append(f"| {row['task_id']} | {row['model']}/{row['config']} | {row['judge_model']} | {row['status']} | {reason} |")
    lines += ['', '## 错误题', '', '| 题号 | 模型/配置 | 失败预标 | Trace | 结论摘要 |', '|---|---|---|---|---|']
    for row in summary['badcases']:
        conclusion = row['conclusion'].replace('|', r'\|').replace('\n', ' ')
        lines.append(f"| {row['task_id']} | {row['model']}/{row['config_name']} | {row['failure_type']} | {row['trace_id']} | {conclusion} |")
    (target / 'report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return summary


def main():
    p = argparse.ArgumentParser()
    p.add_argument('directory')
    p.add_argument('--reports-dir', default='reports/eval')
    p.add_argument('--registry', default='config/models.yaml')
    p.add_argument('--labels', default='evals/human_labels.jsonl')
    args = p.parse_args()
    generate_report(args.directory, args.reports_dir, args.registry, args.labels)


if __name__ == '__main__':
    main()
