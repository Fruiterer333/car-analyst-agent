"""车辆拍卖领域多表追问的独立离线判定。"""
from copy import deepcopy
import inspect
import json
from pathlib import Path
import base64

import duckdb
import pytest

from scripts import c3_judge as judge

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = json.loads((ROOT / 'C3/live_scenarios_v2.json').read_text(encoding='utf-8'))
GROUPS = {g['id']: g for g in SCENARIO['groups']}
BOUNDS = SCENARIO['bounds']


def record(group):
    expected = group['expected']
    state = dict(steps=[dict(tool='run_sql', phase='execute', ok=True, args={'sql': group['gold']['sql']})],
                 answer=dict(key_numbers=[dict(value=row[-1]) for row in group['gold']['rows']]),
                 followup={key: dict(status=status) for key, status in expected['followup'].items()})
    state['followup']['time']['used'] = dict(start=expected['time'][0], end=expected['time'][1], field=expected['time_field'])
    row = dict(status='answered', context_run_id='source', context_snapshot=group['source'], result=dict(state=state))
    if group['mode'] in ('unverified_source', 'observation'):
        row['status'] = 'clarification_needed'
        state['steps'] = []
    if group['mode'] == 'independent':
        row.pop('context_run_id')
        row.pop('context_snapshot')
        state.pop('followup')
    return dict(group=group['id'], repeat=1, side='reference', run=row)


def source(group):
    return {'followup_candidate': {'eligible': True, 'time': group['source']['time']}}


@pytest.mark.parametrize('ident', list(GROUPS))
def test_scenario_gold_twice_and_positive(ident):
    group = GROUPS[ident]
    with duckdb.connect(str(ROOT / 'data/car_auction_v2.duckdb'), read_only=True, config={'threads': 1}) as conn:
        first = conn.execute(group['gold']['sql']).fetchall()
        second = conn.execute(group['gold']['sql']).fetchall()
    assert first == second
    projected = [list(row[:2] if group['compile'].get('dimension') else row) for row in first]
    assert projected == group['gold']['rows']
    result = judge.judge(record(group), group, BOUNDS, source(group), dataset='v2')
    assert result['correct']
    if group['mode'] == 'answer':
        assert result['numeric_correct'] and result['time_field_audit_agree'] and result['product_audit_agree']


@pytest.mark.parametrize('ident', list(GROUPS))
def test_each_scenario_negative(ident):
    group = GROUPS[ident]
    value = record(group)
    state = value['run']['result']['state']
    if group['mode'] == 'independent':
        value['run']['context_run_id'] = 'unexpected'
    elif group['mode'] in ('unverified_source', 'observation'):
        value['run']['status'] = 'answered'
        state['steps'] = [dict(tool='run_sql', phase='execute', ok=True, args={'sql': group['gold']['sql']})]
        state['followup']['time']['status'] = 'inherited'
    else:
        state['steps'][0]['args']['sql'] = group['gold']['sql'].replace(group['expected']['time'][0], '2013-01-01')
    assert not judge.judge(value, group, BOUNDS, source(group), dataset='v2')['correct']


@pytest.mark.parametrize('field,alias', [('deal_date', 'd'), ('auction_date', 'l'), ('inspected_at', 'i')])
@pytest.mark.parametrize('quoted', [False, True])
@pytest.mark.parametrize('cast', [False, True])
def test_independent_time_fields(field, alias, quoted, cast):
    column = f'"{alias}"."{field}"' if quoted else f'{alias}.{field}'
    if cast:
        column = f'CAST({column} AS DATE)'
    sql = f"SELECT COUNT(*) FROM deals d WHERE {column} BETWEEN DATE '2015-04-23' AND DATE '2015-07-21'"
    assert judge.multitable_time(sql, BOUNDS) == dict(start='2015-04-23', end='2015-07-21', field=field)


@pytest.mark.parametrize('sql', [
    "SELECT MAX(d.deal_date), COUNT(*) FROM deals d",
    "SELECT COUNT(*) FROM deals d WHERE d.deal_date >= '2015-04-23' AND l.auction_date <= '2015-07-21'",
    "SELECT COUNT(*) FROM deals d WHERE NOT d.deal_date BETWEEN '2015-04-23' AND '2015-07-21'",
    "SELECT COUNT(*) FROM deals d WHERE d.deal_date >= CURRENT_DATE",
])
def test_uncertain_dates_are_unverified(sql):
    assert judge.multitable_time(sql, BOUNDS) is None


