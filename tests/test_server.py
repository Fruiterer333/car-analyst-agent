"""M1 HTTP acceptance tests with the existing agent fixtures."""
import json
import shutil
from threading import Barrier, Event
import time

from fastapi.testclient import TestClient
import pandas as pd
import pytest

from test_agent import FakeLLM, FakeTools, complete, normal_script
from server.main import ROOT, create_app
from tools.harness import Harness
from tools.result_store import ResultStore
from tools.schemas import function_schemas, ALL_TOOLS


class LoggedTools:
    def __init__(self, db, name, *, runs_dir, **kwargs):
        assert kwargs['backend'] == 'inprocess'
        self.store = ResultStore(name, runs_dir)
        self.fake = FakeTools()
        self.log = Harness(self.store)

    def call(self, name, args):
        result = self.fake(name, args)
        self.log.log(name, args, result, 0.01)
        return result

    def tool_schemas(self):
        return function_schemas(ALL_TOOLS)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


def fake_model(model):
    return FakeLLM(normal_script())


def setup_root(path):
    for folder in ('config', 'semantic'):
        shutil.copytree(ROOT / folder, path / folder)
    (path / 'data').mkdir()
    (path / 'data/car_sales.duckdb').symlink_to(ROOT / 'data/car_sales.duckdb')


@pytest.fixture
def client(tmp_path):
    setup_root(tmp_path)
    with TestClient(create_app(root=tmp_path, llm_factory=fake_model, tool_factory=LoggedTools)) as c:
        yield c


BODY = {'question': '均价？', 'model': 'deepseek'}


def submit(c, **extra):
    r = c.post('/api/runs', json={**BODY, **extra})
    assert r.status_code == 202
    return r.json()


def finish(c, rid):
    for _ in range(500):
        r = c.get('/api/runs/' + rid).json()
        if r['status'] not in ('queued', 'running'):
            return r
        time.sleep(.01)
    pytest.fail('运行超时')


@pytest.mark.parametrize('setting,expected', [(None, 'inprocess'), ('mcp', 'mcp')])
def test_tool_backend_reaches_web_worker(tmp_path, monkeypatch, setting, expected):
    if setting is None:
        monkeypatch.delenv('TOOL_BACKEND', raising=False)
    else:
        monkeypatch.setenv('TOOL_BACKEND', setting)
    setup_root(tmp_path)
    backends = []

    def tool_factory(db, name, *, backend, **kwargs):
        backends.append(backend)
        return LoggedTools(db, name, backend='inprocess', **kwargs)

    with TestClient(create_app(root=tmp_path, llm_factory=fake_model, tool_factory=tool_factory)) as client:
        assert finish(client, submit(client)['run_id'])['status'] == 'answered'
    assert backends == [expected]


@pytest.mark.parametrize('setting', ['invalid', ''])
def test_tool_backend_rejected_at_startup(tmp_path, monkeypatch, setting):
    monkeypatch.setenv('TOOL_BACKEND', setting)
    app = create_app(root=tmp_path)
    with pytest.raises(ValueError, match='TOOL_BACKEND.*inprocess.*mcp'):
        with TestClient(app):
            pytest.fail('应用不应启动')
    assert not (tmp_path / 'server/data/app.db').exists()


def test_metadata(client, tmp_path, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'private-test-key')
    assert client.get('/api/health').json() == {'database': True, 'registry': True}
    response = client.get('/api/meta')
    assert response.json()['models']['deepseek']['configured']
    assert 'private-test-key' not in response.text and 'DEEPSEEK_API_KEY' not in response.text
    assert response.json()['sparse_periods']
    assert len(client.get('/api/metrics').json()['metrics']) == 11
    (tmp_path / 'data/car_sales.duckdb').unlink()
    assert client.get('/api/health').status_code == client.get('/api/meta').status_code == 503
    (tmp_path / 'config/models.yaml').unlink()
    assert not client.get('/api/health').json()['registry']
    (tmp_path / 'semantic/metrics.yaml').unlink()
    assert client.get('/api/metrics').status_code == 503
    (tmp_path / 'server/data/app.db').unlink()
    assert client.get('/api/sessions').status_code == 503


