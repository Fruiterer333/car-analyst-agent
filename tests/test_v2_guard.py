"""车辆拍卖领域 SQL 守卫标注语料、确定性变异和耗时检查。"""

import json
from pathlib import Path
import re
import time

import numpy as np
import pytest

from dataset.v2_guard import SQLGuard
from tools.errors import ToolError
from v2_matrix import queries
from v2_small_db import golden_v2

ROOT = Path(__file__).resolve().parents[1]
CASES = [json.loads(line) for line in (Path(__file__).parent / 'fixtures/v2_guard/cases.jsonl').read_text(encoding='utf-8').splitlines()]


@pytest.fixture(scope='module')
def guard():
    instance = SQLGuard()
    yield instance
    instance.close()


@pytest.mark.parametrize('case', CASES, ids=[case['id'] for case in CASES])
def test_labelled_query(guard, case):
    issues = guard.check(case['sql'])
    if case['label'] == 'ok':
        assert issues == [], (case, issues)
    else:
        assert case['label'] in {item['rule'] for item in issues}, (case, issues)


@pytest.mark.parametrize('expression,expected', [
    ('AVG(v.year)', ['R4']),
    ('SUM(v.year)', ['R4']),
    ('COUNT(DISTINCT l.lot_id)', []),
    ('COUNT(DISTINCT v.vin)', []),
])
def test_fanout_propagation_and_distinct_keys(guard, expression, expected):
    sql = (f'SELECT {expression} FROM auction_lots l JOIN vehicles v ON l.vin=v.vin '
           'JOIN inspections i ON LOWER(i.vin)=v.vin')
    assert [item['rule'] for item in guard.check(sql)] == expected


@pytest.mark.parametrize('expression,expected', [
    ('COUNT(*)', []),
    ('COUNT(v.year)', ['R4']),
    ('COUNT(DISTINCT v.year)', ['R4']),
    ('MEDIAN(v.year)', ['R4']),
    ('COUNT(DISTINCT v.vin)', []),
])
def test_column_aggregates_and_row_count_use_separate_risks(guard, expression, expected):
    sql = f'SELECT {expression} FROM auction_lots l JOIN vehicles v ON l.vin=v.vin'
    assert [item['rule'] for item in guard.check(sql)] == expected


def test_row_count_keeps_reverse_join_warning(guard):
    sql = 'SELECT COUNT(*) FROM vehicles v JOIN auction_lots l ON l.vin=v.vin'
    assert [item['rule'] for item in guard.check(sql)] == ['R4']


def mutations(sqls):
    result = []
    for sql in sqls:
        match = re.search(r' INNER JOIN auction_lots l ON d\.lot_id = l\.lot_id', sql)
        if not match:
            continue
        for name, replacement in [
            ('missing_on', ' INNER JOIN auction_lots l'),
            ('wrong_pair', ' INNER JOIN auction_lots l ON d.deal_id = l.lot_id'),
            ('comma', ', auction_lots l'),
            ('cross', ' CROSS JOIN auction_lots l'),
            ('using', ' INNER JOIN auction_lots l USING (deal_id)'),
        ]:
            result.append(dict(kind=name, sql=sql[:match.start()] + replacement + sql[match.end():]))
        if len(result) >= 40:
            return result
    raise ValueError('可变异关联不足')


@pytest.fixture(scope='module')
def matrix(golden_v2):
    return queries(golden_v2)


@pytest.mark.parametrize('index', range(40))
def test_deterministic_mutant(guard, matrix, index):
    mutant = mutations(matrix)[index]
    try:
        issues = guard.check(mutant['sql'])
    except ToolError as error:
        assert error.kind == 'syntax_error' and mutant['kind'] == 'missing_on'
    else:
        assert any(item['rule'] in ('R2', 'R3') for item in issues), mutant


def test_matrix_has_no_errors_or_warnings(guard, matrix):
    assert len(matrix) == 1130
    assert [(sql, issues) for sql in matrix if (issues := guard.check(sql))] == []


def test_latency_and_detection_report(guard, matrix):
    durations = []
    for sql in [*matrix, *(case['sql'] for case in CASES)]:
        start = time.perf_counter()
        guard.check(sql)
        durations.append((time.perf_counter() - start) * 1000)
    missed = []
    for mutant in mutations(matrix):
        try:
            detected = any(item['severity'] == 'error' for item in guard.check(mutant['sql']))
        except ToolError as error:
            detected = error.kind == 'syntax_error'
        if not detected:
            missed.append(mutant)
    result = dict(query_count=len(durations), p50_ms=float(np.percentile(durations, 50)),
                  p95_ms=float(np.percentile(durations, 95)), max_ms=max(durations),
                  mutant_count=40, detected=40-len(missed), missed=missed)
    print('GUARD_REPORT ' + json.dumps(result, ensure_ascii=False))
    assert result['p95_ms'] < 50
    assert result['detected'] / 40 >= .95


def test_locked_parser_and_syntax_error(guard):
    assert guard.parse('SELECT * FROM vehicles')['error'] is False
    with pytest.raises(ToolError) as error:
        guard.check('SELECT FROM')
    assert error.value.kind == 'syntax_error'
