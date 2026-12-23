"""追问条件的边界、拒绝规则及审计结果。"""
from copy import deepcopy

import pytest

from agent.followup import (context_block, definitions, parse_time,
                            resolve, snapshot, MAX_CONTEXT_CHARS)

BOUNDS = dict(data_min_date='2014-01-01', data_max_date='2015-07-21')


def state(sql=None, start='2015-04-23', end='2015-07-21', metric='deal_count'):
    sql = sql or "SELECT COUNT(*) FROM sales_enriched WHERE sale_date BETWEEN '2015-04-23' AND '2015-07-21'"
    return dict(question='那 Altima 呢？', clarification_answer=None, status='answered', data_context=BOUNDS,
                steps=[dict(phase='execute', ok=True, tool='run_sql', index=4, args=dict(sql=sql))],
                draft=dict(time_start=start, time_end=end),
                answer=dict(metrics_used=[metric], time_range_used=f'{start} 至 {end}（含两端）'))


def source():
    return snapshot('source', '不能进入模型的原问题', state())


@pytest.mark.parametrize('predicate,start,end', [
    ("sale_date BETWEEN '2015-04-23' AND '2015-07-21'", '2015-04-23', '2015-07-21'),
    ("s.sale_date >= DATE '2015-04-23' AND s.sale_date <= DATE '2015-07-21'", '2015-04-23', '2015-07-21'),
    ("sale_date > '2015-04-22' AND sale_date < '2015-07-22'", '2015-04-23', '2015-07-21'),
    ("sale_date >= CAST('2015-04-23' AS DATE)", '2015-04-23', '2015-07-21'),
    ("sale_date >= '2015-04-23'::DATE", '2015-04-23', '2015-07-21'),
    ("sale_date = '2015-04-23'", '2015-04-23', '2015-04-23'),
    ("sale_date <= '2015-04-23'", '2014-01-01', '2015-04-23'),
    ("sale_date >= DATE '2015-07-21' - INTERVAL '89 days'", '2015-04-23', '2015-07-21'),
    ("sale_date BETWEEN '2015-04-22' + INTERVAL '1 days' AND '2015-07-20' + INTERVAL '1 days'", '2015-04-23', '2015-07-21'),
    ("sale_date > '2015-07-21' - INTERVAL '90 days' AND sale_date < DATE '2015-07-21' + INTERVAL '1 days'", '2015-04-23', '2015-07-21'),
])
def test_literal_boundaries(predicate, start, end):
    value, reason, filtered = parse_time('SELECT COUNT(*) FROM sales_enriched WHERE '+predicate, BOUNDS)
    assert (value, reason, filtered) == (dict(start=start, end=end), None, True)


@pytest.mark.parametrize('sql', [
    "SELECT MAX(sale_date), MIN(sale_date), COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-04-23'",
    "SELECT s.sale_date, MAX(s.sale_date) FROM sales_enriched s WHERE s.sale_date >= '2015-04-23' GROUP BY s.sale_date",
])
def test_select_aggregate_is_not_predicate(sql):
    assert parse_time(sql, BOUNDS)[:2] == (dict(start='2015-04-23', end='2015-07-21'), None)


@pytest.mark.parametrize('sql', [
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= (SELECT MAX(sale_date) FROM sales_enriched)",
    "SELECT COUNT(*) FROM sales_enriched WHERE MAX(sale_date) >= '2015-04-23'",
    "SELECT COUNT(*) FROM sales_enriched HAVING MAX(sale_date) >= '2015-04-23'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= CURRENT_DATE",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= NOW()",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= some_date - INTERVAL '89 days'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= CAST('2015-07-21' AS DATE) - INTERVAL '89 days'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-07-21'::DATE - INTERVAL '89 days'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= DATE '2015-07-21' - INTERVAL '3 months'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-04-23' AND (state='fl' OR state='ca')",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-04-23' OR sale_date <= '2015-07-21'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date BETWEEN '2015-07-21' AND '2015-04-23'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_month = '2015-04-01'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_quarter = '2015Q1'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date IS NOT NULL",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-99-99'",
    "SELECT COUNT(*) FROM sales_enriched WHERE NOT sale_date >= '2015-04-23'",
    "SELECT COUNT(*) FROM sales_enriched WHERE NOT (sale_date >= '2015-04-23')",
    "SELECT COUNT(*) FROM sales_enriched WHERE NOT (sale_date BETWEEN '2015-04-23' AND '2015-07-21')",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date NOT BETWEEN '2015-04-23' AND '2015-07-21'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date NOT IN ('2015-04-23')",
    "SELECT COUNT(*) FILTER (WHERE sale_date >= '2015-04-23') FROM sales_enriched",
    "SELECT COUNT(*) FROM sales_enriched WHERE NOT (make='x' AND sale_date >= '2015-04-23')",
    "SELECT CASE WHEN sale_date < DATE '2014-12-15' THEN 1 ELSE 0 END FROM sales_enriched",
    "SELECT COUNT(*) FROM sales_enriched x JOIN sales_enriched y ON x.sale_date = y.sale_date",
    "SELECT COUNT(*) FROM sales_enriched x JOIN sales_enriched y ON (x.model=y.model) AND x.sale_date=y.sale_date",
    "SELECT COUNT(*) FROM sales_enriched x JOIN sales_enriched y ON x.model=y.model AND x.sale_date = y.sale_date WHERE x.sale_date >= '2015-04-23'",

])
def test_rejected_forms(sql):
    assert parse_time(sql, BOUNDS)[1] == 'unparsable_sql'
    assert snapshot('s', 'q', state(sql))['time'] is None


