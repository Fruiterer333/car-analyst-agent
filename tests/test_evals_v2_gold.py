"""车辆拍卖领域参考题的结构、确定性与独立结果核对。"""
from collections import Counter, defaultdict
import json
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

from dataset.v2_layer import load_layer
from evals.build_gold import build_gold, compute, question_key, query, verify_database
from evals.constraints import check_constraints
from evals.schema import load_tasks

ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / 'data/car_auction_v2.duckdb'
TASKS = load_tasks(ROOT / 'evals/tasks_v2')
NUMERIC = [t for t in TASKS if t.gold.type not in ('clarify', 'rubric')]


def normalized_sql(sql):
    return ''.join(sql.lower().split())


def test_question_distribution_and_uniqueness():
    counts = Counter(t.category for t in TASKS)
    assert counts == {'L1': 30, 'L2': 56, 'SYN': 36, 'AMB': 14, 'L3': 12}
    assert len({question_key(t.question) for t in TASKS}) == 148
    traps = [t for t in TASKS if any(x.startswith('trap:') for x in t.tags)]
    assert len(traps) == 16
    assert len({x for t in traps for x in t.tags if x.startswith('trap:')}) == 7
    assert sum('ref:hand' in t.tags for t in TASKS) >= len(TASKS) / 2
    forbidden = ('陷阱题：', '同义表达第', '问题 N', '方案 N', '题目序号')
    assert not any(word in t.question for t in TASKS for word in forbidden)
    assert all(t.expect_clarify for t in TASKS if t.category == 'AMB')


def test_sql_uniqueness_except_synonym_group():
    groups = defaultdict(list)
    for task in NUMERIC:
        groups[normalized_sql(task.gold.reference_sql)].append(task)
    for tasks in groups.values():
        if len(tasks) > 1:
            assert len(tasks) == 3
            assert {t.category for t in tasks} == {'SYN'}
            assert len({t.group_id for t in tasks}) == 1


def test_single_and_multiple_table_scopes():
    with duckdb.connect(':memory:') as parser:
        for task in TASKS:
            if task.category not in ('L1', 'L2'):
                continue
            tables = parser.get_table_names(task.gold.reference_sql)
            if task.category == 'L1':
                assert len(tables) == 1, task.task_id
            elif not any(tag.startswith('trap:') for tag in task.tags):
                assert len(tables) >= 2, task.task_id


def test_synonym_groups_and_split_parity():
    groups = defaultdict(list)
    for task in TASKS:
        number = int(task.task_id[1:])
        assert 'split:' + ('holdout' if number % 2 else 'tune') in task.tags
        if task.category == 'SYN':
            groups[task.group_id].append(task)
    assert len(groups) == 12
    for tasks in groups.values():
        assert len(tasks) == 3
        assert len({int(t.task_id[1:]) % 2 for t in tasks}) == 1
        assert len({normalized_sql(t.gold.reference_sql) for t in tasks}) == 1
    assert len({json.loads(ts[0].notes)['compile']['metric'] for ts in groups.values()}) == 12


@pytest.fixture(scope='module')
def assembly():
    with duckdb.connect(str(DATABASE), read_only=True, config={'threads': 1}) as conn:
        return load_layer().assembler(dict(conn.execute('SELECT * FROM meta').fetchall()), connection=conn)


@pytest.mark.parametrize('task', NUMERIC, ids=lambda t: t.task_id)
def test_reference_shape_and_independent_assembly(task, assembly):
    result = compute(task.gold, DATABASE, dataset='v2')
    details = json.loads(task.notes)
    if not details['expressible']:
        return
    compiled = assembly.compile_query(**details['compile'])
    assert compiled['sql'] is not None
    sql = compiled['sql']
    if task.gold.type == 'ranked_list':
        sql += f" ORDER BY value DESC, label ASC NULLS LAST LIMIT {details['rank_limit']}"
    assembled = query(sql, DATABASE, dataset='v2')
    if task.gold.type == 'value':
        assert result['value'] == pytest.approx(float(assembled[0][0]), rel=1e-10, abs=1e-12)
    elif task.gold.type == 'ranked_list':
        assert [r['label'] for r in result['items']] == [str(r[0]) for r in assembled if r[0] is not None]
    else:
        expected = {str(r[0]): float(r[1]) for r in assembled}
        actual = {r['label']: r['value'] for r in result['items']}
        assert actual == pytest.approx(expected, rel=1e-10, abs=1e-12)


def test_build_twice_byte_identical():
    directory = ROOT / 'reports/v2/gold_repeat'
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / 'input.jsonl'
    source.write_text(''.join(t.model_dump_json() + '\n' for t in TASKS), encoding='utf-8')
    outputs = [directory / name for name in ('first.jsonl', 'second.jsonl')]
    for output in outputs:
        stats = build_gold(source, output, DATABASE, directory, dataset='v2')
        assert stats['success'] == 148
        assert stats['duplicates'] == stats['failed'] == 0
    assert outputs[0].read_bytes() == outputs[1].read_bytes()


@pytest.mark.parametrize('destination', ['evals/tasks/forbidden.jsonl', 'elsewhere.jsonl'])
def test_output_restriction_precedes_database_access(destination, monkeypatch):
    monkeypatch.setattr('evals.build_gold.verify_database', lambda _: pytest.fail('不应访问数据库'))
    with pytest.raises(ValueError, match='输出必须位于'):
        build_gold('unused', ROOT / destination, DATABASE, dataset='v2')


def test_hash_mismatch_prevents_writing(tmp_path, monkeypatch):
    monkeypatch.setattr('data.v2.foundation.table_hash', lambda *_: 'different')
    with pytest.raises(ValueError, match='golden 不一致'):
        verify_database(DATABASE)


@pytest.mark.parametrize('sql', ['SELECT * FROM meta', 'SELECT * FROM sales_enriched', 'DELETE FROM deals', 'SELECT 1; SELECT 2'])
def test_reference_sql_rejects_non_business_queries(sql):
    with pytest.raises(ValueError):
        query(sql, DATABASE, dataset='v2')


@pytest.mark.parametrize('filtered', [False, True])
def test_metric_constraint_requires_completed(filtered):
    task = SimpleNamespace(constraints=['must_use_metric:deal_count'])
    sql = 'SELECT COUNT(*) FROM deals d' + (" WHERE d.status = 'completed'" if filtered else '')
    result = SimpleNamespace(state={'steps':[{'ok':True,'tool':'run_sql','args':{'sql':sql}}]})
    assert check_constraints(task, result, dataset='v2') == {'must_use_metric:deal_count': filtered}


def test_default_report_directory_is_isolated(monkeypatch, tmp_path):
    source = tmp_path / 'empty.jsonl'
    source.write_text('', encoding='utf-8')
    monkeypatch.setattr('evals.build_gold.verify_database', lambda _: {})
    writes = {}
    monkeypatch.setattr(Path, 'write_text', lambda path, text, **kwargs: writes.update({str(path): text}))
    monkeypatch.setattr(Path, 'mkdir', lambda *args, **kwargs: None)
    for dataset, expected in [('v1', 'reports/gold_build'), ('v2', 'reports/v2/gold_build')]:
        writes.clear()
        build_gold(source, ROOT / 'reports/v2/built.jsonl', dataset=dataset)
        assert f'{expected}/built_errors.md' in writes
        assert len(writes) == 2