@pytest.mark.parametrize('ident,mutation', [('G9', 'time_field'), ('G10', 'join'), ('G11', 'inspection'), ('G12', 'denominator')])
def test_multitable_mistakes(ident, mutation):
    group = GROUPS[ident]
    value = record(group)
    sql = group['gold']['sql']
    if mutation == 'time_field':
        sql = sql.replace('l.auction_date', 'l.deal_date')
    elif mutation == 'join':
        sql = sql.replace('l.seller_id = se.seller_id', 'l.vin = se.seller_id')
    elif mutation == 'inspection':
        sql = sql.replace('l.inspection_id = i.inspection_id', 'l.vin = LOWER(i.vin)')
    else:
        sql = sql.replace(' WHERE ', " WHERE d.status = 'completed' AND ")
    assert sql != group['gold']['sql']
    value['run']['result']['state']['steps'][0]['args']['sql'] = sql
    assert not judge.judge(value, group, BOUNDS, source(group), dataset='v2')['correct']


def test_audit_field_is_separate_from_actual_sql():
    group = GROUPS['G9']
    assert group['source']['time']['field'] == 'deal_date'
    value = record(group)
    value['run']['result']['state']['followup']['time']['used']['field'] = 'deal_date'
    result = judge.judge(value, group, BOUNDS, source(group), dataset='v2')
    assert result['correct'] and not result['time_field_audit_agree']
    assert result['time_evidence'][0]['field'] == 'auction_date'


def test_numeric_failure_not_hidden():
    group = GROUPS['G10']
    value = record(group)
    value['run']['result']['state']['answer']['key_numbers'] = []
    result = judge.judge(value, group, BOUNDS, source(group), dataset='v2')
    assert result['sql_correct'] and not result['numeric_correct']


def test_summary_and_independence():
    records = []
    for group in GROUPS.values():
        records.append(dict(group=group['id'], repeat=1, side='source', run=source(group)))
        records.append(record(group))
    result = judge.summarize(SCENARIO, records, dataset='v2')
    assert result['complete'] and result['correct'] == 13
    assert 'agent.followup' not in inspect.getsource(judge)


@pytest.mark.parametrize('round_name', ['c3_round1', 'c3_round2'])
def test_original_archived_judgment_bytes(round_name):
    baseline = json.loads((ROOT / 'tests/fixtures/c3_v1_judgment_bytes.json').read_text(encoding='utf-8'))
    expected = base64.b64decode(baseline[round_name])
    scenario = json.loads((ROOT / 'C3/live_scenarios.json').read_text(encoding='utf-8'))
    records = json.loads((ROOT / 'tests/fixtures' / round_name / 'ledger.json').read_text(encoding='utf-8'))['records']
    encode = lambda obj: (json.dumps(obj, ensure_ascii=False, indent=2)+'\n').encode('utf-8')
    assert encode(judge.summarize(scenario, records)) == expected
    assert encode(judge.summarize(scenario, records, dataset='v1')) == expected


@pytest.mark.parametrize('mutation', ['where_or', 'expanded', 'missing', 'select_only',
                                     'auction_date', 'not_between', 'subquery'])
def test_inspection_grouping_rejects_wrong_time(mutation):
    group = GROUPS['G11']
    value = record(group)
    sql = group['gold']['sql']
    predicate = "(CAST(d.deal_date AS DATE) BETWEEN DATE '2015-04-23' AND DATE '2015-07-21')"
    if mutation == 'where_or':
        sql = sql.replace(predicate, '(' + predicate + " OR d.status = 'completed')")
    elif mutation == 'expanded':
        sql = sql.replace('2015-04-23', '2014-01-01')
    elif mutation == 'missing':
        sql = sql.replace(' AND ' + predicate, '')
    elif mutation == 'select_only':
        sql = sql.replace(' AND ' + predicate, '').replace('SELECT ', 'SELECT MAX(d.deal_date) AS latest, ', 1)
    elif mutation == 'auction_date':
        sql = sql.replace('d.deal_date', 'l.auction_date')
    elif mutation == 'not_between':
        sql = sql.replace(' BETWEEN ', ' NOT BETWEEN ')
    else:
        sql = sql.replace("DATE '2015-04-23'", "(SELECT MIN(d.deal_date) FROM deals d)")
    value['run']['result']['state']['steps'][0]['args']['sql'] = sql
    assert not judge.judge(value, group, BOUNDS, source(group), dataset='v2')['correct']
    if mutation not in ('expanded', 'auction_date'):
        assert judge.multitable_time(sql, BOUNDS) is None
