"""车辆拍卖领域查询作用域中的时间过滤。"""
import json
from pathlib import Path

import duckdb
import pytest

from agent.checks import metric_consistency_v2
from agent.models_v2 import DraftAnswerV2
from dataset.v2_layer import load_layer
from evals.schema import load_tasks

ROOT = Path(__file__).resolve().parents[1]
TIME = "CAST(d.deal_date AS DATE) BETWEEN DATE '2015-01-01' AND DATE '2015-01-31'"


def problems(sql, metric='deal_count'):
    draft = DraftAnswerV2(conclusion='已计算。', key_numbers=[], metrics_used=[metric],
                          sql_used=[sql], time_start='2015-01-01', time_end='2015-01-31')
    return metric_consistency_v2(draft, [], load_layer())


@pytest.mark.parametrize('sql', [
    f"WITH filtered AS (SELECT * FROM deals d WHERE d.status = 'completed' AND {TIME}) SELECT COUNT(*) FROM filtered",
    f"SELECT COUNT(*) FROM (SELECT * FROM deals d WHERE d.status = 'completed' AND {TIME}) filtered",
    f"SELECT COUNT(*) FROM deals d JOIN auction_lots l ON d.lot_id=l.lot_id AND {TIME} WHERE d.status = 'completed'",
])
def test_nested_and_join_time_filters(sql):
    assert problems(sql) == []


@pytest.mark.parametrize('sql', [
    "WITH projected AS (SELECT d.deal_date FROM deals d WHERE d.status = 'completed') SELECT COUNT(*) FROM projected",
    "SELECT COUNT(*) FROM (SELECT d.deal_date FROM deals d WHERE d.status = 'completed') projected",
    "SELECT COUNT(*), (SELECT MAX(d.deal_date) FROM deals d) FROM deals d WHERE d.status = 'completed'",
    "SELECT COUNT(*) FROM deals d WHERE d.status = 'completed' AND EXISTS (SELECT d.deal_date)",
])
def test_nested_projection_is_not_time_filter(sql):
    assert [item['check'] for item in problems(sql)] == ['missing_time_filter']


def test_reference_queries_have_no_false_positives():
    tasks = [task for task in load_tasks(ROOT / 'evals/tasks_v2') if getattr(task.gold, 'reference_sql', None)]
    assert len(tasks) == 122
    for task in tasks:
        metric = json.loads(task.notes)['compile']['metric']
        assert problems(task.gold.reference_sql, metric) == [], task.task_id


def test_matrix_queries_have_no_false_positives():
    with duckdb.connect(str(ROOT / 'data/car_auction_v2.duckdb'), read_only=True, config={'threads': 1}) as conn:
        assembly = load_layer().assembler(dict(conn.execute('SELECT * FROM meta').fetchall()), connection=conn)
    count = 0
    for metric in assembly.metrics:
        for dimension in [None, *assembly.dimensions]:
            for time_range in assembly.ranges:
                sql = assembly.compile_query(metric, dimension, time_range)['sql']
                if sql is not None:
                    assert problems(sql, metric) == [], (metric, dimension, time_range)
                    count += 1
    assert count == 1130


def test_scenario_queries_have_no_false_positives():
    groups = json.loads((ROOT / 'C3/live_scenarios_v2.json').read_text(encoding='utf-8'))['groups']
    assert len(groups) == 13
    for group in groups:
        assert problems(group['gold']['sql'], group['compile']['metric']) == [], group['id']
