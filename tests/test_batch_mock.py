"""车辆拍卖领域真实工具和脚本模型的批量演练。"""
import json
from pathlib import Path

import pytest

from evals import run
from evals.schema import load_tasks
from v2_small_db import small_v2

ROOT = Path(__file__).resolve().parents[1]


def test_mock_cost_stop_resume_and_judge(tmp_path, small_v2, monkeypatch):
    monkeypatch.setattr(run, 'git_state', lambda: ('fixed', False))
    tasks = load_tasks(ROOT / 'evals/tasks_v2')
    selected = [next(t for t in tasks if t.task_id == 'q001'),
                next(t for t in tasks if t.category == 'AMB'),
                next(t for t in tasks if t.category == 'L3')]
    source = tmp_path / 'input.jsonl'
    source.write_text(''.join(t.model_dump_json()+'\n' for t in selected), encoding='utf-8')
    args = run.parser().parse_args(['--tasks', str(source), '--models', 'deepseek', '--judge-model', 'qwen',
        '--dataset', 'v2', '--mock', '--db', str(small_v2), '--name', 'mock', '--workers', '1',
        '--max-cost-cny', '.000001', '--runs-dir', str(tmp_path / 'runs'), '--reports-dir', str(tmp_path / 'reports')])
    forbidden = lambda _: pytest.fail('禁止真实模型工厂')
    first = run.run_batch(args, llm_factory=forbidden)
    assert len(first) == 1 and first[0]['status'] == 'answered'
    directory = tmp_path / 'runs/mock'
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['execution_mode'] == 'mock_models_real_tools'
    assert manifest['tracing_enabled'] is False
    assert manifest['cost']['stopped_by_cost']
    assert first[0]['steps_summary']['execute'] >= 2
    args.max_cost_cny = 1
    with pytest.raises(ValueError, match='max-cost-cny.*原 manifest'):
        run.run_batch(args, llm_factory=forbidden)
    del args.max_cost_cny
    assert run.run_batch(args, llm_factory=forbidden) == first
    args.name = 'mock-complete'
    args.max_cost_cny = 1
    rows = run.run_batch(args, llm_factory=forbidden)
    assert len(rows) == 3
    assert len({row['run_id'] for row in rows}) == 3
    assert rows[0]['task_id'] == first[0]['task_id']
    assert rows[1]['status'] == 'clarification_needed'
    assert rows[2]['status'] == 'answered'
    assert args._cost_ledger.totals()['judge']['input'] > 0
    assert args._cost_ledger.totals()['agent']['input'] > 0
    assert run.run_batch(args, llm_factory=forbidden) == rows
    report = (tmp_path / 'reports/mock-complete/report.md').read_text(encoding='utf-8')
    assert '实际模型费用为零' in report
    args.mock = False
    with pytest.raises(ValueError, match='mock'):
        run.run_batch(args, llm_factory=forbidden)


def test_mock_requires_multitable_dataset(tmp_path):
    args = run.parser().parse_args(['--tasks', 'unused', '--models', 'deepseek', '--name', 'mock', '--mock'])
    with pytest.raises(ValueError, match='只支持'):
        run.run_batch(args)


def test_mock_refuses_tracing_before_loading_tasks(monkeypatch):
    monkeypatch.setattr(run.tracing, 'enabled', lambda: True)
    args = run.parser().parse_args(['--tasks', 'unused', '--models', 'deepseek', '--name', 'mock', '--mock', '--dataset', 'v2'])
    with pytest.raises(ValueError, match='禁止启用追踪'):
        run.run_batch(args)


def test_multitable_resume_refuses_tracing_change(tmp_path, small_v2, monkeypatch):
    from test_evals import arguments, task, result
    monkeypatch.setattr(run, 'git_state', lambda: ('fixed', False))
    args = arguments(tmp_path, [task()], '--dataset', 'v2', '--db', str(small_v2),
                     '--configs', 'full', '--repeats', '1', '--no-report')
    from agent.llm import FakeLLM
    run.run_batch(args, runner=lambda *a, **k: result(), llm_factory=lambda _: FakeLLM([]))
    monkeypatch.setattr(run.tracing, 'enabled', lambda: True)
    with pytest.raises(ValueError, match='tracing_enabled'):
        run.run_batch(args, llm_factory=lambda _: pytest.fail('不得创建模型'))


def test_mock_reads_full_reference_when_summary_omits_preview(tmp_path, small_v2):
    import shutil
    import duckdb
    from types import SimpleNamespace
    from agent.context import tool_summary
    from agent.models import AgentConfig
    from agent.run import run_agent
    from evals.mock import MockLLM
    from tools.client import ToolClient
    seen = []
    class Probe(MockLLM):
        def chat_with_tools(self, messages, tools):
            for message in messages:
                if message['role'] == 'tool':
                    reply = json.loads(message['content'])
                    if reply.get('result_ref'):
                        seen.append(reply)
            return super().chat_with_tools(messages, tools)
    task = SimpleNamespace(expect_clarify=False, notes=json.dumps({'compile': {'metric': 'deal_count', 'dimension': 'make'}, 'unit': 'count'}))
    database = tmp_path / 'long-labels.duckdb'
    shutil.copyfile(small_v2, database)
    with duckdb.connect(str(database)) as connection:
        connection.execute("UPDATE vehicles SET make = make || repeat('x', 100)")
    with ToolClient.for_profile('v2', db_path=str(database), session_id='full', runs_dir=str(tmp_path)) as client:
        sql = client.call('compile_metric_sql', {'metric': 'deal_count', 'dimension': 'make'})['sql']
        actual = client.call('run_sql', {'sql': sql, 'max_rows': 200})
        assert 'preview' not in json.loads(tool_summary(actual, profile=client.profile))
        model = Probe(task, lambda ref: client.store.read(ref).to_dict(orient='records'))
        answer = run_agent('按品牌统计成交量', AgentConfig(model='mock'), client.call, model,
                           tool_schemas=client.tool_schemas(), profile='v2')
        assert answer.status == 'answered'
        assert seen and all('preview' not in reply for reply in seen)
        assert len(answer.state['answer']['key_numbers']) == actual['row_count']
