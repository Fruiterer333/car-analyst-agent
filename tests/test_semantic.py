"""语义定义、指标执行和时间窗口边界测试。"""
from datetime import date
from pathlib import Path
import sys

import duckdb
import pytest
import yaml
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from semantic.load import load_semantic
from semantic.time_ranges import resolve_time_range
# 共享构造数据 fixtures，仍只在临时目录建立单元测试库。
from test_build_db import rules, raw_csv, small_db


def test_load_formal_semantic_and_execute_every_metric(small_db):
    layer = load_semantic(ROOT / 'semantic/metrics.yaml')
    assert len(layer.metrics) == 11 and len(layer.dimensions) >= 13
    with duckdb.connect(str(small_db)) as con:
        columns = {r[0] for r in con.execute('DESCRIBE sales_enriched').fetchall()}
        assert all(d.column in columns for d in layer.dimensions)
        for metric in layer.metrics:
            sql = f'SELECT {metric.sql} AS value FROM sales_enriched'
            if metric.requires_group_by:
                sql += ' GROUP BY body_type'
            assert con.execute(sql).fetchall()
    assert all(m.default_time_range == 'all' for m in layer.metrics)


@pytest.mark.parametrize('problem', ['duplicate_synonym', 'duplicate_name', 'missing_field', 'bad_range', 'missing_section'])
def test_reject_invalid_semantic(tmp_path, problem):
    data = yaml.safe_load((ROOT / 'semantic/metrics.yaml').read_text(encoding='utf-8'))
    if problem == 'duplicate_synonym':
        data['dimensions'][0]['synonyms'] = data['metrics'][0]['synonyms'][:1]
    elif problem == 'duplicate_name':
        data['metrics'][1]['name'] = data['metrics'][0]['name']
    elif problem == 'missing_field':
        del data['metrics'][0]['sql']
    elif problem == 'bad_range':
        data['metrics'][0]['default_time_range'] = 'undefined'
    else:
        del data['time_ranges']
    path = tmp_path / 'bad.yaml'
    path.write_text(yaml.safe_dump(data), encoding='utf-8')
    with pytest.raises(ValidationError):
        load_semantic(path)


@pytest.mark.parametrize('end,name,start,stop', [
    ('2015-07-21', 'last_90_days', '2015-04-23', '2015-07-21'),
    ('2015-07-21', 'last_quarter', '2015-04-01', '2015-06-30'),
    ('2015-06-30', 'last_quarter', '2015-04-01', '2015-06-30'),
    ('2015-01-01', 'last_quarter', '2014-10-01', '2014-12-31'),
    ('2016-03-01', 'last_30_days', '2016-02-01', '2016-03-01'),
    ('2015-07-21', 'quarter_to_date', '2015-07-01', '2015-07-21'),
    ('2015-07-21', 'all', '2014-01-01', '2015-07-21'),
])
def test_time_ranges(end, name, start, stop):
    actual = resolve_time_range(name, dict(data_min_date='2014-01-01', data_max_date=end))
    assert actual == (date.fromisoformat(start), date.fromisoformat(stop))


def test_unknown_time_range():
    with pytest.raises(ValueError, match='未知'):
        resolve_time_range('bad', dict(data_min_date='2014-01-01', data_max_date='2015-07-21'))


def test_semantic_quality():
    layer = load_semantic(ROOT / 'semantic/metrics.yaml')
    # 13 个维度都有同义词；「车型」只留给 model。
    assert all(d.synonyms for d in layer.dimensions)
    assert [d.name for d in layer.dimensions if '车型' in d.synonyms] == ['model']
    # 每个指标的 notes 各不相同，不再是通用句子。
    notes = [m.notes for m in layer.metrics]
    assert len(set(notes)) == len(notes)
    assert all('缺失值按 SQL 定义处理' not in n for n in notes)
    by_name = {m.name: m for m in layer.metrics}
    assert '0.02 表示平均比市场估值高 2%' in by_name['premium_rate'].notes
    assert '999999' in by_name['avg_odometer'].notes
