"""SPARSE-01 日期边界提示；使用固定数据及假只读查询。"""
import pytest
from evals import gold_checks as checks


@pytest.fixture
def sparse(monkeypatch):
    monkeypatch.setattr(checks, 'query', lambda *args, **kwargs: [(7,)])
    return [{'start': '2015-02-28', 'end': '2015-03-02'}]


@pytest.mark.parametrize('expression,start,end,days', [
    ("sale_date >= DATE '2015-02-01' AND sale_date <= DATE '2015-02-28'", '2015-02-01', '2015-02-28', 1),
    ("sale_date > DATE '2015-02-27' AND sale_date < DATE '2015-03-03'", '2015-02-28', '2015-03-02', 3),
    ("sale_date BETWEEN DATE '2015-02-28' AND DATE '2015-03-02'", '2015-02-28', '2015-03-02', 3),
    ("s.sale_date <= DATE '2015-03-02' AND s.sale_date >= DATE '2015-02-28'", '2015-02-28', '2015-03-02', 3),
])
def test_closed_and_open_ranges(sparse, expression, start, end, days):
    found = checks.sparse_overlaps('SELECT * FROM sales_enriched s WHERE ' + expression, sparse, 'unused')
    assert len(found) == 1
    assert f'{start}～{end}' in found[0] and f'重叠 {days} 天' in found[0]


@pytest.mark.parametrize('expression', [
    "sale_date >= DATE '2015-02-01' AND sale_date < DATE '2015-02-28'",
    "sale_date > DATE '2015-03-02' AND sale_date <= DATE '2015-03-31'",
    "sale_date BETWEEN DATE '2015-01-01' AND DATE '2015-01-31'",
])
def test_no_overlap(sparse, expression):
    assert checks.sparse_overlaps('SELECT * FROM sales_enriched WHERE ' + expression, sparse, 'unused') == []


def test_two_intervals(sparse):
    sql = "SELECT * FROM sales_enriched WHERE (sale_date >= DATE '2015-02-01' AND sale_date <= DATE '2015-02-28') OR (sale_date > DATE '2015-03-01' AND sale_date < DATE '2015-03-04')"
    found = checks.sparse_overlaps(sql, sparse, 'unused')
    assert len(found) == 2
    assert '2015-02-01～2015-02-28' in found[0]
    assert '2015-03-02～2015-03-03' in found[1]


@pytest.mark.parametrize('where', [
    "sale_date >= DATE '2015-02-01'",
    "sale_date >= DATE '2015-02-01' OR sale_date <= DATE '2015-02-28'",
    "a.sale_date >= DATE '2015-02-01' AND b.sale_date <= DATE '2015-02-28'",
    "sale_date >= DATE '2015-03-02' AND sale_date < DATE '2015-03-01'",
    "sale_date >= DATE '2015-02-01' AND sale_date >= DATE '2015-02-02' AND sale_date <= DATE '2015-03-01'",
])
def test_unpaired_warning_in_review(sparse, where):
    task = dict(category='L1', gold=dict(type='value', value=1, reference_sql='SELECT 1 WHERE ' + where))
    notes = checks.check_task(task, 'unused', sparse)
    assert any(level == '提示' and '日期' in text for level, text in notes)


def test_ignore_comments_and_strings(sparse):
    sql = "SELECT 'sale_date >= DATE ''2015-02-01''' FROM sales_enriched -- sale_date <= DATE '2015-02-28'"
    assert checks.sparse_overlaps(sql, sparse, 'unused') == []


@pytest.mark.parametrize('where', [
    "DATE'2015-02-27' < s.sale_date AND DATE'2015-03-03' > s.sale_date",
    "s.sale_date BETWEEN DATE'2015-02-28' AND DATE'2015-03-02'",
])
def test_literal_forms(sparse, where):
    found = checks.sparse_overlaps(where, sparse, 'unused')
    assert len(found) == 1 and '2015-02-28～2015-03-02' in found[0]


@pytest.mark.parametrize('where,reason', [
    ("sale_date NOT BETWEEN DATE'2015-02-28' AND DATE'2015-03-02'", 'NOT'),
    ("NOT (sale_date >= DATE'2015-02-28' AND sale_date <= DATE'2015-03-02')", 'NOT'),
    ("sale_date >= DATE'2015-02-01' AND sale_date < DATE'2015-02-01' + INTERVAL 1 MONTH", 'INTERVAL'),
    ("sale_date BETWEEN DATE'2015-02-01' AND DATE'2015-02-01' + INTERVAL 1 MONTH", 'INTERVAL'),
])
def test_unsupported_interval_reason(where, reason):
    ranges, warnings = checks.date_intervals(where)
    assert not ranges
    assert any('无法' in warning and reason in warning for warning in warnings)
    assert all('区间为空' not in warning for warning in warnings)
