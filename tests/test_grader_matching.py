"""车辆拍卖领域数值评分的匹配等价性与规模回归。"""
from types import SimpleNamespace
import random
import math
import json
from pathlib import Path

import pytest
from evals import graders
from evals.graders import error
from evals.schema import Task


def original_assign(items, numbers, tolerance, compare_abs, abs_tolerance=None):
    """原始递归实现，仅用于逐项差分对照。"""
    options = [[(j, e[0]) for j, n in enumerate(numbers)
                if (e := error(item.value, n, tolerance, compare_abs, abs_tolerance)) is not None] for item in items]
    memo = {}

    def best(index, used):
        if index == len(items):
            return 0, 0.0, ()
        if (index, used) not in memo:
            count, total, rest = best(index + 1, used)
            choice = (count, -total, (None, *rest))
            for j, e in options[index]:
                if not used >> j & 1:
                    c, t, r = best(index + 1, used | 1 << j)
                    choice = max(choice, (c + 1, -(t + e), (j, *r)), key=lambda x: (x[0], x[1]))
            memo[(index, used)] = choice[0], -choice[1], choice[2]
        return memo[(index, used)]

    return list(best(0, 0)[2])



def compare(values, numbers, tolerance=.01, compare_abs=False, abs_tolerance=None):
    items = [SimpleNamespace(value=v) for v in values]
    numbers = [dict(value=v) for v in numbers]
    expected = original_assign(items, numbers, tolerance, compare_abs, abs_tolerance)
    actual = graders.assign(items, numbers, tolerance, compare_abs, abs_tolerance)
    assert sum(x is not None for x in actual) == sum(x is not None for x in expected)
    if actual != expected:
        def costs(chosen):
            return [error(item.value, numbers[j], tolerance, compare_abs, abs_tolerance)
                    for item, j in zip(items, chosen) if j is not None]
        old, new = costs(expected), costs(actual)
        old_total, new_total = math.fsum(x[0] for x in old), math.fsum(x[0] for x in new)
        bound = len(items) * math.ulp(max(old_total, new_total))
        assert abs(old_total - new_total) <= bound
        def transform(values):
            return next((x[1] for x in values if x[1] != 'none'), 'none') if len(values) == len(items) else None
        record = dict(values=values, numbers=numbers, tolerance=tolerance, compare_abs=compare_abs,
                      abs_tolerance=abs_tolerance, old=expected, new=actual, old_total=old_total,
                      new_total=new_total, rounding_bound=bound, old_transform=transform(old), new_transform=transform(new))
        path = Path(__file__).resolve().parents[1] / 'reports/v2/flow_differences.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + '\n')
    assert graders.assign(items, numbers, tolerance, compare_abs, abs_tolerance) == actual
    return items, numbers


@pytest.mark.parametrize('case', [
    ([], []), ([], [1]), ([1], []), ([1, 1], [1]), ([1], [1, 1]),
    ([1, 1, 1], [1, 1]), ([1, 100], [100, 1]), ([0, 0], [0, 0]),
    ([100, 200], [100.5, 199]), ([-100, 100], [100, -100]),
    ([.0001, .0002], [.0002, .0001]), ([2, 3, 4], [999, 300, .04, 2])])
def test_matching_boundaries(case):
    for compare_abs in (False, True):
        for absolute in (None, 0, .005, 2):
            compare(*case, compare_abs=compare_abs, abs_tolerance=absolute)


@pytest.mark.parametrize('mode', range(12))
def test_random_differential(mode):
    rng = random.Random(8021 + mode)
    pool = [-100, -1, -.01, 0, .0001, .01, .05, 1, 2, 100, 200]
    for _ in range(80):
        values = [rng.choice(pool) for _ in range(rng.randrange(7))]
        numbers = [rng.choice(pool) * rng.choice([1, 1, 1.001, .01, 100]) for _ in range(rng.randrange(7))]
        compare(values, numbers, tolerance=[0, .01, .1][mode % 3], compare_abs=bool(mode % 2),
                abs_tolerance=[None, 0, .0005, .5][mode % 4])


@pytest.mark.parametrize('size', [8, 10, 12])
def test_medium_identical_and_nonzero(size):
    compare([100] * size, [100] * (size - 1))
    compare([100 + 5*i for i in range(size)], [100.2 + 5*i for i in range(size)])


@pytest.mark.parametrize('values,numbers', [([100, 100], [100]), ([.1, 5], [10, 500]),
                                           ([100, 200], [100.4, 200]), ([0, -1], [0, 1])])
def test_public_score_bytes(values, numbers, monkeypatch):
    task = Task.model_validate(dict(task_id='matching', category='L1', question='数值对照', group_id=None,
        expect_clarify=False, constraints=[], tags=[], source='manual', verified=True, notes='',
        gold=dict(type='values', items=[dict(label=str(i), value=v) for i,v in enumerate(values)])))
    result = SimpleNamespace(status='answered', state={'answer':{'key_numbers':[dict(value=v) for v in numbers]}})
    actual = graders.grade_values(task.gold, result).model_dump_json()
    composite = SimpleNamespace(parts=[task.gold, task.gold])
    actual_composite = graders.grade_composite(composite, result).model_dump_json()
    monkeypatch.setattr(graders, 'assign', original_assign)
    assert actual == graders.grade_values(task.gold, result).model_dump_json()
    assert actual_composite == graders.grade_composite(composite, result).model_dump_json()


def test_large_identity_and_missing_item():
    values = list(range(10000, 10851))
    items = [SimpleNamespace(value=v) for v in values]
    assert graders.assign(items, [dict(value=v) for v in values], .01, False) == list(range(851))
    assert graders.assign(items, [dict(value=v) for v in values[1:]], .01, False) == [None, *range(850)]


@pytest.mark.parametrize('size', [4, 6, 8, 10])
def test_nonzero_pruning_preserves_suffix_choice(size):
    import math
    values = [100 + 2*i for i in range(size)]
    compare(values, [math.nextafter(v, math.inf) for v in reversed(values)])
    compare(values, [v + .3 for v in reversed(values)], tolerance=.1)
    compare(values, [v + .3 for v in values[:-1]], tolerance=.1)


@pytest.mark.parametrize('seed', [4101, 4102, 4103])
def test_dense_nonzero_differential(seed):
    rng = random.Random(seed)
    for _ in range(60):
        values = [100 + rng.randrange(5) / 10 for _ in range(rng.randrange(1, 7))]
        numbers = [100 + rng.randrange(5) / 10 + rng.choice([1e-12, .01, .03])
                   for _ in range(rng.randrange(1, 7))]
        compare(values, numbers)
