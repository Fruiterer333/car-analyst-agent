"""Copy local archives without overwrites; derive B3's rubric-only v3 view.

Run from the repository root. Sources are read-only and are never modified.
"""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evals.report import generate_report


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def copy_identical(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if digest(source) != digest(target):
            raise ValueError(f'Refusing to overwrite differing archive: {target}')
    else:
        shutil.copy2(source, target)


def derive(rows, grades):
    index = {r['run_id']: r for r in grades}
    if len(index) != len(grades):
        raise ValueError('Duplicate regrade run_id')
    result = deepcopy(rows)
    matched = set()
    for row in result:
        if row['run_id'] not in index:
            continue
        grade = index[row['run_id']]
        if not row['task_id'].startswith('L3-') or grade['task_id'] != row['task_id']:
            raise ValueError('Regrade task mismatch')
        row['scores']['rubric'] = deepcopy(grade['rubric'])
        matched.add(row['run_id'])
    if matched != set(index):
        raise ValueError('Unmatched regrade run_id')
    return result


def write_once(path, value):
    text = json.dumps(value, ensure_ascii=False, indent=2) + '\n'
    if path.exists() and path.read_text() != text:
        raise ValueError(f'Refusing to overwrite differing derived file: {path}')
    path.write_text(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--handoff', type=Path, required=True)
    parser.add_argument('--baseline-root', type=Path, required=True, help='Existing checkout with runs/eval')
    parser.add_argument('--destination', type=Path, default=ROOT)
    args = parser.parse_args()
    out = args.destination.resolve()
    h = args.handoff.resolve()
    sources = {
        'baseline_v123_deepseek': args.baseline_root / 'runs/eval/baseline_v123_deepseek',
        'baseline_v123_qwen': args.baseline_root / 'runs/eval/baseline_v123_qwen',
        'regress_v125_deepseek_full': h / 'B3-AGENT-V2/stage3/regress_v125_deepseek_full',
        'b5_v4pro_full': h / 'MODEL-CMP-01/formal/b5_v4pro_full',
        'b6_flash_ablation': h / 'MODEL-CMP-01/formal/b6_flash_ablation',
    }
    inventory = {}
    for name, source in sources.items():
        dest = out / 'runs/eval' / name
        for file in ['manifest.json', 'results.jsonl']:
            copy_identical(source / file, dest / file)
        rows = read(dest / 'results.jsonl')
        logs = 0
        for row in rows:
            candidates = [source / 'tools' / row['run_id'] / 'tool_calls.jsonl',
                          args.baseline_root / 'runs' / row['run_id'] / 'tool_calls.jsonl',
                          h / 'B3-AGENT-V2/wt/runs' / row['run_id'] / 'tool_calls.jsonl']
            log = next((p for p in candidates if p.exists()), None)
            if log:
                copy_identical(log, dest / 'tools' / row['run_id'] / 'tool_calls.jsonl')
                logs += 1
        inventory[name] = dict(records=len(rows), tool_logs=logs,
                               sha256={f: digest(dest / f) for f in ['manifest.json', 'results.jsonl']})
    base = out / 'runs/eval/regress_v125_deepseek_full'
    grade_path = h / 'JUDGE-01/stage3/judge_v3_b3_regrade/results.jsonl'
    grades = read(grade_path)
    if len(grades) != 26:
        raise ValueError('Expected 26 saved B4 regrades')
    derived = out / 'runs/eval/regress_v125_deepseek_full_judge_v3'
    derived.mkdir(parents=True, exist_ok=True)
    rows = derive(read(base / 'results.jsonl'), grades)
    target = derived / 'results.jsonl'
    text = ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows)
    if target.exists() and target.read_text() != text:
        raise ValueError('Existing derived results differ')
    target.write_text(text)
    manifest = json.loads((base / 'manifest.json').read_text())
    manifest['judge_model'] = 'qwen4'
    manifest['derivation'] = dict(
        source_run=base.name, source_results_sha256=digest(base / 'results.jsonl'),
        regrade_run='judge_v3_b3_regrade', regrade_sha256=digest(grade_path),
        changed_records=len(grades), changed_fields=['scores.rubric'],
        preserved_fields='All other result fields, including scores.correct, eval_run and git_commit, are unchanged. Consumers use rubric.passed.',
        judge_commit='689b0519036474721ee5d72156802f395fc5b323',
        script='scripts/import_evaluations.py', script_sha256=digest(Path(__file__)))
    write_once(derived / 'manifest.json', manifest)
    for log in (base / 'tools').glob('*/tool_calls.jsonl'):
        copy_identical(log, derived / 'tools' / log.parent.name / log.name)
    inventory[derived.name] = dict(records=len(rows), regraded=len(grades), sha256=digest(target))
    for name in inventory:
        generate_report(out / 'runs/eval' / name, out / 'reports/eval', ROOT / 'config/models.yaml', ROOT / 'evals/human_labels.jsonl')
    write_once(out / 'runs/eval/import-provenance.json', inventory)
    print(json.dumps(inventory, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
