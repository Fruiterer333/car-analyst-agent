"""车辆拍卖领域多表服务、历史与离线流程验收。"""

import json
import shutil
import sqlite3

from fastapi.testclient import TestClient
import pytest

from agent.llm import FakeLLM
from agent.models import ClarifyDecision, Plan
from agent.models_v2 import DraftAnswerV2
from dataset.v2_layer import load_layer
from server.dev import DemoLLM
from server.main import ROOT, create_app
from server.store import History
from tools.client import ToolClient
from test_server import setup_root, finish
from v2_small_db import make_database


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.delenv('DATASET', raising=False)
    setup_root(tmp_path)
    shutil.copytree(ROOT / 'semantic_v2', tmp_path / 'semantic_v2')
    make_database(tmp_path / 'data/car_auction_v2.duckdb')
    return tmp_path


class ScoreModel:
    last_error = None

    def __init__(self, model):
        self.sql = ''
        self.ref = None

    def complete_json(self, system, user, schema):
        from agent.llm import Usage
        if schema is ClarifyDecision:
            value = dict(needs_clarification=False, request=None)
        elif schema is Plan:
            value = dict(tasks=['查询车况'], lookup_terms=['avg_condition'])
        else:
            assert schema is DraftAnswerV2
            value = dict(conclusion='平均车况为四分。', key_numbers=[dict(name='车况', value=4, unit='score_5',
                         sample_size=60, result_ref=self.ref)], metrics_used=['avg_condition'], sql_used=[self.sql],
                         time_start='2015-01-01', time_end='2015-04-01')
        return schema.model_validate(value), Usage(input_tokens=1, output_tokens=1)

    def chat_with_tools(self, messages, tools):
        from agent.llm import LLMReply, Usage
        replies = [json.loads(m['content']) for m in messages if m['role'] == 'tool']
        if not replies:
            calls = [dict(id='compile', name='compile_metric_sql', args=dict(metric='avg_condition'))]
        elif len(replies) == 1:
            self.sql = replies[0]['sql']
            calls = [dict(id='query', name='run_sql', args=dict(sql=self.sql))]
        else:
            self.ref = replies[-1]['result_ref']
            calls = []
        return LLMReply(content='', tool_calls=calls), Usage(input_tokens=1, output_tokens=1)


@pytest.mark.parametrize('setting', ['v1', 'v2'])
def test_service_default_dataset(root, monkeypatch, setting):
    monkeypatch.setenv('DATASET', setting)
    with TestClient(create_app(root=root, fake=True, llm_factory=DemoLLM)) as client:
        assert client.app.state.dataset_profile.name == setting
        meta = client.get('/api/meta').json()
        assert meta.get('dataset', 'v1') == setting
        assert client.get('/api/health').status_code == 200


def test_multitable_real_tools_and_semantic_path(root):
    observations = []
    class Factory:
        @classmethod
        def for_profile(cls, profile, **kwargs):
            client = ToolClient.for_profile(profile, **kwargs)
            observations.append((kwargs['semantic_path'], client.call('describe_schema', {}), client.tool_schemas()))
            return client
    with TestClient(create_app(root=root, fake=True, llm_factory=DemoLLM, tool_factory=Factory)) as client:
        posted = client.post('/api/runs', json=dict(question='成交量', model='demo', dataset='v2'))
        assert posted.status_code == 202
        row = finish(client, posted.json()['run_id'])
        assert row['status'] == 'answered', row
        assert row['dataset'] == 'v2' and row['result']['state']['check']['passed']
    assert observations[0][0] == str(root / 'semantic_v2/metrics.yaml')
    assert len(observations[0][1]['tables']) == 8
    assert 'compile_metric_sql' in [s['function']['name'] for s in observations[0][2]]


def test_score_save_history_sse_followup_and_compare(root):
    with TestClient(create_app(root=root, llm_factory=ScoreModel)) as client:
        posted = client.post('/api/runs', json=dict(question='车况', model='deepseek', dataset='v2')).json()
        row = finish(client, posted['run_id'])
        assert row['status'] == 'answered', row
        assert row['result']['state']['answer']['key_numbers'][0]['unit'] == 'score_5'
        assert row['followup_candidate']['eligible']
        events = client.get(f"/api/runs/{row['id']}/events").text
        assert 'score_5' in events and '"dataset": "v2"' in events
        entries = client.get(f"/api/sessions/{posted['session_id']}").json()['runs']
        assert entries[0]['dataset'] == 'v2'
        follow = client.post('/api/runs', json=dict(question='沿用车况', model='deepseek', dataset='v2',
                            session_id=posted['session_id'], context_run_id=row['id']))
        assert follow.status_code == 202
        second = finish(client, follow.json()['run_id'])
        assert second['status'] == 'answered' and second['context_snapshot']['dataset'] == 'v2'
        assert second['context_snapshot']['time']['field'] == 'inspected_at'
        rejected = client.post('/api/runs', json=dict(question='追问', model='deepseek', dataset='v1',
                              session_id=posted['session_id'], context_run_id=row['id']))
        assert rejected.status_code == 409 and '数据集' in rejected.text
        compare = client.post('/api/compare', json=dict(question='车况', model='deepseek', dataset='v2', configs=[{}, {}]))
        assert compare.status_code == 202
        for rid in compare.json()['run_ids']:
            assert finish(client, rid)['result']['state']['answer']['key_numbers'][0]['unit'] == 'score_5'


def test_old_history_dataset_migration(root):
    history = History(root / 'old.db')
    history.start()
    _, ids = history.create('旧问题', 'fake', [{}])
    history.update(ids[0], "status='answered'")
    with history.connect() as db:
        db.execute('ALTER TABLE runs DROP COLUMN dataset')
    history.start()
    assert history.rows('SELECT dataset FROM runs')[0]['dataset'] == 'v1'
    assert 'dataset' not in history.run(ids[0])


@pytest.mark.parametrize('route', ['/api/meta', '/api/metrics', '/api/data/weekly', '/api/data/dimensions/model'])
def test_catalog_and_data_dataset_selection(root, route):
    with TestClient(create_app(root=root, fake=True)) as client:
        response = client.get(route, params={'dataset': 'v2'})
        assert response.status_code == 200, response.text
        if route == '/api/metrics':
            value = response.json()
            assert len(value['tables']) == 8 and value['relationships'] and len(value['time_fields']) == 3
        elif route == '/api/meta':
            assert response.json()['dataset'] == 'v2'


def test_missing_multitable_database(root, monkeypatch):
    (root / 'data/car_auction_v2.duckdb').unlink()
    monkeypatch.setenv('DATASET', 'v2')
    with pytest.raises(ValueError, match='v2 库缺失') as error:
        with TestClient(create_app(root=root, fake=True)):
            pass
    assert 'python -m data.v2.generate' in str(error.value)
    monkeypatch.setenv('DATASET', 'v1')
    with TestClient(create_app(root=root, fake=True)) as client:
        assert client.get('/api/health').status_code == 200
        rejected = client.post('/api/runs', json=dict(question='问题', model='demo', dataset='v2'))
        assert rejected.status_code == 503 and 'v2 库缺失' in rejected.text


def test_offline_rejects_followup(root):
    with TestClient(create_app(root=root, fake=True, llm_factory=DemoLLM)) as client:
        result = client.post('/api/runs', json=dict(question='问题', model='demo', dataset='v2', context_run_id='x'))
        assert result.status_code == 409 and '离线演示不支持追问' in result.text