def test_history_events_and_artifacts(client, tmp_path):
    job = submit(client)
    rid, sid = job['run_id'], job['session_id']
    base = '/api/runs/' + rid
    row = finish(client, rid)
    assert row['status'] == 'answered' and row['tokens'] > 0 and row['cost_estimate'] > 0
    assert row['result']['state']['answer']
    assert client.get('/api/sessions').json()[0]['id'] == sid
    assert client.get('/api/sessions/' + sid).json()['runs'][0]['id'] == rid
    assert submit(client, session_id=sid)['session_id'] == sid
    stream = client.get(base + '/events').text
    assert client.get(base + '/events', headers={'Last-Event-ID': '2'}).text == stream
    frames = [frame.splitlines() for frame in stream.strip().split('\n\n')]
    assert [json.loads(data[6:])['status'] for name, data in frames if name == 'event: status'] == [
        'queued', 'running', 'answered']
    assert frames[-1][0] == 'event: done'
    assert all(f[0] == 'event: tool_call' for f in frames[2:-2])
    assert [json.loads(f[1][6:])['tool'] for f in frames[2:-2]] == [
        step['tool'] for step in row['result']['state']['steps']]
    store = ResultStore(row['agent_session_dir'], tmp_path / 'runs')
    ref = store.save(pd.DataFrame({'n': range(800)}))
    url = base + '/results/' + ref
    assert client.get(url).json()['rows'] == [{'n': i} for i in range(50)]
    assert len(client.get(url + '?limit=500').json()['rows']) == 500
    assert client.get(url + '?limit=501').status_code == 422
    ref = store.save(1)
    assert client.get(base + '/results/' + ref).json() == {'columns': ['value'], 'rows': [{'value': 1}]}
    file = 'a' * 32 + '.png'
    (store.charts / file).write_bytes(b'test png')
    assert client.get(base + '/charts/' + file).content == b'test png'
    for suffix in ('results/r_00000000', 'charts/' + 'b'*32 + '.png', 'charts/%2e%2e%2fsecret',
                   'results/%2e%2e%2fsecret', 'charts/secret.txt', 'results/bad'):
        assert client.get(base + '/' + suffix).status_code in (404, 422)
    (store.charts / file).unlink()
    (store.charts / file).symlink_to(tmp_path / 'config/models.yaml')
    assert client.get(base + '/charts/' + file).status_code == 404
    assert client.post(base + '/clarify', json={'answer': '30天'}).status_code == 409


def test_invalid_requests(client):
    for path in ('sessions/missing', 'runs/missing', 'runs/missing/events'):
        assert client.get('/api/' + path).status_code == 404
    assert client.post('/api/compare', json={**BODY, 'configs': [{}]}).status_code == 422
    assert client.post('/api/runs', json={**BODY, 'model': 'missing'}).status_code == 422
    assert client.post('/api/runs', json={**BODY, 'session_id': 'missing'}).status_code == 404
    assert client.post('/api/runs/missing/clarify', json={'answer': 'ok'}).status_code == 404
    assert client.get('/api/sessions').json() == []
    for origin, code in [('http://localhost:5173', 200), ('https://example.org', 400)]:
        r = client.options('/api/runs', headers={'Origin': origin, 'Access-Control-Request-Method': 'POST'})
        assert r.status_code == code


def test_clarify(tmp_path):
    setup_root(tmp_path)
    decision = complete(dict(needs_clarification=True, request=dict(
        ambiguity_type='time_range', question='最近指多久？', options=['30天', '90天'])))
    models = iter([FakeLLM([decision]), FakeLLM(normal_script(clarify=False))])
    with TestClient(create_app(root=tmp_path, llm_factory=lambda _: next(models), tool_factory=LoggedTools)) as c:
        parent = submit(c)
        rid = parent['run_id']
        assert finish(c, rid)['status'] == 'clarification_needed'
        child = c.post(f'/api/runs/{rid}/clarify', json={'answer': '30天'}).json()
        row = finish(c, child['run_id'])
        assert row['parent_run_id'] == rid and row['question'] == BODY['question']
        assert row['status'] == 'answered' and row['clarification_answer'] == '30天'
        assert parent['session_id'] == child['session_id']


