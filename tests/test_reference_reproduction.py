"""车辆拍卖领域参考题的原始字节复现。"""
import json
from hashlib import sha256

import pytest

from evals.tasks_v2.author_multitable_questions import ROOT, generate


def test_reference_partitions_reproduce_twice(tmp_path):
    outputs = [tmp_path / 'first', tmp_path / 'second']
    summaries = [generate(output) for output in outputs]
    assert summaries[0] == summaries[1]
    assert summaries[0]['questions'] == 148
    assert summaries[0]['sql_references'] == 122
    for name in ('tasks.jsonl', 'gold.jsonl'):
        expected = (ROOT / 'evals/tasks_v2' / name).read_bytes()
        assert outputs[0].joinpath(name).read_bytes() == expected
        assert outputs[1].joinpath(name).read_bytes() == expected
        assert summaries[0]['sha256'][name] == sha256(expected).hexdigest()
        rows = [json.loads(line) for line in expected.splitlines()]
        assert all(row['verified'] for row in rows)


def test_existing_destination_is_never_overwritten(tmp_path):
    sentinel = tmp_path / 'tasks.jsonl'
    sentinel.write_bytes(b'keep existing bytes\n')
    with pytest.raises(ValueError, match='输出目录必须不存在'):
        generate(tmp_path)
    assert sentinel.read_bytes() == b'keep existing bytes\n'
