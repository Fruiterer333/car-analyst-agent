"""车辆拍卖领域离线评分链路与错误口径门槛。"""
import json
from pathlib import Path

import pytest

from evals.v2_oracle import run_gates

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def gates():
    return run_gates(output=str(ROOT / 'reports/v2/offline_test_gates'))


def test_gold_deterministic(gates):
    assert gates['gold']['passed']
    assert gates['gates']['gold']
    assert all(row['reference_consistent'] for row in gates['oracle'])
    assert gates['gold']['hashes'][0] == gates['gold']['hashes'][1]
    assert gates['gold']['summaries'][0]['success'] == 148


def test_oracle_complete(gates):
    assert len(gates['oracle']) == 122
    assert all(row['scores']['correct'] for row in gates['oracle'])
    assert max(row['seconds'] for row in gates['oracle']) < 60
    assert gates['real_model_calls'] == 0


def test_references_have_no_guard_issues(gates):
    assert len(gates['reference_guard']) == 122
    assert all(not row['issues'] for row in gates['reference_guard'])


@pytest.mark.parametrize('task_id', [f'q{i:03}' for i in range(71, 87)])
def test_each_trap_changes_score(gates, task_id):
    row = next(row for row in gates['traps'] if row['task_id'] == task_id)
    assert row['exceeds_tolerance']
    if row['requires_join_detection']:
        assert row['join_detected']


def test_join_detection_threshold(gates):
    assert gates['gates']['join_detection'] >= .95


@pytest.mark.parametrize('name,rejected', [('control', False), ('missing_time_filter', True),
                                          ('auction_time', True), ('time_only_in_select', True)])
def test_self_check_observed_behavior(gates, name, rejected):
    # 日期仅出现在投影中不能作为时间过滤证据。
    row = next(row for row in gates['self_check'] if row['name'] == name)
    assert row['rejected'] is rejected
    if name == 'time_only_in_select':
        assert [item['check'] for item in row['issues']] == ['missing_time_filter']
        assert row['issues'][0]['severity'] == 'fail'
    elif name == 'control':
        assert row['issues'] == []
