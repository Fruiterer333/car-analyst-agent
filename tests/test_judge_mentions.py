"""车辆拍卖领域引用核验与原始缺失列表的审计边界。"""
import json
import pytest
from evals.judge_audit import audit_scope

from evals.judge import judge
from test_judge_evidence import fixture


@pytest.mark.parametrize('mentioned,quote,missing', [
    (True, '不能保证未来价格', False),
    (True, '不存在的引文', True),
    (False, '不能保证未来价格', True),
    (True, None, True),
])
def test_verified_mentions_override_raw_missing_list(tmp_path, mentioned, quote, missing):
    task, result, llm = fixture(quote=quote, mentioned=mentioned)
    raw_missing = ['不保证未来价格']
    llm.script[0][1]['missing_mentions'] = raw_missing
    with audit_scope(tmp_path, task.task_id, 2, 'run-test'):
        score = judge(task, result, llm, 'test')
    audit = json.loads((tmp_path / 'judge_audit/run-test.jsonl').read_text(encoding='utf-8'))
    assert audit['task_id'] == task.task_id and audit['repeat'] == 2
    assert audit['raw_missing_mentions'] == raw_missing
    assert score.missing_mentions == (raw_missing if missing else [])
    assert score.passed is (not missing)
    assert score.must_mention_ok is (not missing)
    assert len(score.model_dump()) == 14


def test_old_records_do_not_gain_an_absent_audit_field():
    task, result, llm = fixture()
    score = judge(task, result, llm, 'test')
    data = score.model_dump()
    assert 'raw_missing_mentions' not in data
    assert type(score).model_validate(data).model_dump() == data
