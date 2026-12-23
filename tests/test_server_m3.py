import json
from unittest.mock import patch

import duckdb

from fastapi.testclient import TestClient
from server.main import create_app
from test_server import setup_root


def test_archives(tmp_path, monkeypatch):
    setup_root(tmp_path)
    runs = tmp_path / 'saved/runs/eval'
    reports = tmp_path / 'saved/reports/eval'
    archive = runs / 'sample'
    archive.mkdir(parents=True)
    (reports / 'sample').mkdir(parents=True)
    monkeypatch.setenv('DEMO_EVAL_RUNS', str(runs))
    monkeypatch.setenv('DEMO_EVAL_REPORTS', str(reports))
    monkeypatch.setenv('DEMO_TOOL_RUNS', str(runs.parent))
    manifest = dict(args={'models': 'demo', 'configs': 'full,no_semantic'}, tasks=[
        dict(task_id='L1-01', category='L1', question='哪种车型？', gold={'type': 'value'}),
        dict(task_id='L2-01', category='L2')])
    (archive / 'manifest.json').write_text(json.dumps(manifest))
    base = dict(task_id='L1-01', run_id='first', config={'model': 'demo'}, config_name='full',
                scores={'correct': False}, failure_type='未完成', error_category='network')
    second = dict(base, task_id='L2-01', run_id='second', config_name='no_semantic', failure_type=None, scores={'correct': True})
    second.pop('error_category')
    (archive / 'results.jsonl').write_text('\n'.join(map(json.dumps, [base, second])))
    (reports / 'sample/summary.json').write_text('{"groups":[]}')
    (runs.parent / 'first').mkdir()
    (runs.parent / 'first/tool_calls.jsonl').write_text('{"tool":"run_sql","ok":true}')
    with TestClient(create_app(root=tmp_path)) as c:
        listed = c.get('/api/eval/runs').json()[0]
        assert listed['name'] == 'sample' and listed['task_count'] == 2 and listed['models'] == ['demo']
        assert c.get('/api/eval/sample/summary').json() == {'groups': []}
        url = '/api/eval/sample/records'
        page = c.get(url, params={'page': 2, 'page_size': 1}).json()
        assert page['total'] == 2 and page['items'][0]['error_category'] is None
        assert page['items'][0]['error_category_present'] is False
        for field, value in dict(category='L1', config='full', correct='false', failure_type='未完成',
                                 error_category='network').items():
            got = c.get(url, params={field: value}).json()
            assert [r['run_id'] for r in got['items']] == ['first']
        assert c.get(url + '?error_category=null').json()['items'][0]['run_id'] == 'second'
        assert c.get(url + '?page=0').status_code == 422
        detail = c.get(url + '/first').json()
        assert detail['task']['gold'] == {'type': 'value'} and detail['tool_calls'][0]['tool'] == 'run_sql'
        assert c.get(url + '/unknown').status_code == 404
        (reports / 'outside').symlink_to(tmp_path)
        for path in ('/api/eval/%2e%2e%2fconfig/summary', '/api/eval/outside/summary', url + '/%2e%2e%2ffirst'):
            assert c.get(path).status_code in (404, 422)


def test_weekly_and_dimensions(tmp_path):
    setup_root(tmp_path)
    with TestClient(create_app(root=tmp_path)) as c, patch('duckdb.connect', wraps=duckdb.connect) as connect:
        semantic = c.get('/api/data/dimensions/body_type').json()
        assert semantic['source'] == 'semantic' and {'value': 'SUV', 'label': 'SUV'} in semantic['values']
        assert connect.call_count == 0
        raw = c.get('/api/data/dimensions/model').json()
        assert raw['source'] == 'distinct' and len(raw['values']) == 50
        assert raw == c.get('/api/data/dimensions/model').json()
        assert connect.call_count == 1
        assert c.get('/api/data/dimensions/make').json()['source'] == 'distinct'
        assert connect.call_count == 2
        assert c.get('/api/data/dimensions/unknown').status_code == 404
        weeks = c.get('/api/data/weekly').json()
        assert weeks == c.get('/api/data/weekly').json()
        assert weeks[0]['week'] < weeks[-1]['week'] and any(w['count'] == 0 for w in weeks)
        assert connect.call_count == 3
        with duckdb.connect(str(tmp_path / 'data/car_sales.duckdb'), read_only=True) as db:
            assert sum(w['count'] for w in weeks) == db.execute('SELECT count(sale_date) FROM sales_enriched').fetchone()[0]

def test_failure_classification():
    from server.evaluation import failure_bucket

    legacy = dict(scores={'correct': False}, final={'caveats': ['plan 节点失败：OpenAIConnectionError: broken']})
    assert failure_bucket(legacy) == '基础设施失败（推断）'
    assert failure_bucket(dict(legacy, final={}, stop_reason='plan 节点失败：TimeoutError: timed out')) == '基础设施失败（推断）'
    assert failure_bucket(dict(legacy, error_type='LLMOutputError')) == '旧记录未分类'
    assert failure_bucket(dict(legacy, error_category=None)) == '未分类'
    assert failure_bucket(dict(legacy, error_category='agent')) == 'agent'
    assert failure_bucket(dict(legacy, error_category='network')) == '基础设施失败'
    assert failure_bucket(dict(legacy, scores={'rubric': {'judge_error': 'timeout'}})) == '基础设施失败'
    assert failure_bucket(dict(legacy, scores={'correct': True})) is None
