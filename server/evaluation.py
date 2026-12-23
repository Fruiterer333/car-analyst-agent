"""Read archived evaluation snapshots without executing the evaluator."""
from functools import lru_cache
import json
import os
from pathlib import Path
import re

from fastapi import APIRouter, HTTPException, Query
from evals.report import correct as record_correct, judge_failed


def main_checkout(root):
    marker = root / '.git'
    if marker.is_file():
        gitdir = (root / marker.read_text().strip().removeprefix('gitdir: ')).resolve()
        common = gitdir / 'commondir'
        if common.is_file():
            return (gitdir / common.read_text().strip()).resolve().parent
    return root


def safe_path(base, *parts):
    for part in parts:
        if not re.fullmatch(r'[\w-][\w.-]*', part) or part in ('.', '..'):
            raise HTTPException(422, '无效评测标识')
    path = base.joinpath(*parts)
    if path.resolve() != path:
        raise HTTPException(404, '评测文件不可用')
    return path


@lru_cache(maxsize=16)
def read_snapshot(path, stamp, size):
    with path.open(encoding='utf-8') as handle:
        if path.suffix == '.jsonl':
            return [json.loads(line) for line in handle if line.strip()]
        return json.load(handle)


def read(base, *parts):
    path = safe_path(base, *parts)
    try:
        stat = path.stat()
        return read_snapshot(path, stat.st_mtime_ns, stat.st_size)
    except FileNotFoundError:
        raise HTTPException(404, '评测文件尚未生成') from None
    except (OSError, ValueError):
        raise HTTPException(503, '评测文件暂不可读') from None


# Class names preserved by old archives, corresponding to evals.run.is_network_error.
_NETWORK_CLASSES = {
    'ConnectionError', 'ConnectionResetError', 'ConnectionRefusedError', 'ConnectionAbortedError',
    'BrokenPipeError', 'TimeoutError', 'APIConnectionError', 'OpenAIConnectionError', 'APITimeoutError',
    'RateLimitError',  # OpenAI HTTP 429
}


def failure_bucket(row):
    category = row.get('error_category')
    failure_type = row.get('failure_type')
    if judge_failed(row):
        return '基础设施失败'
    if record_correct(row) is not False and not category and not failure_type:
        return None
    if 'error_category' not in row:
        error_type = row.get('error_type')
        if not error_type:
            caveats = (row.get('final') or {}).get('caveats') or []
            for note in [row.get('stop_reason') or '', *caveats]:
                match = re.match(r'^\w+ 节点失败：([A-Za-z_][A-Za-z0-9_]*):', note)
                if match:
                    error_type = match[1]
                    break
        if error_type in _NETWORK_CLASSES:
            return '基础设施失败（推断）'
        return '旧记录未分类'
    if category in ('network', 'eval'):
        return '基础设施失败'
    return ' · '.join(filter(None, (failure_type, category))) or '未分类'


def eval_router(root):
    checkout = main_checkout(root)
    local = root if (root / 'runs/eval').is_dir() else checkout
    runs = Path(os.getenv('DEMO_EVAL_RUNS', local / 'runs/eval')).resolve()
    reports = Path(os.getenv('DEMO_EVAL_REPORTS', local / 'reports/eval')).resolve()
    tools = Path(os.getenv('DEMO_TOOL_RUNS', runs.parent)).resolve()
    router = APIRouter(prefix='/api/eval')

    @router.get('/runs')
    def list_runs():
        entries = []
        for path in runs.glob('*/manifest.json'):
            name = path.parent.name
            if path.resolve() != path:
                continue
            manifest = read(runs, name, 'manifest.json')
            entries.append(dict(name=name, task_count=len(manifest.get('task_ids', manifest.get('tasks', []))),
                                models=manifest.get('models') or manifest.get('args', {}).get('models', '').split(','),
                                configs=manifest.get('configs') or manifest.get('args', {}).get('configs', '').split(','),
                                **{k: manifest.get(k) for k in ('started_at', 'ended_at',
                                                                 'git_commit', 'contract_version')}))
        return sorted(entries, key=lambda m: m['started_at'] or '', reverse=True)

    @router.get('/{name}/summary')
    def summary(name: str):
        return read(reports, name, 'summary.json')

    @router.get('/{name}/records')
    def records(name: str, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500),
                category: str = '', config: str = '', correct: bool | None = None,
                failure_type: str = '', error_category: str = ''):
        tasks = {t['task_id']: t for t in read(runs, name, 'manifest.json').get('tasks', [])}
        items = []
        for row in read(runs, name, 'results.jsonl'):
            task = tasks.get(row['task_id'], {})
            item = {k: row.get(k) for k in ('run_id', 'task_id', 'repeat', 'config_name', 'latency_s',
                                             'failure_type', 'error_category', 'status')}
            item.update(error_category_present='error_category' in row, failure_bucket=failure_bucket(row),
                        category=task.get('category', row['task_id'].split('-')[0]), model=row['config']['model'],
                        correct=record_correct(row), judge_failed=judge_failed(row))
            filters = {'category': category, 'config_name': config, 'failure_type': failure_type,
                       'error_category': error_category}
            if any(v and v != (item[k] or 'null') for k, v in filters.items()):
                continue
            if correct is None or item['correct'] is correct:
                items.append(item)
        offset = (page - 1) * page_size
        return dict(total=len(items), page=page, page_size=page_size, items=items[offset:offset+page_size])

    @router.get('/{name}/records/{run_id}')
    def detail(name: str, run_id: str):
        log = safe_path(tools, run_id, 'tool_calls.jsonl')
        row = next((r for r in read(runs, name, 'results.jsonl') if r['run_id'] == run_id), None)
        if row is None:
            raise HTTPException(404, '评测记录不存在')
        task = next((t for t in read(runs, name, 'manifest.json').get('tasks', [])
                     if t['task_id'] == row['task_id']), None)
        archived = safe_path(runs, name, 'tools', run_id, 'tool_calls.jsonl')
        calls = (read(runs, name, 'tools', run_id, 'tool_calls.jsonl') if archived.is_file()
                 else read(tools, run_id, log.name) if log.is_file() else [])
        return dict(record={'error_category': None, **row, 'error_category_present': 'error_category' in row,
                            'failure_bucket': failure_bucket(row)}, task=task,
                    tool_calls=[{k: c.get(k) for k in ('ts', 'tool', 'args', 'ok', 'error_type',
                                                         'elapsed_s', 'result_ref')} for c in calls])
    return router
