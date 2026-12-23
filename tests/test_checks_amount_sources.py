"""车辆拍卖领域合计金额的结果值来源核对。"""
import pytest
import pandas as pd
from agent.checks import value_range_v2
from test_checks_amounts import answer, step

SQL = "SELECT r.region AS label, SUM(d.buyer_fee + d.seller_fee) AS value, COUNT(*) AS group_rows FROM deals d INNER JOIN auction_lots l ON d.lot_id = l.lot_id LEFT JOIN regions r ON l.state = r.state WHERE (d.status = 'completed') AND (CAST(d.deal_date AS DATE) BETWEEN DATE '2014-01-01' AND DATE '2015-07-21') GROUP BY r.region"
ROWS = [
    ('south', 167778270.35000005, 233403, '南部', 167778270.35),
    ('west', 84452136.18999997, 112027, '西部', 84452136.19),
    ('midwest', 77716815.96, 102316, '中西部', 77716815.96),
    ('northeast', 70223538.38, 92371, '东北部', 70223538.38),
    ('canada', 4405879.0, 5588, '加拿大', 4405879.0),
    ('territory', 1704800.75, 2660, '美国属地', 1704800.75),
]
REF = 'r_53cfd1cc'


def check(sql, value, frame, name='随意名称', ref=REF):
    calls = []
    def read(requested):
        calls.append(requested)
        assert requested == REF
        return frame
    issues = value_range_v2(answer(sql, value, name=name, ref=ref), [step(sql, REF)], read)
    return issues, calls


@pytest.mark.parametrize('row', ROWS)
@pytest.mark.parametrize('form', ['original', 'integer', 'one_percent'])
def test_observed_regional_revenue(row, form):
    frame = pd.DataFrame([r[:3] for r in ROWS], columns=['label', 'value', 'group_rows'])
    value = row[4] if form == 'original' else round(row[4]) if form == 'integer' else row[4] * 1.01
    issues, calls = check(SQL, value, frame, name=f'fee_revenue（{row[3]}）')
    assert bool(issues) is (form == 'one_percent')
    assert calls == [REF]


@pytest.mark.parametrize('name', ['total', 'price', '完全不同的名字'])
@pytest.mark.parametrize('value,blocked', [(900000, False), (800000, True), (700000, True)])
def test_sum_count_and_single_price_columns(name, value, blocked):
    sql = 'SELECT SUM(fee) AS total, COUNT(*) AS n, price FROM deals GROUP BY price'
    frame = pd.DataFrame([[900000, 700000, 800000]], columns=['total', 'n', 'price'])
    assert bool(check(sql, value, frame, name)[0]) is blocked


@pytest.mark.parametrize('other', [900000, 900000.1])
def test_ambiguous_sum_and_non_sum_match_is_not_exempt(other):
    sql = 'SELECT SUM(fee) AS total, price FROM deals GROUP BY price'
    frame = pd.DataFrame([[900000, other]], columns=['total', 'price'])
    assert check(sql, 900000, frame)[0][0]['severity'] == 'fail'


@pytest.mark.parametrize('expression', ['ROUND(SUM(fee), 0)', 'ROUND(COALESCE(CAST(SUM(fee) AS DOUBLE), 0), 2)'])
def test_round_propagates_sum_source(expression):
    sql = f'SELECT {expression}, COUNT(*) FROM deals'
    assert check(sql, 900000, pd.DataFrame([[900000, 30]]))[0] == []


@pytest.mark.parametrize('sql', [
    'SELECT ROUND(price, 0) FROM deals',
    'SELECT CASE WHEN COUNT(*) > 0 THEN SUM(fee) ELSE 0 END FROM deals',
    'WITH totals AS (SELECT SUM(fee) AS value FROM deals) SELECT value FROM totals',
    'SELECT value FROM (SELECT SUM(fee) AS value FROM deals) totals',
])
def test_unsupported_or_single_price_sources_stay_conservative(sql):
    assert check(sql, 900000, pd.DataFrame([[900000]]))[0]


def test_no_result_or_wrong_reference_cannot_exempt():
    frame = pd.DataFrame([[900000, 20]], columns=['value', 'group_rows'])
    sql = 'SELECT SUM(fee), COUNT(*) FROM deals'
    issues, calls = check(sql, 900000, frame, ref='r_00000002')
    assert issues and calls == []
    assert value_range_v2(answer(sql), [step(sql)])


def test_real_graph_reads_full_table_not_preview(tmp_path):
    from agent.graph import AgentNodes
    from agent.models import AgentConfig
    from agent.llm import FakeLLM
    from tools.result_store import ResultStore
    import time
    store = ResultStore('source', str(tmp_path))
    frame = pd.DataFrame([['other', 200000, 4]] * 60 + [['south', 900000, 5]], columns=['label', 'value', 'group_rows'])
    ref = store.save(frame)
    class Caller:
        def __init__(self):
            self.store = store
        def call(self, name, args):
            raise AssertionError('不得调用外部工具')
    nodes = AgentNodes(AgentConfig(model='fake'), Caller().call, FakeLLM([]), [], time.perf_counter(), profile='v2')
    assert value_range_v2(answer(SQL, ref=ref), [step(SQL, ref)], nodes.result_reader) == []
