"""车辆拍卖领域多表场景驱动的离线验证。"""
import json
from pathlib import Path

import pytest

from scripts.c3_live_acceptance import BudgetStop, Ledger, execute_plan, load_frozen, main
from test_c3_acceptance import MemoryTransport

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = json.loads((ROOT / 'C3/live_scenarios_v2.json').read_text(encoding='utf-8'))


class Transport(MemoryTransport):
    def call(self, path, body=None):
        if path == '/meta?dataset=v2':
            return dict(fake=False, models={'deepseek': {'configured': True}}, dataset='v2',
                        data_min_date=SCENARIO['bounds']['data_min_date'], data_max_date=SCENARIO['bounds']['data_max_date'])
        return super().call(path, body)


def test_multitable_plan_does_not_connect(monkeypatch, capsys):
    monkeypatch.setattr('scripts.c3_live_acceptance.Http', lambda *a: pytest.fail('不得联网'))
    main(['--dataset', 'v2'])
    plan = json.loads(capsys.readouterr().out)
    assert plan['dataset'] == 'v2' and len(plan['groups']) == 13
    assert plan['runs'] == 74 and plan['max_cost_cny'] == 3


def test_multitable_requests_and_all_groups(tmp_path):
    transport = Transport()
    records = execute_plan(SCENARIO, transport, tmp_path / 'out', sleep=lambda _: None, dataset='v2')
    assert len(transport.bodies) == 74
    assert {row['group'] for row in records} == {g['id'] for g in SCENARIO['groups']}
    assert all(body['dataset'] == 'v2' for body in transport.bodies)
    assert sum(bool(body.get('context_run_id')) for body in transport.bodies) == 24
    independent = [row for row in records if row['group'] == 'G6']
    assert len(independent) == 2 and all(not row['run'].get('context_run_id') for row in independent)


def test_configurable_cost_stops_and_records_reason(tmp_path):
    transport = Transport()
    with pytest.raises(BudgetStop, match='1e-06'):
        execute_plan(SCENARIO, transport, tmp_path / 'out', sleep=lambda _: None, dataset='v2', max_cost_cny=.000001)
    assert len(transport.bodies) == 1
    assert '1e-06' in json.loads((tmp_path / 'out/stopped.json').read_text(encoding='utf-8'))['detail']


@pytest.mark.parametrize('limit', [-1, float('inf'), float('nan')])
def test_invalid_limits(limit):
    with pytest.raises(ValueError, match='费用上限'):
        Ledger({'input': 2, 'output': 8}, limit)


def test_multitable_file_validation():
    with pytest.raises(ValueError, match='多表场景'):
        load_frozen(ROOT / 'C3/live_scenarios.json', dataset='v2')


def test_multitable_live_still_requires_authorization(monkeypatch):
    monkeypatch.setattr('scripts.c3_live_acceptance.Http', lambda *a: pytest.fail('不得联网'))
    with pytest.raises(SystemExit):
        main(['--dataset', 'v2', '--live', '--max-cost-cny', '1'])