def test_two_workers_and_queue(tmp_path):
    setup_root(tmp_path)
    release = Event()
    started = Barrier(3)

    def waiting(model):
        if not release.is_set():
            started.wait(timeout=8)
        assert release.wait(8)
        return fake_model(model)

    with TestClient(create_app(root=tmp_path, llm_factory=waiting, tool_factory=LoggedTools)) as c:
        try:
            pair = c.post('/api/compare', json={**BODY, 'configs': [{}, {'self_check': False}]}).json()['run_ids']
            started.wait(timeout=8)
            third = submit(c)['run_id']
            assert all(c.get('/api/runs/' + rid).json()['status'] == 'running' for rid in pair)
            assert c.get('/api/runs/' + third).json()['status'] == 'queued'
        finally:
            release.set()
        assert all(finish(c, rid)['status'] == 'answered' for rid in [*pair, third])


def test_real_inprocess_tools_with_fake_model(tmp_path):
    setup_root(tmp_path)
    with TestClient(create_app(root=tmp_path, llm_factory=fake_model)) as c:
        rid = submit(c)['run_id']
        row = finish(c, rid)
        assert row['status'] == 'answered'
        step = next(s for s in row['result']['state']['steps'] if s['tool'] == 'run_sql')
        assert step['ok']
        assert c.get(f"/api/runs/{rid}/results/{step['result_ref']}").json()['rows']


def test_worker_error_hides_credentials(monkeypatch, tmp_path):
    setup_root(tmp_path)
    secret = 'some-secret-value'
    monkeypatch.setenv('DEEPSEEK_API_KEY', secret)
    def failing(model):
        raise RuntimeError(secret)

    with TestClient(create_app(root=tmp_path, llm_factory=failing)) as c:
        rejected = c.post('/api/runs', json={**BODY, 'question': secret})
        assert rejected.status_code == 422 and secret not in rejected.text
        rid = submit(c)['run_id']
        row = finish(c, rid)
        assert row['error'] == row['error_type'] == 'RuntimeError'
        assert row['error_category'] == 'agent'
        assert secret not in c.get('/api/runs/' + rid).text
        assert secret not in c.get(f'/api/runs/{rid}/events').text


def test_m2_limits_cors_and_warning(client, tmp_path):
    for value, status in [(600, 202), (601, 422)]:
        assert client.post('/api/runs', json={**BODY, 'config': {'max_seconds': value}}).status_code == status
    assert client.options('/api/runs', headers={'Origin': 'http://127.0.0.1:5173',
                          'Access-Control-Request-Method': 'POST'}).status_code == 200
    rid = submit(client)['run_id']
    row = finish(client, rid)
    path = tmp_path / 'runs' / row['agent_session_dir'] / 'tool_calls.jsonl'
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b''.join([*lines[:1], b'{broken}\n', *lines[1:3], b'[]\n', *lines[3:]]))
    stream = client.get(f'/api/runs/{rid}/events').text
    assert 'event: warning' in stream and 'event: done' in stream
    frames = [(name, json.loads(data[6:])) for name, data in
              (frame.splitlines() for frame in stream.strip().split('\n\n'))]
    assert [d['seq'] for name, d in frames if name == 'event: warning'] == [2, 5]
    assert [d['phase'] for name, d in frames if name == 'event: tool_call'] == [
        'prepare', 'prepare', 'prepare', 'execute', 'check']


@pytest.mark.parametrize('opt_in,retained', [('1', True), ('0', False)])
def test_tracing_opt_in(tmp_path, monkeypatch, opt_in, retained):
    import os
    monkeypatch.setenv('LANGFUSE_SECRET_KEY', 'sample')
    monkeypatch.setenv('DEMO_LANGFUSE', opt_in)
    with TestClient(create_app(root=tmp_path)):
        assert ('LANGFUSE_SECRET_KEY' in os.environ) == retained


