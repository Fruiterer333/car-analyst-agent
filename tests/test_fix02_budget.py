"""FIX-02 离线预算回归，时钟和等待均为注入的假实现。"""
import json

import pytest
from types import SimpleNamespace
from agent.models import AgentConfig
from agent.run import run_agent
from evals import run as evaluation
from test_agent import FakeTools, SCHEMAS


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []
    def __call__(self):
        return self.now
    def sleep(self, delay):
        self.sleeps.append(delay)
        self.now += delay


def execute(monkeypatch, budget, cost, failures=4):
    clock = Clock()
    monkeypatch.setattr(evaluation.time, 'perf_counter', clock)
    retry = evaluation.retry_network
    monkeypatch.setattr(evaluation, 'retry_network', lambda op, **kw: retry(op, sleep=clock.sleep, **kw))
    calls, timeouts = [], []
    def complete(*args):
        calls.append(clock.now)
        clock.now += cost
        if len(calls) <= failures:
            raise ConnectionError('offline test')
        from agent.models import ClarifyDecision, ClarifyRequest
        from agent.llm import Usage
        return ClarifyDecision(needs_clarification=True, request=ClarifyRequest(
            ambiguity_type='time_range', question='时间？', options=['一年', '两年'])), Usage(input_tokens=1, output_tokens=1)
    llm = evaluation.RetryingLLM(SimpleNamespace(complete_json=complete, set_timeout=timeouts.append))
    result = run_agent('问题', AgentConfig(model='fake', max_seconds=budget, llm_timeout_s=60),
                       FakeTools(), llm, tool_schemas=SCHEMAS)
    return result, clock, calls, timeouts, llm


def test_b3_no_sleep_when_budget_insufficient(monkeypatch):
    result, clock, calls, _, llm = execute(monkeypatch, 1, .25)
    assert result.status == 'budget_exceeded'
    assert len(calls) == 1 and clock.sleeps == []
    assert 'ConnectionError' in result.state['stop_reason']
    assert 'offline test' in result.state['stop_reason']


def test_b4_budget_expires_inside_request(monkeypatch):
    result, clock, calls, _, llm = execute(monkeypatch, 1, 2)
    assert result.status == 'budget_exceeded'
    assert len(calls) == 1 and clock.sleeps == []


def test_b5_timeout_recomputed_each_attempt(monkeypatch):
    result, clock, calls, timeouts, llm = execute(monkeypatch, 20, 1, failures=3)
    assert timeouts == [20, 18, 15, 10]
    assert result.status == 'clarification_needed'
    assert len(calls) == 4 and clock.sleeps == [1, 2, 4]
    assert result.state['budget']['elapsed_s'] == 11
    assert llm.last_error is None


def record(monkeypatch, tmp_path, budget=20, cost=1, error=None, tools=None):
    from test_evals import task, arguments
    clock = Clock()
    monkeypatch.setattr(evaluation.time, 'perf_counter', clock)
    retry = evaluation.retry_network
    monkeypatch.setattr(evaluation, 'retry_network', lambda op, **kw: retry(op, sleep=clock.sleep, **kw))
    calls = []
    def complete(*args):
        calls.append(1)
        clock.now += cost
        raise error or ConnectionError('last network message')
    inner = SimpleNamespace(complete_json=complete, set_timeout=lambda seconds: None)
    class Client:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        call = staticmethod(tools or FakeTools())
        def tool_schemas(self): return SCHEMAS
    t = task()
    args = arguments(tmp_path, [t])
    row = evaluation.evaluate_one(t, 'fake', 'full', 1, args,
        {'full': dict(semantic_layer=True, clarify=True, self_check=True)},
        lambda question, config, *a, **kw: run_agent(question, config.model_copy(update={'max_seconds': budget, 'llm_timeout_s': 60}), *a, **kw),
        lambda model: inner, Client)
    return row, clock, calls


