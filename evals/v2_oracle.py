"""车辆拍卖领域确定性工具与评分器离线核对。"""
import argparse
import hashlib
import json
from pathlib import Path
import time

from dataset.v2_guard import SQLGuard
from evals.build_gold import build_gold, compute, query
from evals.graders import grade
from evals.schema import load_tasks
from evals.v2_mutants import result_from_rows, self_check_report, trap_report
from tools.client import ToolClient


def oracle(task, client):
    details = json.loads(task.notes)
    compiled = client.call('compile_metric_sql', details['compile'])
    if not compiled['ok']:
        raise ValueError(f'{task.task_id}: {compiled}')
    sql = compiled['sql']
    if task.gold.type == 'ranked_list':
        sql += f" ORDER BY value DESC, label ASC NULLS LAST LIMIT {details['rank_limit']}"
    executed = client.call('run_sql', {'sql': sql})
    if not executed['ok']:
        raise ValueError(f'{task.task_id}: {executed}')
    # 读取完整结果；工具预览行数不限制参与评分的数据。
    frame = client.store.read(executed['result_ref'])
    rows = list(frame.itertuples(index=False, name=None))
    result = result_from_rows(task, rows)
    expected = compute(task.gold, client.implementation.db_path, dataset='v2')
    if task.gold.type == 'value':
        actual = float(rows[0][0])
        reference = float(expected['value'])
        consistent = abs(actual - reference) <= max(abs(reference) * 1e-10, 1e-12)
    elif task.gold.type == 'ranked_list':
        consistent = [item['label'] for item in expected['items']] == [str(row[0]) for row in rows if row[0] is not None]
    else:
        import pandas as pd
        actual = {str(None if pd.isna(row[0]) else row[0]): float(row[1]) for row in rows}
        references = {item['label']: float(item['value']) for item in expected['items']}
        consistent = actual.keys() == references.keys() and all(
            abs(actual[label] - value) <= max(abs(value) * 1e-10, 1e-12) for label, value in references.items())
    return dict(task_id=task.task_id, sql=sql, rows=len(rows), reference_consistent=consistent,
                scores=grade(task, result).model_dump(),
                guard_warnings=executed.get('guard_warnings', []))


def gold_gate(tasks, database, directory):
    source = directory / 'source.jsonl'
    source.write_text(''.join(t.model_dump_json()+'\n' for t in tasks), encoding='utf-8')
    outputs = [directory / 'built_first.jsonl', directory / 'built_second.jsonl']
    summaries = [build_gold(source, output, database, directory, dataset='v2') for output in outputs]
    hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in outputs]
    return dict(passed=all(s['success'] == len(tasks) and s['failed'] == s['duplicates'] == 0 for s in summaries)
                       and outputs[0].read_bytes() == outputs[1].read_bytes(),
                summaries=summaries, hashes=hashes, algorithm='SHA-256', input_format='raw output file bytes')


def run_gates(database='data/car_auction_v2.duckdb', output='reports/v2/offline_gates'):
    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=True)
    tasks = load_tasks('evals/tasks_v2')
    gold = gold_gate(tasks, database, directory)
    numeric = [t for t in tasks if t.gold.type not in ('rubric', 'clarify')]
    guard = SQLGuard()
    references = []
    try:
        for task in numeric:
            references.append(dict(task_id=task.task_id, issues=guard.check(task.gold.reference_sql)))
    finally:
        guard.close()
    answers = []
    with ToolClient.for_profile('v2', db_path=database, session_id='oracle', runs_dir=str(directory)) as client:
        for task in numeric:
            start = time.perf_counter()
            answer = oracle(task, client)
            answer['seconds'] = time.perf_counter() - start
            answers.append(answer)
        probes = self_check_report(client.implementation.assembly)
    traps = trap_report(tasks, database)
    joins = [r for r in traps if r['requires_join_detection']]
    result = dict(gold=gold, oracle=answers, reference_guard=references, traps=traps, self_check=probes,
                  gates=dict(gold=gold['passed'] and all(r['reference_consistent'] for r in answers), oracle=all(r['scores']['correct'] for r in answers),
                             trap=all(r['exceeds_tolerance'] for r in traps),
                             join_detection=sum(r['join_detected'] for r in joins)/len(joins),
                             reference_false_positives=sum(bool(r['issues']) for r in references)),
                  real_model_calls=0)
    (directory / 'details.json').write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str)+'\n', encoding='utf-8')
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', default='data/car_auction_v2.duckdb')
    parser.add_argument('--out', default='reports/v2/offline_gates')
    args = parser.parse_args()
    result = run_gates(args.db, args.out)
    print(json.dumps(result['gates'], ensure_ascii=False))
    print(json.dumps(result['self_check'], ensure_ascii=False))


if __name__ == '__main__':
    main()
