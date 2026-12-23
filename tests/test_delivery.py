import copy
import json
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from scripts.import_evaluations import derive
from server import container
from server.main import create_app
from test_server import setup_root, finish
from server.dev import DemoLLM


def test_derived_archive_changes_only_matched_l3_rubric():
    rows = [dict(run_id='a', task_id='L3-01', scores={'correct': True, 'rubric': {'passed': True}},
                 eval_run='original', git_commit='old'),
            dict(run_id='b', task_id='L1-01', scores={'correct': True, 'rubric': None})]
    original = copy.deepcopy(rows)
    grades = [dict(run_id='a', task_id='L3-01', rubric={'passed': False})]
    result = derive(rows, grades)
    assert rows == original and result[0]['scores']['correct'] is True
    assert result[0]['scores']['rubric'] == {'passed': False}
    result[0]['scores']['rubric'] = original[0]['scores']['rubric']
    assert result == original
    with pytest.raises(ValueError):
        derive(rows, [dict(grades[0], run_id='missing')])
    with pytest.raises(ValueError):
        derive(rows, [dict(grades[0], task_id='L1-01')])


def test_container_defaults_offline_and_rejects_typo(monkeypatch):
    offline, live = Mock(), Mock()
    monkeypatch.setattr(container, 'fake_app', offline)
    monkeypatch.setattr(container, 'create_app', live)
    monkeypatch.delenv('DEMO_MODE', raising=False)
    container.application()
    offline.assert_called_once()
    live.assert_not_called()
    monkeypatch.setenv('DEMO_MODE', 'liv')
    with pytest.raises(ValueError):
        container.application()
    live.assert_not_called()
    monkeypatch.setenv('DEMO_MODE', 'live')
    container.application()
    live.assert_called_once()


def test_local_archives_and_embedded_logs_precede_main(tmp_path, monkeypatch):
    setup_root(tmp_path)
    import server.evaluation as evaluation
    monkeypatch.setattr(evaluation, 'main_checkout', lambda root: tmp_path / 'other')
    for key in ['DEMO_EVAL_RUNS', 'DEMO_EVAL_REPORTS', 'DEMO_TOOL_RUNS']:
        monkeypatch.delenv(key, raising=False)
    archive = tmp_path / 'runs/eval/imported'
    (archive / 'tools/r1').mkdir(parents=True)
    (archive / 'manifest.json').write_text(json.dumps({'tasks': [], 'models': ['deepseek'], 'configs': ['full']}))
    (archive / 'results.jsonl').write_text(json.dumps(dict(run_id='r1', task_id='L3-01', scores={'correct': True, 'rubric': {'passed': False}}, config={'model': 'deepseek'}, config_name='full'))+'\n')
    (archive / 'tools/r1/tool_calls.jsonl').write_text('{"tool":"run_sql","ok":true}\n')
    with TestClient(create_app(root=tmp_path)) as c:
        assert c.get('/api/eval/runs').json()[0]['name'] == 'imported'
        assert c.get('/api/eval/imported/records').json()['items'][0]['correct'] is False
        assert c.get('/api/eval/imported/records/r1').json()['tool_calls'][0]['tool'] == 'run_sql'


def test_offline_qa_and_clarification_use_real_readonly_tools(tmp_path):
    setup_root(tmp_path)
    with TestClient(create_app(root=tmp_path, llm_factory=DemoLLM, fake=True)) as c:
        first = c.post('/api/runs', json={'model': 'demo', 'question': '最近卖得好的车型有哪些？'}).json()
        row = finish(c, first['run_id'])
        assert row['status'] == 'clarification_needed'
        second = c.post(f"/api/runs/{first['run_id']}/clarify", json={'answer': '最近 30 天'}).json()
        row = finish(c, second['run_id'])
        assert row['status'] == 'answered' and row['cost_estimate'] == 0
        assert row['result']['state']['answer']['key_numbers']
