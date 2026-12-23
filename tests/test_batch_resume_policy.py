"""车辆拍卖领域批量续跑费用与追踪边界。"""
import json

import pytest

from agent.llm import FakeLLM
from evals import run
from test_evals import FakeClient, arguments, result, task
from v2_small_db import small_v2


@pytest.mark.parametrize('mock', [False, True])
@pytest.mark.parametrize('variable', ['LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY', 'LANGFUSE_HOST', 'LANGFUSE_BASE_URL'])
def test_any_tracing_variable_blocks_before_io(monkeypatch, variable, mock):
    monkeypatch.setenv(variable, 'configured')
    args = run.parser().parse_args(['--tasks', 'unused', '--models', 'deepseek', '--name', 'blocked',
                                    '--dataset', 'v2', *(['--mock'] if mock else [])])
    monkeypatch.setattr(run, 'select_tasks', lambda _: pytest.fail('必须先拒绝追踪'))
    with pytest.raises(ValueError, match='禁止启用追踪'):
        run.run_batch(args)


@pytest.mark.parametrize('dataset', ['v1', 'v2'])
@pytest.mark.parametrize('legacy', [False, True])
def test_omitted_limit_inherits_without_launching(tmp_path, small_v2, monkeypatch, dataset, legacy):
    monkeypatch.setattr(run, 'git_state', lambda: ('fixed', False))
    args = arguments(tmp_path, [task()], '--dataset', dataset, '--db', str(small_v2),
                     '--configs', 'full', '--repeats', '1', '--max-cost-cny', '0', '--no-report')
    forbidden = lambda _: pytest.fail('上限为零不得创建模型')
    assert run.run_batch(args, llm_factory=forbidden) == []
    path = tmp_path / 'runs/test/manifest.json'
    before = json.loads(path.read_text(encoding='utf-8'))
    assert before['max_cost_cny'] == 0
    if legacy:
        before.pop('max_cost_cny')
        path.write_text(json.dumps(before), encoding='utf-8')
    del args.max_cost_cny
    assert run.run_batch(args, llm_factory=forbidden) == []
    after = json.loads(path.read_text(encoding='utf-8'))
    assert after['max_cost_cny'] == after['cost']['max_cost_cny'] == 0
    assert after['cost']['stopped_by_cost']
    original = path.read_bytes()
    args.max_cost_cny = 1
    with pytest.raises(ValueError, match='原值 0.*本次 1'):
        run.run_batch(args, llm_factory=forbidden)
    assert path.read_bytes() == original


def test_original_unlimited_cannot_gain_limit_on_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(run, 'git_state', lambda: ('fixed', False))
    args = arguments(tmp_path, [task()], '--configs', 'full', '--repeats', '1', '--no-report')
    run.run_batch(args, runner=lambda *a, **k: result(), llm_factory=lambda _: FakeLLM([]), tool_factory=FakeClient)
    path = tmp_path / 'runs/test/manifest.json'
    before = path.read_bytes()
    assert 'max_cost_cny' not in json.loads(before)
    args.max_cost_cny = 1
    with pytest.raises(ValueError, match='max-cost-cny'):
        run.run_batch(args)
    assert path.read_bytes() == before


def test_empty_tracing_variables_do_not_block(tmp_path, small_v2, monkeypatch):
    monkeypatch.setattr(run, 'git_state', lambda: ('fixed', False))
    for variable in (*run.tracing.KEY_ENV, *run.tracing.HOST_ENV):
        monkeypatch.setenv(variable, '')
    args = arguments(tmp_path, [task()], '--dataset', 'v2', '--db', str(small_v2), '--max-cost-cny', '0', '--no-report')
    assert run.run_batch(args, llm_factory=lambda _: pytest.fail('不应创建模型')) == []
