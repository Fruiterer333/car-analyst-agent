"""车辆拍卖领域多表追问的时间、指标与数据集边界。"""

from copy import deepcopy
import json

import pytest

from agent.followup import context_block, matched_metrics, parse_time, resolve, snapshot, time_evidence, unsafe_time
from agent.models import AgentConfig
from agent.run import run_agent
from agent.llm import FakeLLM
from test_followup import state as original_state

BOUNDS = dict(data_min_date='2014-01-01', data_max_date='2015-07-21', time_fields=json.dumps({
    'deal_date': {'min': '2014-01-01'}, 'auction_date': {'min': '2013-12-31'},
    'inspected_at': {'min': '2013-12-22'}}))


def state(sql=None):
    sql = sql or "SELECT COUNT(*) FROM deals d WHERE d.status = 'completed' AND CAST(d.deal_date AS DATE) BETWEEN DATE '2015-04-23' AND DATE '2015-07-21'"
    result = original_state(sql)
    result['data_context'] = BOUNDS
    return result


@pytest.mark.parametrize('column,field', [('d.deal_date', 'deal_date'), ('l.auction_date', 'auction_date'),
    ('i.inspected_at', 'inspected_at'), ('"d"."deal_date"', 'deal_date'),
    ('"l"."auction_date"', 'auction_date'), ('"i"."inspected_at"', 'inspected_at')])
@pytest.mark.parametrize('cast', [False, True])
def test_time_fields_and_cast(column, field, cast):
    expression = f'CAST({column} AS DATE)' if cast else column
    sql = f"SELECT COUNT(*) FROM deals WHERE {expression} BETWEEN DATE '2015-04-23' AND DATE '2015-07-21'"
    interval, reason, filtered = parse_time(sql, BOUNDS, profile='v2')
    assert interval == dict(start='2015-04-23', end='2015-07-21', field=field)
    assert reason is None and filtered


@pytest.mark.parametrize('field,minimum', [('deal_date', '2014-01-01'), ('auction_date', '2013-12-31'), ('inspected_at', '2013-12-22')])
def test_field_specific_lower_bound(field, minimum):
    interval, reason, _ = parse_time(f"SELECT COUNT(*) FROM deals WHERE {field} <= '2015-07-21'", BOUNDS, profile='v2')
    assert reason is None and interval['start'] == minimum and interval['field'] == field


def test_two_fields_are_unverified():
    sql = "SELECT COUNT(*) FROM deals d JOIN auction_lots l ON d.lot_id=l.lot_id WHERE d.deal_date >= '2015-04-23' AND l.auction_date <= '2015-07-21'"
    assert parse_time(sql, BOUNDS, profile='v2') == (None, 'multiple_ranges', True)
    result = snapshot('source', '问题', state(sql), profile='v2')
    assert result['time'] is None and dict(item='time', reason='multiple_ranges') in result['unverified']


@pytest.mark.parametrize('filtered', [False, True])
def test_metric_matching_requires_completed(filtered):
    sql = 'SELECT COUNT(*) FROM deals d' + (" WHERE d.status = 'completed'" if filtered else '')
    names = [m['name'] for m in matched_metrics(state(sql), profile='v2')]
    assert ('deal_count' in names) == filtered


def test_snapshot_records_dataset_field_and_metric_label():
    snap = snapshot('source', '成交量', state(), profile='v2')
    assert snap['dataset'] == 'v2' and snap['time']['field'] == 'deal_date'
    assert snap['time']['label'] == '最近 90 天'
    assert snap['metric']['id'] == 'deal_count'
    current = state(); current['followup_context'] = snap
    text = context_block(current)
    assert '成交量（deal_count）' in text
    result = resolve(current, profile='v2')
    assert result['time']['status'] == 'inherited'
    assert result['time']['used']['field'] == 'deal_date'
    assert result['metric']['status'] == 'inherited'


@pytest.mark.parametrize('source,current', [('v1', 'v2'), ('v2', 'v1')])
@pytest.mark.parametrize('operation', ['unsafe', 'resolve', 'run'])
def test_cross_dataset_context_rejected(source, current, operation):
    snap = snapshot('source', '问题', state(), profile='v2') if source == 'v2' else snapshot('source', '问题', original_state())
    current_state = state(); current_state['followup_context'] = snap
    with pytest.raises(ValueError, match='数据集.*不一致'):
        if operation == 'unsafe':
            unsafe_time(current_state, profile=current)
        elif operation == 'resolve':
            resolve(current_state, profile=current)
        else:
            run_agent('追问', AgentConfig(model='fake'), lambda *args: None, FakeLLM([]),
                      tool_schemas=[], followup_context=snap, profile=current)


def test_default_snapshot_has_no_dataset_key():
    assert 'dataset' not in snapshot('source', '问题', original_state())