def test_demo_paths(tmp_path, monkeypatch):
    from server.dev import fake_app
    setup_root(tmp_path)
    monkeypatch.setenv('DEMO_LANGFUSE', '1')
    monkeypatch.setenv('LANGFUSE_SECRET_KEY', 'sample')
    with TestClient(fake_app(tmp_path)) as c:
        assert c.get('/api/meta').json()['fake']
        parent = submit(c, model='demo', question='最近卖得好的车有哪些？')['run_id']
        assert finish(c, parent)['status'] == 'clarification_needed'
        path = f'/api/runs/{parent}/clarify'
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: c.post(path, json={'answer': '最近 30 天'}), range(2)))
        assert sorted(r.status_code for r in replies) == [202, 409]
        rid = next(r.json()['run_id'] for r in replies if r.status_code == 202)
        row = finish(c, rid)
        assert row['status'] == 'answered'
        state = row['result']['state']
        assert '2015-06-22' in state['answer']['time_range_used']
        chart = next(s for s in state['steps'] if s['tool'] == 'make_chart')
        filename = json.loads(chart['summary'])['chart_path'].split('/')[-1]
        assert c.get(f'/api/runs/{rid}/charts/{filename}').content.startswith(b'\x89PNG')
        ref = chart['args']['result_ref']
        assert c.get(f'/api/runs/{rid}/results/{ref}').json()['rows'][0]['deals'] == state['answer']['key_numbers'][0]['value']
        for question, expected in [('近 90 天的成交量', 'answered'), ('演示错误', 'error')]:
            run = submit(c, model='demo', question=question)['run_id']
            assert finish(c, run)['status'] == expected


@pytest.mark.parametrize('seconds,category', [(2, 'budget'), (120, 'network')])
def test_last_exception_metadata(tmp_path, monkeypatch, seconds, category):
    from evals import run as evaluation
    setup_root(tmp_path)
    retry = evaluation.retry_network
    monkeypatch.setattr(evaluation, 'retry_network', lambda op, **kw: retry(op, sleep=lambda _: None, **kw))

    class Offline:
        def complete_json(self, *args):
            raise ConnectionError('private-network-message')

    with TestClient(create_app(root=tmp_path, llm_factory=lambda _: Offline(), tool_factory=LoggedTools)) as c:
        row = finish(c, submit(c, config={'max_seconds': seconds})['run_id'])
        for record in (row, row['result']['state']):
            assert record['error_category'] == category
            assert record['error_type'] == 'ConnectionError'
        assert 'private-network-message' not in json.dumps(row)

def test_migrate_existing_run_metadata(tmp_path):
    from server.store import History
    store = History(tmp_path / 'legacy.db')
    store.start()
    _, ids = store.create('历史', 'demo', [{}, {}])
    with store.connect() as db:
        db.execute('ALTER TABLE runs DROP COLUMN error_type')
        db.execute('ALTER TABLE runs DROP COLUMN error_category')
        db.execute("UPDATE runs SET status='error', error='RuntimeError' WHERE id=?", (ids[0],))
        db.execute("UPDATE runs SET status='budget_exceeded' WHERE id=?", (ids[1],))
    store.start()
    store.start()
    assert [(store.run(i)['error_category'], store.run(i)['error_type']) for i in ids] == [
        ('agent', 'RuntimeError'), ('budget', None)]

def test_missing_tool_log_does_not_consume_phase(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from server import main
    def broken(*args):
        raise RuntimeError('no tool row')
    client = SimpleNamespace(store=SimpleNamespace(directory=tmp_path), call=broken)
    recorder = main.PhaseRecorder(client)
    monkeypatch.setattr(main, 'ensure_config', lambda: {'metadata': {'langgraph_node': 'plan'}})
    with pytest.raises(RuntimeError):
        recorder.call('metrics_lookup', {})
    client.call = lambda *_: (tmp_path / 'tool_calls.jsonl').write_text('{"tool":"run_sql"}\n')
    monkeypatch.setattr(main, 'ensure_config', lambda: {'metadata': {'langgraph_node': 'execute'}})
    recorder.call('run_sql', {})
    assert (tmp_path / 'phases.jsonl').read_text().splitlines() == ['"execute"']
