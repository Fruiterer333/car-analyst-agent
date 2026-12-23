"""车辆拍卖领域自校验的时间过滤作用域。"""
import pytest

from agent.checks import metric_consistency_v2
from agent.models_v2 import DraftAnswerV2
from dataset.v2_layer import load_layer


@pytest.mark.parametrize('suffix,accepted', [
    ("WHERE d.status = 'completed' AND CAST(d.deal_date AS DATE) BETWEEN DATE '2015-01-01' AND DATE '2015-01-31'", True),
    ("WHERE d.status = 'completed' AND (d.deal_date >= DATE '2015-01-01')", True),
    ("WHERE d.status = 'completed'", False),
    ("WHERE d.status = 'completed' /* d.deal_date */", False),
    ("WHERE d.status = 'completed' -- d.deal_date\n", False),
    ("WHERE d.status = 'completed' AND 'd.deal_date' <> ''", False),
    ("WHERE d.status = 'completed' HAVING MAX(d.deal_date) > DATE '2015-01-01'", False),
    ("WHERE d.status = 'completed' ORDER BY MAX(d.deal_date)", False),
    ("WHERE d.status = 'completed' AND EXISTS (SELECT d.deal_date)", False),
    ("WHERE d.status = 'completed' AND d.deal_date_extra IS NOT NULL", False),
])
def test_time_column_must_be_in_where(suffix, accepted):
    sql = 'SELECT COUNT(*) AS value, MAX(d.deal_date) AS latest_date FROM deals d ' + suffix
    draft = DraftAnswerV2(conclusion='已计算。', key_numbers=[], metrics_used=['deal_count'], sql_used=[sql],
                          time_start='2015-01-01',
                          time_end=None if "(d.deal_date >= DATE '2015-01-01')" in suffix else '2015-01-31')
    assert (not metric_consistency_v2(draft, [], load_layer())) is accepted


def test_time_filter_accepts_base_table_alias():
    sql = "SELECT COUNT(*) AS value FROM deals sales WHERE sales.status = 'completed' AND CAST(sales.deal_date AS DATE) BETWEEN DATE '2015-01-01' AND DATE '2015-01-31'"
    draft = DraftAnswerV2(conclusion='已计算。', key_numbers=[], metrics_used=['deal_count'], sql_used=[sql],
                          time_start='2015-01-01', time_end='2015-01-31')
    assert not metric_consistency_v2(draft, [], load_layer())
