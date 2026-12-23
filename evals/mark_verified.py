"""把核对通过的题标记为 verified=true；只改 verified 字段，其余字段和未改动的行原样保留。

    python -m evals.mark_verified --tasks evals/tasks/l1_new.jsonl --ids L1-101,L1-102
    python -m evals.mark_verified --tasks evals/tasks/l1_new.jsonl --all --exclude L1-143
"""
import argparse
import json
import os
from pathlib import Path
import tempfile
from evals.schema import Task


def split_ids(text):
    return [i.strip() for i in (text or '').split(',') if i.strip()]


def mark_verified(path, ids=None, all_tasks=False, exclude=()):
    if bool(ids) == bool(all_tasks):
        raise ValueError('--ids 与 --all 必须且只能指定一个')
    path = Path(path)
    lines = path.read_text(encoding='utf-8').splitlines()
    rows = {}
    for number, line in enumerate(lines):
        if line.strip():
            row = json.loads(line)
            rows[row['task_id']] = (number, row)
    unknown = sorted((set(ids or ()) | set(exclude)) - set(rows))
    if unknown:
        raise ValueError(f'题号不存在：{", ".join(unknown)}')
    targets = [tid for tid in (rows if all_tasks else dict.fromkeys(ids)) if tid not in set(exclude)]
    changed, already = [], []
    for tid in targets:
        number, row = rows[tid]
        # 只有已经生成参考答案、格式合法的题才能标记为核对通过。
        Task.model_validate(row).ready()
        if row['verified'] is True:
            already.append(tid)
            continue
        row['verified'] = True
        lines[number] = json.dumps(row, ensure_ascii=False)
        changed.append(tid)
    if changed:
        # 先写临时文件再替换，避免中途失败留下半个文件。
        handle, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix='.tmp')
        with os.fdopen(handle, 'w', encoding='utf-8') as output:
            output.write('\n'.join(lines) + '\n')
        os.replace(temp, path)
    return dict(changed=changed, already_verified=already, excluded=sorted(set(exclude)))


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('--tasks', required=True)
    p.add_argument('--ids', help='逗号分隔的题号')
    p.add_argument('--all', action='store_true', help='标记文件中的全部题目')
    p.add_argument('--exclude', help='逗号分隔，不标记的题号')
    args = p.parse_args(argv)
    try:
        result = mark_verified(args.tasks, split_ids(args.ids), args.all, split_ids(args.exclude))
    except ValueError as exc:
        p.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
