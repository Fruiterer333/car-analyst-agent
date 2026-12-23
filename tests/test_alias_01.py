"""ALIAS-01：使用题库定义与构造回答，离线验证车龄段别名。"""
import json
from pathlib import Path

import pytest

from agent.models import AgentResult
from evals.graders import grade
from evals.schema import Task


ROOT = Path(__file__).resolve().parents[1]
ORDERS = {
    'L1-109': ['0-3', '7-10', '4-6', '11+'],
    'L1-123': ['0-3', '4-6', '7-10', '11+'],
}


@pytest.fixture(params=ORDERS)
def task(request):
    rows = [json.loads(line) for line in (ROOT / 'evals/tasks/l1_new.jsonl').read_text().splitlines()]
    return Task.model_validate(next(row for row in rows if row['task_id'] == request.param))


def wording(label, dash, space):
    return f'11{space}年及以上' if label == '11+' else label.replace('-', dash) + space + '年'


def score(task, labels, dash='–', space=' '):
    conclusion = '依次为：' + '、'.join(wording(label, dash, space) for label in labels)
    result = AgentResult(status='answered', state={'answer': {'conclusion': conclusion, 'key_numbers': []}},
                         latency_s=0, tokens=0)
    return grade(task, result).correct


@pytest.mark.parametrize('dash,space', [('–', ' '), ('-', ''), ('-', ' '), ('–', '')])
def test_correct_order_all_spellings(task, dash, space):
    assert score(task, ORDERS[task.task_id], dash, space) is True


@pytest.mark.parametrize('change', ['reverse', '0-3', '4-6', '7-10', '11+'])
def test_wrong_order_or_missing_bucket(task, change):
    labels = ORDERS[task.task_id]
    labels = list(reversed(labels)) if change == 'reverse' else [label for label in labels if label != change]
    assert score(task, labels) is False


def test_aliases_cover_variants_without_changing_labels(task):
    assert task.gold.ordered is True
    assert [item.label for item in task.gold.items] == ORDERS[task.task_id]
    for item in task.gold.items:
        expected = {wording(item.label, dash, space) for dash in ['–', '-'] for space in ['', ' ']}
        assert expected <= set(item.aliases)
        assert len(item.aliases) == len(set(item.aliases))