def test_b2_exhaustion_keeps_network_type(monkeypatch, tmp_path):
    row, clock, calls = record(monkeypatch, tmp_path)
    assert len(calls) == 4 and clock.sleeps == [1, 2, 4]
    assert row.status == 'error' and row.error_category == 'network' and row.error_type == 'ConnectionError'


@pytest.mark.parametrize('budget,cost', [(1, .25), (1, 2)])
def test_b3_b4_record_category(monkeypatch, tmp_path, budget, cost):
    row, clock, calls = record(monkeypatch, tmp_path, budget, cost)
    assert row.status == 'budget_exceeded' and row.error_category == 'budget'
    assert row.error_type == 'ConnectionError' and len(calls) == 1 and clock.sleeps == []
    assert any('last network message' in c for c in row.final.caveats)


def test_b6_non_network_and_agent(monkeypatch, tmp_path):
    from test_evals import non_network_error_cases
    # 各次使用独立 monkeypatch，避免重试包装叠加。
    for error in non_network_error_cases():
        with monkeypatch.context() as patch:
            row, clock, calls = record(patch, tmp_path, error=error)
            assert len(calls) == 1 and clock.sleeps == []
            assert row.error_category == 'agent'
            assert row.error_type == type(error).__name__


@pytest.mark.parametrize('failure', ['grade', 'record'])
def test_b7_eval_failure_and_old_record(monkeypatch, tmp_path, failure):
    from test_evals import task, arguments, result, FakeClient
    from evals.schema import RunRecord
    t = task()
    args = arguments(tmp_path, [t])
    reply = result()
    if failure == 'grade':
        monkeypatch.setattr(evaluation, 'grade', lambda *a: (_ for _ in ()).throw(ValueError('grading error')))
    else:
        reply.state['answer']['key_numbers'][0]['unit'] = 'invalid'
    row = evaluation.evaluate_one(t, 'fake', 'full', 1, args, {'full': dict(semantic_layer=True, clarify=True, self_check=True)},
        lambda *a, **k: reply, lambda m: object(), FakeClient)
    assert row.error_category == 'eval'
    assert row.error_type == ('ValueError' if failure == 'grade' else 'ValidationError')
    old = row.model_dump()
    del old['error_category'], old['error_type'], old['lookup_terms_raw_count'], old['clarification']
    parsed = RunRecord.model_validate(old)
    assert parsed.error_category is None and parsed.error_type is None
    path = tmp_path / 'legacy.jsonl'
    path.write_text(json.dumps(old) + '\n')
    resumed, = evaluation.load_existing(path)
    assert list(resumed) == [*old, 'error_category', 'error_type', 'lookup_terms_raw_count', 'clarification']
    assert resumed['lookup_terms_raw_count'] is None
    assert resumed == parsed.model_dump(mode='json')


def test_d6_real_adapter_sdk_retries_disabled(monkeypatch, tmp_path):
    import httpx2
    import openai
    from agent.llm import OpenAICompatLLM
    registry = tmp_path / 'models.yaml'
    registry.write_text('models:\n  fake:\n    base_url: http://offline.invalid/v1\n    model_id: fake\n    api_key_env: FAKE_KEY\n')
    monkeypatch.setenv('FAKE_KEY', 'offline')
    clock, requests = Clock(), []
    monkeypatch.setattr(evaluation.time, 'perf_counter', clock)
    original = evaluation.retry_network
    monkeypatch.setattr(evaluation, 'retry_network', lambda op, **kw: original(op, clock.sleep, **kw))
    class Adapter(OpenAICompatLLM):
        def __init__(self, model, **kw):
            super().__init__(model, registry, **kw)
            def handler(request):
                requests.append(request)
                raise httpx2.ConnectError('offline', request=request)
            self.client_kwargs['http_client'] = httpx2.Client(transport=httpx2.MockTransport(handler))
    monkeypatch.setattr(evaluation, 'OpenAICompatLLM', Adapter)
    client = evaluation.make_llm(Adapter, 'fake')
    try:
        result = run_agent('问题', AgentConfig(model='fake', llm_max_retries=1), FakeTools(), client, tool_schemas=SCHEMAS)
        assert result.status == 'error'
        assert isinstance(client.last_error, openai.APIConnectionError)
        assert len(requests) == 4 and clock.sleeps == [1, 2, 4]
        assert client.inner.client_kwargs['max_retries'] == 0
    finally:
        client.inner.client_kwargs['http_client'].close()


