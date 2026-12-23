"""轨迹约束与正确性分开记录。"""
from pathlib import Path
import yaml


def normalize(sql):
    return ''.join(sql.lower().split())


def check_constraints(task, result, semantic_path='semantic/metrics.yaml', *, dataset='v1'):
    if dataset == 'v2' and semantic_path == 'semantic/metrics.yaml':
        semantic_path = 'semantic_v2/metrics.yaml'
    definitions = yaml.safe_load(Path(semantic_path).read_text(encoding='utf-8'))['metrics']
    metrics = {m['name']: m['sql'] for m in definitions}
    filters = {m['name']: m.get('filters', []) for m in definitions}
    steps = result.state.get('steps', [])
    output = {}
    for constraint in task.constraints:
        kind, arg = constraint.split(':', 1)
        if kind == 'must_call':
            ok = any(s['tool'] == arg for s in steps)
        elif kind == 'must_not_call':
            ok = all(s['tool'] != arg for s in steps)
        elif kind == 'max_execute_calls':
            ok = sum(s['phase'] == 'execute' for s in steps) <= int(arg)
        elif kind == 'must_use_metric':
            expression = metrics.get(arg)
            ok = bool(expression) and any(s['ok'] and s['tool'] == 'run_sql' and
                normalize(expression) in normalize(s['args'].get('sql', '')) and
                (dataset != 'v2' or all(normalize(f) in normalize(s['args'].get('sql', ''))
                                        for f in filters[arg])) for s in steps)
        else:
            raise ValueError(f'未知约束: {constraint}')
        output[constraint] = ok
    return output
