"""车辆拍卖领域分档查询的追问时间证据。"""
import json
from pathlib import Path

import pytest

from agent.followup import parse_time, resolve, snapshot
from test_followup import state

SCENARIO = json.loads((Path(__file__).resolve().parents[1] / 'C3/live_scenarios_v2.json').read_text(encoding='utf-8'))
GROUP = next(g for g in SCENARIO['groups'] if g['id'] == 'G11')
BOUNDS = SCENARIO['bounds']
SQL = GROUP['gold']['sql']


def test_grade_band_followup_inherits_time():
    previous = state(SQL, metric='avg_hammer_price')
    previous['data_context'] = BOUNDS
    saved = snapshot('grouped', '按车况档分组', previous, profile='v2')
    assert saved['time']['start'] == '2015-04-23'
    assert saved['time']['end'] == '2015-07-21'
    assert saved['time']['field'] == 'deal_date'
    current = state(SQL, metric='avg_hammer_price')
    current['question'] = '继续看各档均价'
    current['followup_context'] = saved
    result = resolve(current, profile='v2')
    assert result['time']['status'] == 'inherited'
    assert result['time']['used']['field'] == 'deal_date'
    assert result['metric']['status'] == 'inherited'


@pytest.mark.parametrize('change', ['where_or', 'nested_or', 'not', 'subquery', 'second_field'])
def test_grouped_time_still_rejects_uncertain_predicates(change):
    sql = SQL
    if change == 'where_or':
        sql = sql.replace(' WHERE ', " WHERE d.status = 'cancelled' OR ")
    elif change == 'nested_or':
        sql = sql.replace("(d.status = 'completed')", "(d.status = 'completed' OR d.status = 'cancelled')")
    elif change == 'not':
        sql = sql.replace(' BETWEEN ', ' NOT BETWEEN ')
    elif change == 'subquery':
        sql = sql.replace("DATE '2015-04-23'", '(SELECT MIN(deal_date) FROM deals)')
    else:
        sql = sql.replace(' WHERE ', " WHERE l.auction_date >= DATE '2015-04-23' AND ")
    value, reason, _ = parse_time(sql, BOUNDS, profile='v2')
    assert value is None and reason


def test_literal_or_does_not_become_an_operator():
    sql = SQL.replace("'无检测'", "'OR'")
    value, reason, _ = parse_time(sql, BOUNDS, profile='v2')
    assert reason is None and value['start'] == '2015-04-23'


def test_projection_subquery_or_remains_unparsable():
    sql = "SELECT (SELECT COUNT(*) FROM deals d WHERE d.deal_date BETWEEN DATE '2015-04-23' AND DATE '2015-07-21' OR d.status='x')"
    assert parse_time(sql, BOUNDS, profile='v2') == (None, 'unparsable_sql', True)


@pytest.mark.parametrize('task_id,start,end,field', [
    ('q040', '2014-01-01', '2015-07-21', 'deal_date'),
    ('q069', '2014-01-01', '2015-07-21', 'deal_date'),
    ('q071', '2015-04-23', '2015-07-21', 'deal_date'),
    ('q072', '2015-04-01', '2015-06-30', 'auction_date'),
    ('q085', '2015-02-01', '2015-02-28', 'deal_date'),
])
def test_grade_band_reference_time(task_id, start, end, field):
    from evals.schema import load_tasks
    tasks = load_tasks(Path(__file__).resolve().parents[1] / 'evals/tasks_v2')
    task = next(task for task in tasks if task.task_id == task_id)
    assert parse_time(task.gold.reference_sql, BOUNDS, profile='v2') == (
        dict(start=start, end=end, field=field), None, True)