def test_b6_consecutive_tool_failures_are_agent_errors(tmp_path):
    from test_agent import run, plan, chat
    from test_evals import task, arguments, FakeClient
    t = task()
    result, _, _ = run([plan()] + [chat('run_sql')] * 3, FakeTools(failures=3), clarify=False)
    row = evaluation.evaluate_one(t, 'fake', 'full', 1, arguments(tmp_path, [t]),
        {'full': dict(semantic_layer=True, clarify=False, self_check=True)},
        lambda *a, **kw: result, lambda m: object(), FakeClient)
    assert row.status == 'error' and row.error_category == 'agent' and row.error_type is None
    assert any('连续工具错误' in c for c in row.final.caveats)


def test_non_network_failure_after_deadline_is_budget(monkeypatch, tmp_path):
    row, clock, calls = record(monkeypatch, tmp_path, budget=1, cost=2, error=ValueError('late invalid response'))
    assert row.status == 'budget_exceeded' and row.error_category == 'budget'
    assert row.error_type == 'ValueError' and len(calls) == 1 and clock.sleeps == []


def test_late_invalid_output_preserves_paid_usage(monkeypatch, tmp_path):
    from agent.llm import LLMOutputError, Usage
    row, clock, calls = record(monkeypatch, tmp_path, budget=1, cost=2,
        error=LLMOutputError('late invalid response', Usage(input_tokens=5, output_tokens=3)))
    assert row.status == 'budget_exceeded' and row.error_category == 'budget'
    assert row.error_type == 'LLMOutputError' and row.tokens.total == 8
    assert len(calls) == 1 and clock.sleeps == []


def test_delay_must_leave_positive_request_time(monkeypatch):
    result, clock, calls, _, _ = execute(monkeypatch, 2, 1)
    assert result.status == 'budget_exceeded'
    assert len(calls) == 1 and clock.sleeps == []


@pytest.mark.parametrize('cost,expected_calls', [(1.001, 1), (1, 2), (.999, 2)])
def test_backoff_leaves_minimum_attempt_time(monkeypatch, tmp_path, cost, expected_calls):
    row, clock, calls = record(monkeypatch, tmp_path, budget=3, cost=cost)
    assert len(calls) == expected_calls
    assert clock.sleeps == ([1] if expected_calls == 2 else [])
    assert (row.status, row.error_category, row.error_type) == ('budget_exceeded', 'budget', 'ConnectionError')


def test_minimum_checked_again_after_sleep():
    clock = Clock()
    llm = evaluation.RetryingLLM(SimpleNamespace())
    llm.bind_budget(0, 2, 60, clock)
    error = ConnectionError('offline')
    llm.check_remaining(1, error)
    clock.now = 1.001
    with pytest.raises(evaluation.RetryBudgetExceeded) as caught:
        llm.before_attempt()
    assert caught.value.__cause__ is error


def test_agent_skips_first_request_below_minimum(monkeypatch):
    from test_agent import run
    clock = Clock()
    monkeypatch.setattr(evaluation.time, 'perf_counter', clock)
    tools = FakeTools()

    def prepare(name, args):
        clock.now = .001
        return tools(name, args)

    result, llm, _ = run([], prepare, max_seconds=1)
    assert result.status == 'budget_exceeded' and not llm.calls
    assert result.state['budget']['llm_calls'] == 0


def test_final_network_failure_with_fraction_left(monkeypatch, tmp_path):
    row, clock, calls = record(monkeypatch, tmp_path, budget=12, cost=1.2)
    assert len(calls) == 4 and clock.sleeps == [1, 2, 4]
    assert (row.status, row.error_category, row.error_type) == ('error', 'network', 'ConnectionError')
