"""人工核对修订题的离线判分回归。"""
from pathlib import Path

import pytest

from agent.models import AgentResult
from evals.graders import grade
from evals.schema import load_tasks


@pytest.fixture(scope='module')
def tasks():
    directory = Path(__file__).resolve().parents[1] / 'evals/tasks'
    return {task.task_id: task for bank in ('l1_new', 'm0', 'l2_new', 'syn_new')
            for task in load_tasks(directory / f'{bank}.jsonl')}


def score(task, conclusion, values):
    answer = {'conclusion': conclusion, 'key_numbers': [{'value': n} for n in values]}
    result = AgentResult(status='answered', state={'answer': answer}, latency_s=0, tokens=0)
    return grade(task, result).correct


@pytest.mark.parametrize('task_id,conclusion,values,expected', [
    ('L1-143', '1.5%', [1.5], True),
    ('L1-143', '−1.5%', [-1.5], False),
    ('L1-143', '0.4%', [0.4], False),
    ('L1-122', 'Porsche、Land Rover、Ram', [], True),
    ('L1-122', 'Land Rover、Porsche、Ram', [], False),
    ('L2-05', '伊利诺伊', [12430], True),
    ('L2-05', '加州', [12430], False),
    ('L2-116', '奔驰、宝马', [], True),
    ('L2-116', '宝马、奔驰', [], True),
    ('L2-116', '奔驰、Infiniti', [], False),
    ('L2-117', 'Focus', [8944], True),
    ('L2-117', 'Fusion', [8944], False),
    ('L2-127', '两品牌的差价分别为 1361 和 2910 美元',
     [16401, 17762, 13299, 16210, 1361, 2910], True),
])
def test_reviewed_answers(tasks, task_id, conclusion, values, expected):
    assert score(tasks[task_id], conclusion, values) is expected


@pytest.mark.parametrize('task_id', ['SYN-111a', 'SYN-111b', 'SYN-111c'])
@pytest.mark.parametrize('percent,expected', [(8.9, True), (26.1, False)])
def test_pickup_share(tasks, task_id, percent, expected):
    assert score(tasks[task_id], f'{percent}%', [percent]) is expected
