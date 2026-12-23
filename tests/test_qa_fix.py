"""QA-13 的数值精度、差值方向与卖方口径回归。"""
from pathlib import Path

import pytest

from agent.models import AgentResult
from evals.graders import grade
from evals.schema import load_tasks


BANKS = Path(__file__).resolve().parents[1] / 'evals/tasks'
ROUNDED = {
    'L2-120': (54.3, 47.0, 7.3),
    'L2-124': (-0.6, 0.0, 50.9, 55.3),
    'L2-125': (4.1, 3.3, 0.8),
    'L2-129': (-1.9, -3.5, 1.3, 1.3),
    'L2-132': (48.9, 60.0, -11.1),
    'L2-133': (54.7, 54.3, 42.3, 12.5),
}


@pytest.fixture(scope='module')
def tasks():
    return {task.task_id: task for bank in ('m0', 'l2_new')
            for task in load_tasks(BANKS / f'{bank}.jsonl')}


def score(task, numbers, conclusion=''):
    answer = {'conclusion': conclusion, 'key_numbers': [{'value': n} for n in numbers]}
    result = AgentResult(status='answered', state={'answer': answer}, latency_s=0, tokens=0)
    return grade(task, result).correct


@pytest.mark.parametrize('task_id', ROUNDED)
def test_one_decimal(tasks, task_id):
    assert score(tasks[task_id], ROUNDED[task_id])


@pytest.mark.parametrize('task_id', ROUNDED)
def test_outside_tolerance(tasks, task_id):
    first, *rest = ROUNDED[task_id]
    assert not score(tasks[task_id], [first + 0.2, *rest])


@pytest.mark.parametrize('condition,expected', [(-1.82, False), (1.82, True)])
@pytest.mark.parametrize('price', [1735.24, -1735.24])
def test_condition_direction(tasks, condition, price, expected):
    assert score(tasks['L2-03'], [condition, price]) is expected


@pytest.mark.parametrize('seller,share,expected', [
    ('dealer', 0.596, True), ('车商', 0.596, True),
    ('其他', 0.596, False), ('other', 0.596, False),
    ('其他 / other', 0.5193, False), ('dealer', 0.5193, False),
])
def test_classified_seller(tasks, seller, share, expected):
    assert score(tasks['L2-118'], [share], seller) is expected
