"""车辆拍卖领域批量评测的数据集、费用和续跑边界。"""
import json
from pathlib import Path

import pytest

from agent.llm import FakeLLM, Usage
from evals import run
from evals.cost_budget import CostLedger, MeteredLLM
from evals.schema import Task
from test_evals import FakeClient, arguments, result, task, rubric_task, judge_llm
from v2_small_db import small_v2


def stable(monkeypatch):
    monkeypatch.setattr(run, 'git_state', lambda: ('fixed', False))


def test_dataset_defaults_keep_original_namespace(tmp_path):
    args = arguments(tmp_path, [task()])
    assert not hasattr(args, 'dataset')
    assert not hasattr(args, 'max_cost_cny')


def test_multitable_real_tools_and_score_unit(tmp_path, small_v2, monkeypatch):
    stable(monkeypatch)
    args = arguments(tmp_path, [task(gold=dict(type='value', value=4))], '--dataset', 'v2',
                     '--db', str(small_v2), '--configs', 'full', '--workers', '1', '--repeats', '1')
    seen = []
    def runner(question, config, call, llm, **kwargs):
        seen.append(kwargs['profile'].name)
        compiled = call('compile_metric_sql', {'metric': 'avg_condition'})
        executed = call('run_sql', {'sql': compiled['sql']})
        assert executed['ok']
        return result([executed['preview'][0]['value']], unit='score_5')
    rows = run.run_batch(args, runner=runner, llm_factory=lambda _: FakeLLM([]))
    assert seen == ['v2'] and rows[0]['scores']['correct']
    assert rows[0]['final']['key_numbers'][0]['unit'] == 'score_5'
    directory = tmp_path / 'runs/test'
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['dataset'] == 'v2' and args.semantic == 'semantic_v2/metrics.yaml'
    assert run.run_batch(args, runner=runner, llm_factory=lambda _: FakeLLM([])) == rows
    args.dataset = 'v1'
    with pytest.raises(ValueError, match='dataset'):
        run.run_batch(args, runner=runner, llm_factory=lambda _: FakeLLM([]))


def test_cost_cap_stop_and_resume(tmp_path, monkeypatch):
    stable(monkeypatch)
    args = arguments(tmp_path, [task('one'), task('two')], '--max-cost-cny', '.000001',
                     '--configs', 'full', '--workers', '1', '--repeats', '1')
    def factory(_):
        return FakeLLM([('complete_json', task().model_dump(), dict(input_tokens=100, output_tokens=20, cache_hit_tokens=100))])
    def runner(question, config, call, llm, **kwargs):
        llm.complete_json('', '', Task)
        return result()
    rows = run.run_batch(args, runner=runner, llm_factory=factory, tool_factory=FakeClient)
    assert len(rows) == 1
    directory = tmp_path / 'runs/test'
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['cost']['stopped_by_cost']
    assert manifest['cost']['agent']['input'] == 100
    assert manifest['cost']['cost_cny'] == pytest.approx(.00036)
    report = (tmp_path / 'reports/test/report.md').read_text(encoding='utf-8')
    assert '因费用上限停止' in report
    args.max_cost_cny = 1
    with pytest.raises(ValueError, match='max-cost-cny.*原 manifest'):
        run.run_batch(args, runner=runner, llm_factory=factory, tool_factory=FakeClient)
    del args.max_cost_cny
    rows = run.run_batch(args, runner=runner, llm_factory=factory, tool_factory=FakeClient)
    assert len(rows) == 1
    assert args._cost_ledger.totals()['agent']['input'] == 100
    assert args.max_cost_cny == .000001
    assert json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))['max_cost_cny'] == .000001


def test_judge_usage_and_failed_output_are_metered(tmp_path):
    from agent.llm import LLMOutputError
    price = {'m': dict(price_currency='CNY', price_per_1m_input_tokens=2, price_per_1m_output_tokens=8)}
    ledger = CostLedger(tmp_path / 'usage.json', price, 1)
    class Model:
        def complete_json(self, *args):
            raise LLMOutputError('invalid reply', Usage(input_tokens=100, output_tokens=20))
    llm = MeteredLLM(Model(), ledger, 'run', 'judge', 'm')
    with pytest.raises(LLMOutputError):
        llm.complete_json('', '', Task)
    assert ledger.totals()['judge']['input'] == 100
    assert ledger.totals()['judge']['cost_cny'] == pytest.approx(.00036)
    assert ledger.totals()['agent']['input'] == 0


def test_judge_recorded_separately_in_batch(tmp_path, monkeypatch):
    stable(monkeypatch)
    args = arguments(tmp_path, [rubric_task()], '--judge-model', 'qwen', '--max-cost-cny', '1',
                     '--configs', 'full', '--workers', '1', '--repeats', '1', '--no-report')
    rows = run.run_batch(args, runner=lambda *a, **k: result(), llm_factory=lambda _: judge_llm(), tool_factory=FakeClient)
    assert len(rows) == 1
    totals = args._cost_ledger.totals()
    assert totals['judge']['input'] > 0 and totals['judge']['output'] > 0
    assert totals['agent']['input'] == 0
    saved = json.loads((tmp_path / 'runs/test/usage.json').read_text(encoding='utf-8'))
    assert saved['entries'][rows[0]['run_id']]['judge']['model'] == 'qwen'


def test_running_jobs_finish_after_cost_cap(tmp_path, monkeypatch):
    import threading
    stable(monkeypatch)
    args = arguments(tmp_path, [task(str(i)) for i in range(4)], '--max-cost-cny', '.000001',
                     '--configs', 'full', '--workers', '2', '--repeats', '1', '--no-report')
    started = threading.Barrier(2)
    def runner(question, config, call, llm, **kwargs):
        started.wait(timeout=10)
        llm.complete_json('', '', Task)
        return result()
    def factory(_):
        return FakeLLM([('complete_json', task().model_dump(), dict(input_tokens=100, output_tokens=20))])
    rows = run.run_batch(args, runner=runner, llm_factory=factory, tool_factory=FakeClient)
    assert len(rows) == 2 and all(row['status'] == 'answered' for row in rows)
    assert args._cost_ledger.totals()['agent']['input'] == 200


def test_zero_cap_starts_no_models(tmp_path, monkeypatch):
    stable(monkeypatch)
    args = arguments(tmp_path, [task()], '--max-cost-cny', '0', '--configs', 'full')
    assert run.run_batch(args, llm_factory=lambda _: pytest.fail('不应创建模型'), tool_factory=FakeClient) == []


@pytest.mark.parametrize('limit', [-1, float('nan'), float('inf')])
def test_invalid_cost_limit_rejected(tmp_path, limit):
    with pytest.raises(ValueError, match='费用上限'):
        CostLedger(tmp_path / 'usage.json', {}, limit)
