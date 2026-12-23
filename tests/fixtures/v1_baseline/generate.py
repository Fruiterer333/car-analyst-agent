"""车辆拍卖领域原始接口基线；夹具以 UTF-8 JSON 原始字节比较。"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import itertools
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import time
import uuid

import pytest

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

NORMALIZATION = {
    'paths': '将本次临时目录的绝对路径替换为 <temporary>，仓库根目录替换为 <repository>。',
    'mcp_result_refs': '子进程生成的 r_ 加八位十六进制引用按首次出现顺序映射为 r_ 加顺序编号；在整个输出中一致替换。',
    'mcp_elapsed': '仅将子进程返回中的 elapsed_s 数值替换为 0.0；主进程计时由 monkeypatch 固定。',
    'sqlite_timestamps': '仅将 created_at、finished_at 的非空时间替换为 <sqlite-time>；原生数据库时间无法用 Python monkeypatch 固定。',
}


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def normalize(value, temporary, refs=None):
    refs = {} if refs is None else refs
    if isinstance(value, dict):
        return {normalize(k, temporary, refs): ('<sqlite-time>' if k in ('created_at', 'finished_at') and v is not None
                else 0.0 if k == 'elapsed_s' else normalize(v, temporary, refs)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(v, temporary, refs) for v in value]
    if isinstance(value, str):
        value = value.replace(str(temporary.resolve()), '<temporary>').replace(str(temporary), '<temporary>').replace(str(ROOT), '<repository>')
        value = re.sub(r'("(?:created_at|finished_at)": )"[^"]+"', r'"<sqlite-time>"', value)
        def ref(match):
            raw = match.group()
            if raw not in refs:
                refs[raw] = f'r_{len(refs)+1:08x}'
            return refs[raw]
        return re.sub(r'\br_[0-9a-f]{8}\b', ref, value)
    return value


@contextmanager
def deterministic(name):
    from tools import harness, impl, result_store
    from server import store
    from evals import run
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(time, 'perf_counter', lambda: 0.0)
        def fixed(sequence):
            identifiers = iter(sequence)
            return lambda: uuid.UUID(int=next(identifiers) << 96)
        patch.setattr(result_store, 'uuid', SimpleNamespace(uuid4=fixed(itertools.count(1))))
        if name == 'tools.json':
            patch.setattr(impl, 'uuid', SimpleNamespace(uuid4=fixed([10])))
        elif name == 'server.json':
            patch.setattr(store, 'uuid4', fixed([13, 14, 18, 19, 20]))
            patch.setattr(impl, 'uuid', SimpleNamespace(uuid4=fixed([16, 22])))
        elif name == 'eval.json':
            patch.setattr(run, 'uuid', SimpleNamespace(uuid4=fixed([24])))
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2015, 7, 21, tzinfo=timezone.utc)
        patch.setattr(harness, 'datetime', Clock)
        for key in ('DATASET', 'TOOL_BACKEND', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY', 'LANGFUSE_HOST', 'LANGFUSE_BASE_URL'):
            patch.delenv(key, raising=False)
        yield patch


def tools_capture(path):
    from test_tools import config
    from tools.client import ToolClient
    settings = config.__wrapped__(path)
    records = []
    with ToolClient(**settings) as client:
        calls = [('describe_schema', {}), *[('metrics_lookup', args) for args in
                 ({'query': '*'}, {'query': 'avg_deal_price'}, {'query': '均价'}, {'query': 'zzzz'}, {'query': '*', 'top_k': 1})],
                 *[('run_sql', args) for args in (
                     {'sql': 'SELECT AVG(selling_price) AS mean FROM sales_enriched'},
                     {'sql': 'SELECT * FROM sales_enriched', 'max_rows': 2},
                     {'sql': 'DELETE FROM sales'}, {'sql': 'SELECT 1; SELECT 2'},
                     {'sql': 'SELECT * FROM absent'}, {'sql': 'SELECT FROM'})],
                 ('run_python', {'code': 'result = 42'}),
                 ('run_python', {'code': "import socket\nsocket.create_connection(('example.com', 80))"})]
        for name, args in calls:
            result = client.call(name, args)
            records.append(dict(tool=name, args=args, result=result))
        data = client.call('run_sql', {'sql': 'SELECT car_age, AVG(selling_price) AS mean FROM sales_enriched GROUP BY car_age ORDER BY car_age'})
        records.append(dict(tool='run_sql', args={'sql': 'SELECT car_age, AVG(selling_price) AS mean FROM sales_enriched GROUP BY car_age ORDER BY car_age'}, result=data))
        spec = dict(type='bar', x='car_age', y='mean', series=None, title='均价')
        for chart in (spec, {**spec, 'type': 'invalid'}):
            args = dict(result_ref=data['result_ref'], chart_spec=chart)
            records.append(dict(tool='make_chart', args=args, result=client.call('make_chart', args)))
        records.append(dict(tool='absent_tool', args={}, result=client.call('absent_tool', {})))
        schemas = client.tool_schemas()
    with ToolClient(**{**settings, 'session_id': 'restricted'}, allowed_tools=['run_sql']) as client:
        forbidden = client.call('describe_schema', {})
    mcp = []
    with ToolClient(**{**settings, 'session_id': 'protocol'}, backend='mcp') as client:
        listed = client._request('__list_tools__', {}).model_dump(mode='json')
        for name, args in [('describe_schema', {}), ('metrics_lookup', {'query': '*'}),
                           ('run_sql', {'sql': 'SELECT AVG(selling_price) AS mean FROM sales_enriched'})]:
            mcp.append(dict(tool=name, args=args, result=client.call(name, args)))
    return dict(calls=records, forbidden=forbidden, schemas=schemas, mcp_list_tools=listed, mcp_calls=mcp)


def server_capture(path, patch):
    from fastapi.testclient import TestClient
    from server.main import create_app
    from server.dev import DemoLLM
    from test_server import setup_root
    setup_root(path)
    from test_tools import config
    small = path / "small"
    small.mkdir()
    settings = config.__wrapped__(small)
    (path / "data/car_sales.duckdb").unlink()
    (path / "data/car_sales.duckdb").symlink_to(settings["db_path"])
    class TinyDemo(DemoLLM):
        def complete_json(self, system, user, schema):
            value, usage = super().complete_json(system, user, schema)
            if hasattr(value, 'tasks'):
                self.sql = "SELECT 'fixture' AS model, COUNT(*) AS deals FROM sales_enriched"
            return value, usage
    patch.setattr(time, 'sleep', lambda _: None)
    with TestClient(create_app(root=path, fake=True, llm_factory=TinyDemo)) as client:
        result = {}
        for label, question in [('answered', '最近90天成交量排名'), ('clarification', '最近成交量排名')]:
            post = client.post('/api/runs', json=dict(question=question, model='demo'))
            rid = post.json()['run_id']
            events = client.get(f'/api/runs/{rid}/events')
            result[label] = dict(post_status=post.status_code, post=post.json(),
                                 detail=client.get(f'/api/runs/{rid}').json(), events=events.content.decode('utf-8'))
            if label == 'clarification':
                reply = client.post(f'/api/runs/{rid}/clarify', json={'answer': '最近90天'})
                child = reply.json()['run_id']
                result[label]['continuation'] = dict(post_status=reply.status_code, post=reply.json(),
                    events=client.get(f'/api/runs/{child}/events').content.decode('utf-8'),
                    detail=client.get(f'/api/runs/{child}').json())
        result['endpoints'] = {route: client.get(route).json() for route in
                               ('/api/health', '/api/meta', '/api/metrics', '/api/sessions')}
    return result


def eval_capture(path, patch):
    from evals import run
    from test_evals import arguments, task, fake_runner, judge_llm, FakeClient
    patch.setattr(run, 'git_state', lambda: ('c92028202670457404dd4ae858812dbc38b640d5', False))
    patch.setattr(run, 'utcnow', lambda: '2015-07-21T00:00:00+00:00')
    patch.setattr(sys, 'argv', ['evaluation', '--fixture'])
    args = arguments(path, [task()], '--no-report', '--configs', 'full', '--repeats', '1', '--workers', '1')
    identities = []
    def trace(frame, event, argument):
        if frame.f_code is run.run_batch.__code__ and 'identity' in frame.f_locals and not identities:
            identities.append(dict(frame.f_locals['identity']))
        return trace
    previous_trace = sys.gettrace()
    sys.settrace(trace)
    try:
        rows = run.run_batch(args, runner=fake_runner, llm_factory=lambda _: judge_llm(), tool_factory=FakeClient)
    finally:
        sys.settrace(previous_trace)
    manifest = json.loads((path / 'runs/test/manifest.json').read_text(encoding='utf-8'))
    return dict(manifest=manifest, record=rows[0], record_key=run.record_key(rows[0]), identity=identities[0])


def capture_one(name):
    with TemporaryDirectory() as directory, deterministic(name) as patch:
        path = Path(directory)
        functions = {'tools.json': tools_capture, 'server.json': lambda p: server_capture(p, patch),
                     'eval.json': lambda p: eval_capture(p, patch)}
        folder = path / name.removesuffix('.json')
        folder.mkdir()
        return encode(dict(normalization=NORMALIZATION, output=normalize(functions[name](folder), path)))


def capture():
    return {name: capture_one(name) for name in ('tools.json', 'server.json', 'eval.json')}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if any((args.out / name).exists() for name in ('tools.json', 'server.json', 'eval.json')):
        raise ValueError('基线夹具已存在，禁止覆盖')
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in capture().items():
        (args.out / name).write_bytes(data)


if __name__ == '__main__':
    main()