@pytest.mark.parametrize('predicate', [
    "sale_date BETWEEN '2015-01-01' AND '2015-02-01' AND sale_date BETWEEN '2015-06-01' AND '2015-07-01'",
    "sale_date >= '2015-01-01' AND sale_date >= '2015-02-01'",
])
def test_multiple_ranges(predicate):
    assert parse_time('SELECT COUNT(*) FROM sales_enriched WHERE '+predicate, BOUNDS)[1] == 'multiple_ranges'


@pytest.mark.parametrize('start,end,label', [
    ('2015-04-23', '2015-07-21', '最近 90 天'), ('2015-06-22', '2015-07-21', '最近 30 天'),
    ('2015-07-01', '2015-07-21', '本季度至今'), ('2015-04-01', '2015-06-30', '上个季度'),
    ('2014-01-01', '2015-07-21', '全部数据'), ('2015-05-01', '2015-06-01', None),
])
def test_labels(start, end, label):
    s = state(f"SELECT COUNT(*) FROM sales_enriched WHERE sale_date BETWEEN '{start}' AND '{end}'", start, end)
    assert snapshot('s', 'q', s)['time']['label'] == label


def test_no_date_requires_full_draft_and_answer():
    s = state('SELECT COUNT(*) FROM sales_enriched', start=BOUNDS['data_min_date'])
    assert snapshot('s', 'q', s)['time']['label'] == '全部数据'
    s['draft'] = {}
    assert snapshot('s', 'q', s)['unverified'][0]['reason'] == 'no_time_evidence'
    s = state('SELECT COUNT(*) FROM sales_enriched')
    assert snapshot('s', 'q', s)['unverified'][0]['reason'] == 'mismatch_with_draft'
    s = state(); s['answer']['time_range_used'] = '未知'
    assert snapshot('s', 'q', s)['unverified'][0]['reason'] == 'mismatch_with_draft'


def test_execute_success_only_and_consistency():
    s = state()
    s['steps'] += [dict(s['steps'][0], phase='check', args={'sql':'bad'}), dict(s['steps'][0], ok=False, args={'sql':'bad'})]
    assert snapshot('s', 'q', s)['time']['steps'] == [4]
    s['steps'].append(dict(s['steps'][0], index=7))
    assert snapshot('s', 'q', s)['time']['steps'] == [4, 7]
    s['steps'][-1]['args'] = {'sql':"SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-07-01'"}
    assert snapshot('s', 'q', s)['unverified'][0]['reason'] == 'multiple_ranges'


def test_metric_intersection_and_longest_expression():
    share = next(m for m in definitions()['metrics'] if m['name'] == 'share_of_deals')
    s = state(f"SELECT {share['sql']} FROM sales_enriched", metric='成交占比')
    assert snapshot('s', 'q', s)['metric']['id'] == 'share_of_deals'
    s = state('SELECT COUNT(*), AVG(selling_price) FROM sales_enriched')
    s['answer']['metrics_used'] = ['deal_count', '平均成交价']
    assert snapshot('s', 'q', s)['metric'] is None
    s['answer']['metrics_used'] = ['不存在']
    assert snapshot('s', 'q', s)['metric'] is None


