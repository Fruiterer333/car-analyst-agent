"""ranked_list 名称边界及首次有效出现位置。"""
from pathlib import Path

import pytest

from agent.models import AgentResult
from evals.graders import find, grade
from evals.schema import load_tasks


@pytest.mark.parametrize('text,label', [
    ('10-3', '0-3'), ('2010-3 月', '0-3'), ('20-30%', '0-3'),
    ('10–3 年', '0–3 年'), ('1.0-3', '0-3'), ('0-3.5', '0-3'),
    ('0-3%', '0-3'), ('2015-07-10', '7-10'), ('2015-7-10', '7-10'),
    ('2015年4-6', '4-6'), ('4-6 月', '4-6'), ('7–10日', '7–10'),
    ('4-6-1', '4-6'), ('其他类型中……', '其他'), ('其他品牌', '其他'),
    ('program', 'ram'), ('illinois', 'il'),
])
def test_reject_embedded_label(text, label):
    assert find(text, label) == -1


@pytest.mark.parametrize('text,label,token', [
    ('车龄为4-6年', '4-6', '4-6'), ('排序：0–3 年', '0–3 年', '0–3 年'),
    ('车龄11年以上', '11+', '11年以上'), ('车龄11 年以上', '11+', '11 年以上'),
    ('其他品牌中，第二名是其他。', '其他', '其他。'),
    ('包含ram品牌', 'ram', 'ram'), ('州为 il。', 'il', 'il'),
])
def test_first_valid_position(text, label, token):
    assert find(text, label) == text.index(token)


@pytest.mark.parametrize('prefix', ['上个季度（2015年4-6月）', '截至2015-07-10'])
def test_date_before_ordered_answer(prefix):
    bank = Path(__file__).resolve().parents[1] / 'evals/tasks/l1_new.jsonl'
    task = next(t for t in load_tasks(bank) if t.task_id == 'L1-109')
    answer = {'conclusion': prefix + '，依次为0-3、7-10、4-6、11+。'}
    result = AgentResult(status='answered', state={'answer': answer}, latency_s=0, tokens=0)
    assert grade(task, result).correct
