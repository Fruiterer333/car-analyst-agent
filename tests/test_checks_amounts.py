"""车辆拍卖领域合计金额和单笔价格的范围边界。"""
import json
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
import pandas as pd

from agent.checks import value_range, value_range_v2
from agent.models_v2 import DraftAnswerV2
from evals.schema import load_tasks


def answer(sql, value=900000, name='金额', unit='USD', ref='r_00000001'):
    return DraftAnswerV2(conclusion='已计算', time_start='2015-01-01', time_end='2015-01-31',
        metrics_used=[], sql_used=[sql], key_numbers=[dict(name=name, value=value, unit=unit,
                                                        result_ref=ref, sample_size=100)])


def reader(rows, columns=('value',)):
    frame = pd.DataFrame(rows, columns=columns)
    return lambda ref: frame


def step(sql, ref='r_00000001', ok=True):
    return SimpleNamespace(tool='run_sql', ok=ok, result_ref=ref, args={'sql': sql})


@pytest.mark.parametrize('expression', ['SUM(buyer_fee + seller_fee)', 'SUM(hammer_price)',
    'SUM(buyer_fee) + SUM(seller_fee)', 'CAST(SUM(buyer_fee) AS DOUBLE)', 'COALESCE(SUM(buyer_fee), 0)'])
@pytest.mark.parametrize('value', [50, 900000])
def test_total_amount_is_not_single_price(expression, value):
    sql = f'SELECT {expression} AS value FROM deals'
    draft = answer(sql, value)
    assert value_range_v2(draft, [step(sql)], reader([[value]])) == []
    assert value_range_v2(answer(sql, value, name='不同名称'), [step(sql)], reader([[value]])) == []
    assert value_range(draft)[0]['check'] == 'value_range'


@pytest.mark.parametrize('sql', [
    'SELECT hammer_price FROM deals',
    'SELECT AVG(hammer_price) FROM deals',
    'SELECT MEDIAN(hammer_price) FROM deals',
    'SELECT MAX(hammer_price) FROM deals',
    'SELECT SUM(hammer_price)/COUNT(*) FROM deals',
    "SELECT hammer_price FROM deals /* SUM(hammer_price) */",
    "SELECT 'SUM(hammer_price)' FROM deals",
    'SELECT hammer_price, (SELECT SUM(buyer_fee) FROM deals) AS total FROM deals',
    'SELECT hammer_price FROM deals WHERE EXISTS (SELECT SUM(buyer_fee) FROM deals)',
    'SELECT broken(',
])
def test_single_price_and_unrelated_sum_still_fail(sql):
    assert value_range_v2(answer(sql, name='合计'), [step(sql)], reader([[900000]]))[0]['severity'] == 'fail'


@pytest.mark.parametrize('value,valid', [(99, False), (100, True), (250000, True), (250001, False)])
def test_single_price_bounds_unchanged(value, valid):
    sql = 'SELECT hammer_price FROM deals'
    assert (not value_range_v2(answer(sql, value), [step(sql)])) is valid


def test_grouped_total_and_mixed_projection():
    grouped = 'SELECT region AS label, SUM(buyer_fee) AS value FROM deals GROUP BY region'
    assert value_range_v2(answer(grouped, name='西区'), [step(grouped)], reader([['西区', 900000]], ['label', 'value'])) == []
    mixed = 'SELECT SUM(buyer_fee) AS total, AVG(hammer_price) AS average FROM deals'
    assert value_range_v2(answer(mixed, name='total'), [step(mixed)], reader([[900000, 800000]], ['total', 'average'])) == []
    assert value_range_v2(answer(mixed, value=800000, name='average'), [step(mixed)], reader([[900000, 800000]], ['total', 'average']))


def test_each_number_uses_its_own_successful_result_reference():
    total = 'SELECT SUM(buyer_fee) AS value FROM deals'
    price = 'SELECT hammer_price FROM deals'
    draft = answer(total)
    assert value_range_v2(draft, [step(total, ref='r_00000002'), step(price)], reader([[900000]]))
    assert value_range_v2(draft, [step(total, ok=False)], reader([[900000]]))
    assert value_range_v2(draft, [], reader([[900000]]))
    assert value_range_v2(answer(total, unit='ratio', value=6), [step(total)], reader([[900000]]))


@pytest.mark.parametrize('expression', [
    'CAST(COALESCE(SUM(price), 0) AS DOUBLE)',
    'COALESCE(CAST(SUM(price) AS DOUBLE), CAST(0 AS DOUBLE))',
    '(COALESCE(SUM(price), 0) + CAST(SUM(fee) AS DOUBLE)) / (2 + 3)',
    '-COALESCE(SUM(price), 0)',
    'COALESCE(SUM(price), SUM(fee), 0)',
])
def test_nested_wrappers_propagate_sum_origin(expression):
    sql = f'SELECT {expression} AS value FROM deals'
    assert value_range_v2(answer(sql), [step(sql)], reader([[900000]])) == []


@pytest.mark.parametrize('expression', [
    'COALESCE(price, 0)', 'AVG(price)', 'MAX(price)', 'MIN(price)',
    'COALESCE(CAST(price AS DOUBLE), 0)',
    'COALESCE(AVG(price), 0)', 'CAST(MAX(price) AS DOUBLE)',
    'COALESCE(MIN(price), 0) * 2',
    'COALESCE(SUM(fee), price)', 'SUM(fee) + MAX(price)',
    'COALESCE(SUM(price) / COUNT(*), 0)',
    'CAST(0 AS DOUBLE) + 900000',
])
@pytest.mark.parametrize('value', [99, 250001])
def test_non_total_origins_keep_single_price_range(expression, value):
    sql = f'SELECT {expression} AS value FROM deals'
    assert value_range_v2(answer(sql, value), [step(sql)])[0]['severity'] == 'fail'


def test_all_reference_amounts_have_no_range_false_positives():
    root = Path(__file__).resolve().parents[1]
    tasks = [task for task in load_tasks(root / 'evals/tasks_v2') if getattr(task.gold, 'reference_sql', None)]
    assert len(tasks) == 122
    checked = 0
    with duckdb.connect(str(root / 'data/car_auction_v2.duckdb'), read_only=True, config={'threads': 1}) as conn:
        for task in tasks:
            details = json.loads(task.notes)
            if details['unit'] != 'USD':
                continue
            sql = task.gold.reference_sql
            frame = conn.execute(sql).fetchdf()
            rows = list(frame.itertuples(index=False, name=None))
            for row in rows:
                value = row[-1]
                if value is not None:
                    assert value_range_v2(answer(sql, value, str(row[0])), [step(sql)], lambda ref: frame) == [], task.task_id
            checked += 1
    assert checked > 0
