"""TERM-01：卖方类型的新旧中文称呼均可用于回答。"""
import json
from pathlib import Path

import duckdb
import pytest

from agent.models import AgentResult
from evals.build_gold import build_gold
from evals.graders import grade
from evals.schema import load_tasks, read_jsonl


TASKS = Path(__file__).resolve().parents[1] / 'evals' / 'tasks'


def response(conclusion, *numbers):
    answer = {'conclusion': conclusion, 'key_numbers': [{'value': n} for n in numbers]}
    return AgentResult(status='answered', state={'answer': answer}, latency_s=0, tokens=0)


@pytest.mark.parametrize('name', ['租车公司', '租赁公司'])
def test_l1_121_rental_name(name):
    task = next(t for t in load_tasks(TASKS / 'l1_new.jsonl') if t.task_id == 'L1-121')
    result = response(f'依次是金融机构、其他、{name}、车商、厂商。')
    assert grade(task, result).correct


@pytest.fixture
def rental_wins(tmp_path):
    # 真实题库的赢家是车商。让 rental 在小样本中胜出以覆盖同一道题的别名分支。
    db = tmp_path / 'sample.duckdb'
    with duckdb.connect(str(db)) as con:
        con.execute("""
            CREATE TABLE sales_enriched AS
            SELECT DATE '2015-02-01' AS sale_date, *
            FROM (VALUES ('rental', 1.2), ('dealer', 0.8), ('finance', 0.9))
                AS sales(seller_type, premium_ratio)
        """)
    drafts = read_jsonl(Path(__file__).resolve().parent / 'fixtures' / 'l2_new_33_v1_20_draft_L2-118.jsonl')
    row = next(r for r in drafts if r['task_id'] == 'L2-118')
    source, built = tmp_path / 'draft.jsonl', tmp_path / 'gold.jsonl'
    source.write_text(json.dumps(row, ensure_ascii=False) + '\n', encoding='utf-8')
    summary = build_gold(source, built, db, tmp_path / 'reports')
    assert summary['success'] == 1
    return load_tasks(built)[0]


@pytest.mark.parametrize('name', ['租车公司', '租赁公司'])
def test_l2_118_when_rental_wins(rental_wins, name):
    assert grade(rental_wins, response(f'{name}最高，占比 100%。', 1.0)).correct


def test_l2_118_published_winner():
    task = next(t for t in load_tasks(TASKS / 'l2_new.jsonl') if t.task_id == 'L2-118')
    assert grade(task, response('车商最高，约 59.58%。', 59.58)).correct
    for name in ('租车公司', '租赁公司'):
        assert not grade(task, response(f'{name}最高，约 59.58%。', 59.58)).correct