@pytest.mark.parametrize('question,sql,status,expansion', [
    ('那 Altima 呢？', None, 'inherited', False),
    ('改成最近 30 天的均价', "SELECT AVG(selling_price) FROM sales_enriched WHERE sale_date >= '2015-06-22'", 'overridden', False),
    ('那 Altima 呢？', 'SELECT COUNT(*) FROM sales_enriched', 'not_used', True),
    ('那 Altima 呢？', "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-06-22'", 'not_used', False),
    ('那 Altima 呢？', "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= CURRENT_DATE", 'unknown', False),
])
def test_resolve_actual_sql(question, sql, status, expansion):
    s = state(sql); s.update(question=question, followup_context=source())
    result = resolve(s)
    assert result['time']['status'] == status
    assert result['time']['silent_expansion'] is expansion
    if status == 'overridden':
        assert result['metric']['status'] == 'overridden'


def test_pending_absent_unknown_metric_and_clarification_override():
    s = state(); s['followup_context'] = source(); s['steps'] = []
    assert resolve(s)['metric']['status'] == 'unknown'
    s['status'] = 'clarification_needed'
    assert resolve(s)['time']['status'] == 'pending'
    s['followup_context']['time'] = None
    assert resolve(s)['time']['status'] == 'absent'
    s = state("SELECT AVG(selling_price) FROM sales_enriched WHERE sale_date >= '2015-06-22'")
    s['followup_context'] = source()
    assert resolve(s)['metric']['status'] == 'not_used'
    s['clarification_answer'] = '最近30天的均价'
    assert resolve(s)['time']['status'] == 'overridden'
    assert resolve(s)['metric']['status'] == 'overridden'


def test_block_is_bounded_and_contains_no_old_evidence():
    s = state(); s['followup_context'] = source()
    before = deepcopy(s)
    text = context_block(s)
    assert len(text) <= MAX_CONTEXT_CHARS
    assert '不能进入模型的原问题' not in text and 'SELECT COUNT(*)' not in text
    assert s == before


@pytest.mark.parametrize('sql', [
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-04-23' AND odometer IS NOT NULL",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date BETWEEN '2015-04-23' AND '2015-07-21' AND make NOT IN ('a','b')",
    "SELECT COUNT(*) FROM sales_enriched WHERE NOT (make='x') AND sale_date >= '2015-04-23'",
    "SELECT CASE WHEN sale_date < DATE '2014-12-15' THEN 1 ELSE 0 END FROM sales_enriched WHERE sale_date >= '2015-04-23'",
])
def test_unrelated_not_and_select_case_preserve_where(sql):
    assert parse_time(sql, BOUNDS) == (dict(start='2015-04-23', end='2015-07-21'), None, True)


def test_unfiltered_count_remains_full_data():
    assert parse_time('SELECT COUNT(*) FROM sales_enriched', BOUNDS) == (
        dict(start=BOUNDS['data_min_date'], end=BOUNDS['data_max_date']), None, False)


@pytest.mark.parametrize('question,supplement,explicit', [
    ('那 Altima 呢？',None,False),('改成最近30天呢？',None,True),
    ('那 Altima 呢？','最近30天',True),
])
def test_second_round_context_only_current_conditions(question,supplement,explicit):
    s=state();s.update(question=question,clarification_answer=supplement,followup_context=source())
    before=deepcopy(s);text=context_block(s)
    assert '必须重新取数' not in text
    assert '不要另查' in text and '除非用户明确要求对比' in text
    assert '同一条 SQL' in text
    assert ('沿用时间范围：' in text) is not explicit
    assert ('上一轮时间范围（仅供参考' in text) is explicit
    assert len(text)<=1000 and s==before


@pytest.mark.parametrize('question,supplement,sql,status,used', [
    ('平均成交价呢？',None,'COUNT(*) AS deal_count, AVG(selling_price)','overridden','avg_deal_price'),
    ('那加利福尼亚州呢？',None,'COUNT(*), AVG(selling_price)','inherited',None),
    ('成交量和平均成交价',None,'COUNT(*), AVG(selling_price)','inherited',None),
    ('平均成交价呢？',None,'AVG(selling_price)','overridden','avg_deal_price'),
    ('平均成交价呢？',None,'MEDIAN(selling_price)','not_used','median_deal_price'),
    ('那 Altima 呢？','平均成交价','COUNT(*), AVG(selling_price)','overridden','avg_deal_price'),
    ('平均成交价和成交价中位数',None,'COUNT(*), AVG(selling_price), MEDIAN(selling_price)','overridden',None),
])
def test_second_round_explicit_metric_beats_sample_count(question,supplement,sql,status,used):
    s=state(f'SELECT {sql} FROM sales_enriched');s.update(question=question,clarification_answer=supplement,followup_context=source())
    result=resolve(s)['metric']
    assert result['status']==status and result['used']==used