@pytest.mark.parametrize('probe', ["SELECT * FROM regions WHERE state_cn='示例州'",
                                   'SELECT DISTINCT v.model FROM vehicles AS v LIMIT 5'])
@pytest.mark.parametrize('probe_first', [True, False])
def test_source_time_ignores_only_dimension_probes(probe, probe_first):
    current = state()
    current['steps'].insert(0 if probe_first else 1, dict(current['steps'][0], index=7, args={'sql': probe}))
    snap = snapshot('source', '成交量', current, profile='v2')
    assert snap['time'] == dict(start='2015-04-23', end='2015-07-21', field='deal_date', label='最近 90 天', steps=[4])
    assert time_evidence(current, BOUNDS, profile='v2')[0] is None


@pytest.mark.parametrize('other', ["SELECT COUNT(*) FROM deals d WHERE d.status = 'completed'",
                                  'SELECT MAX(hammer_price) FROM deals', 'SELECT hammer_price FROM deals',
                                  "SELECT model FROM vehicles WHERE first_seen_date >= DATE '2015-01-01'",
                                  'SELECT state FROM regions ORDER BY COUNT(*)',
                                  "SELECT COUNT(*) FROM deals d WHERE d.deal_date >= '2015-06-01'",
                                  "SELECT r.state FROM regions r WHERE EXISTS (SELECT 1 FROM deals)"])
def test_other_queries_still_invalidate_source_time(other):
    current = state()
    current['steps'].append(dict(current['steps'][0], index=6, args={'sql': other}))
    assert time_evidence(current, BOUNDS, source=True, profile='v2')[0] is None


@pytest.mark.parametrize('sql', ['SELECT state FROM regions', 'SELECT MIN(d.deal_date) FROM deals d'])
def test_source_needs_a_date_filter(sql):
    current = state(sql)
    current['draft']['time_start'] = BOUNDS['data_min_date']
    current['answer']['time_range_used'] = '2014-01-01 至 2015-07-21（含两端）'
    assert time_evidence(current, BOUNDS, source=True, profile='v2') == (None, 'no_time_evidence')


@pytest.mark.parametrize('field,key', [('draft', 'time_start'), ('draft', 'time_end'), ('answer', 'time_range_used')])
def test_main_interval_must_match_both_reports(field, key):
    current = state()
    current['steps'].append(dict(current['steps'][0], index=6, args={'sql': 'SELECT state FROM regions'}))
    current[field][key] = '2015-02-01'
    assert time_evidence(current, BOUNDS, source=True, profile='v2') == (None, 'mismatch_with_draft')


@pytest.mark.parametrize('question,expected', [('AVG_HAMMER_PRICE', 'avg_hammer_price'), ('平均成交价是多少？', 'avg_hammer_price'),
                                               ('看看均价', 'avg_hammer_price'), ('请分析', None), ('均价和成交量呢？', None)])
def test_snapshot_disambiguates_only_named_metric(question, expected):
    current = state()
    args = current['steps'][0]['args']
    args['sql'] = args['sql'].replace('COUNT(*)', 'AVG(d.hammer_price), COUNT(*)')
    current['answer']['metrics_used'] = ['平均成交价', 'deal_count']
    snap = snapshot('source', question, current, profile='v2')
    if expected:
        assert snap['metric']['id'] == expected and snap['metric']['steps'] == [4]
    else:
        assert snap['metric'] is None and dict(item='metric', reason='ambiguous_metric') in snap['unverified']


def test_followup_projection_rule_is_v2_only():
    original = context_block(dict(followup_context={'source_run_id': 'source'}))
    current = context_block(dict(followup_context={'source_run_id': 'source', 'dataset': 'v2'}))
    legacy = '需要样本量时在同一条 SQL 里一并取出。'
    single = ('只查询本次所求指标本身，优先使用 compile_metric_sql 生成单指标主查询，不要额外附加未要求的样本量/计数/最值列，'
              '用户未要求按时间趋势分组时不要额外按日 GROUP BY。')
    assert legacy in original and '一并取出' not in current
    assert current == original.replace(legacy, single)


def test_missing_filter_not_inherited():
    current = state(); current['followup_context'] = snapshot('source', '问题', state(), profile='v2')
    current['steps'][0]['args']['sql'] = current['steps'][0]['args']['sql'].replace("d.status = 'completed' AND ", '')
    assert resolve(current, profile='v2')['metric']['status'] == 'not_used'


def test_model_clarification_remains_unforced():
    current = state(); current['followup_context'] = snapshot('source', '问题', state(), profile='v2')
    current['question'] = '去年同期呢？'
    assert unsafe_time(current, profile='v2')
    assert current['status'] == 'answered'
