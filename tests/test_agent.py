"""Agent 测试使用 FakeLLM 与假 ToolCaller，不依赖模型、数据库或网络。"""
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent import checks
from agent.context import tool_summary
from agent.llm import FakeLLM, OpenAICompatLLM, Usage
from agent.models import DraftAnswer, StepResult


def draft(**updates):
    values = dict(conclusion='平均成交价为 10000 美元。',
                  key_numbers=[dict(name='均价', value=10000, unit='USD', sample_size=100, result_ref='r_12345678')],
                  time_start='2015-04-01', time_end='2015-06-30', metrics_used=['avg_deal_price'],
                  sql_used=['SELECT AVG(selling_price) FROM sales_enriched'])
    return DraftAnswer(**{**values, **updates})


@pytest.mark.parametrize('unit,value,invalid', [('USD', 5, True), ('USD', 100, False), ('ratio', 5, False),
    ('ratio', -2, True), ('miles', 500001, True), ('score', 9, True), ('years', 41, True), ('count', -1, True)])
def test_value_ranges(unit, value, invalid):
    item = dict(name='测试', value=value, unit=unit, sample_size=None, result_ref=None)
    assert bool(checks.value_range(draft(key_numbers=[item]))) == invalid


def test_deterministic_checks():
    value = draft(sql_used=['SELECT MAX(selling_price) FROM sales_enriched'])
    definitions = [dict(kind='metric', name='avg_deal_price', definition={'sql': 'AVG(selling_price)'})]
    assert checks.metric_consistency(value, definitions)[0]['severity'] == 'fail'
    assert not checks.metric_consistency(draft(), definitions)
    assert checks.coverage(draft(), [{'start': '2015-06-30', 'end': '2015-07-01'}])
    assert not checks.coverage(draft(), [{'start': '2015-07-01', 'end': '2015-07-02'}])
    assert checks.traceability(draft(), [])
    step = StepResult(phase='execute', index=1, tool='run_sql', args={}, ok=True, error_type=None,
                      result_ref='r_12345678', summary='结果', elapsed_s=0)
    assert not checks.traceability(draft(), [step])
    small = draft(key_numbers=[dict(name='少量', value=10, unit='count', sample_size=2, result_ref=None)])
    assert checks.sample_size(small)[0]['severity'] == 'warn'


def test_context_length_and_error_preservation():
    result = dict(ok=False, error=dict(type='forbidden', message='不可写入', retryable=False),
                  row_count=100, preview=[{'text': 'x' * 10000}], result_ref='r_12345678', full_data='PRIVATE')
    summary = tool_summary(result)
    assert len(summary) <= 2000 and '已截断' in summary
    assert 'r_12345678' in summary and 'retryable=false' in summary
    assert 'forbidden' in summary and '不可写入' in summary and 'PRIVATE' not in summary


def test_fake_order_and_exhaustion():
    llm = FakeLLM([('complete_json', draft().model_dump(), Usage(input_tokens=3, output_tokens=2))])
    value, usage = llm.complete_json('系统', '问题', DraftAnswer)
    assert value == draft() and usage.input_tokens == 3
    assert llm.calls[0]['system'] == '系统'
    with pytest.raises(RuntimeError, match='超过预设'):
        llm.complete_json('', '', DraftAnswer)


def test_unknown_model_and_missing_key_no_network(monkeypatch):
    # 构造校验必须发生在 ChatOpenAI 初始化之前。
    import langchain_openai
    def forbidden_network_constructor(*args, **kwargs):
        pytest.fail('配置无效时不应构造网络客户端')
    monkeypatch.setattr(langchain_openai, 'ChatOpenAI', forbidden_network_constructor)
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    path = ROOT / 'config/models.yaml'
    with pytest.raises(ValueError, match='模型未注册'):
        OpenAICompatLLM('missing', path)
    with pytest.raises(ValueError, match='DEEPSEEK_API_KEY'):
        OpenAICompatLLM('deepseek', path)

from agent.models import AgentConfig
from agent.run import run_agent

SCHEMAS = [{'type': 'function', 'function': {'name': name, 'description': name,
            'parameters': {'type': 'object', 'properties': {}}}}
           for name in ['describe_schema', 'metrics_lookup', 'run_sql', 'run_python', 'make_chart']]


SCHEMA_COLUMNS = [dict(name='selling_price', type='DOUBLE', description=''), dict(name='region', type='VARCHAR', description='大区'),
                  dict(name='make_tier', type='VARCHAR', description='品牌档次'), dict(name='car_age_bucket', type='VARCHAR', description='车龄段')]


class FakeTools:
    def __init__(self, failures=0, sparse=None, huge=False):
        self.calls = []
        self.failures = failures
        self.sparse = sparse or []
        self.huge = huge

    def __call__(self, name, args):
        import json
        self.calls.append((name, args))
        if name == 'describe_schema':
            return dict(ok=True, error=None, columns=SCHEMA_COLUMNS)
        if name == 'metrics_lookup':
            metric = dict(kind='metric', name='premium_share', definition=dict(sql='AVG(premium_ratio)')) \
                if args['query'] == '溢价成交占比' else dict(kind='metric', name='avg_deal_price', definition=dict(sql='AVG(selling_price)'))
            return dict(ok=True, error=None, matches=[metric], data_context={'data_min_date': '2015-01-01', 'data_max_date': '2015-07-21'})
        if 'FROM meta' in args.get('sql', ''):
            return dict(ok=True, error=None, preview=[{'value': json.dumps(self.sparse)}], result_ref='r_87654321')
        if self.failures:
            self.failures -= 1
            return dict(ok=False, error=dict(type='syntax_error', message='错误列名', retryable=True))
        return dict(ok=True, error=None, row_count=1, columns=['avg_price'],
                    preview=[{'avg_price': 10000, 'text': 'x' * (10000 if self.huge else 0)}], result_ref='r_12345678')


def complete(value):
    return ('complete_json', value, Usage(input_tokens=3, output_tokens=2))


def plan(terms=('均价',)):
    return complete({'tasks': ['查询平均成交价'], 'lookup_terms': list(terms)})


def chat(name=None):
    return ('chat_with_tools', dict(content='继续' if name else '证据已足够', tool_calls=[] if not name else [
        dict(id='call_1', name=name, args={'sql': 'SELECT AVG(selling_price) FROM sales_enriched'})]),
        Usage(input_tokens=4, output_tokens=1))


def normal_script(clarify=True, calls=1, answer=None):
    return ([complete(dict(needs_clarification=False, request=None))] if clarify else []) + [
        plan()] + [chat('run_sql') for _ in range(calls)] + [chat(), complete((answer or draft()).model_dump())]


def run(script, tools=None, clarification_answer=None, **config):
    llm = FakeLLM(script)
    tools = tools or FakeTools()
    result = run_agent('上季度自动挡 SUV 均价是多少？', AgentConfig(model='fake', **config), tools, llm,
                       clarification_answer, tool_schemas=SCHEMAS)
    return result, llm, tools


def test_normal_graph_all_nodes_usage_and_serialization():
    import json
    result, llm, tools = run(normal_script())
    assert result.status == 'answered'
    assert result.state['visited_nodes'] == ['clarify', 'plan', 'execute', 'self_check', 'answer']
    assert result.state['answer']['confidence'] == 'high'
    assert [s['phase'] for s in result.state['steps']] == ['prepare', 'prepare', 'prepare', 'execute', 'check']
    assert result.state['budget']['tool_calls'] == len(tools.calls) == 5
    assert result.state['budget']['llm_calls'] == len(llm.calls) == 5
    assert result.tokens == 25 == result.state['budget']['input_tokens'] + result.state['budget']['output_tokens']
    assert 'latency_s' in json.loads(result.model_dump_json())
    assert result.state['answer']['evidence'][0]['step_index'] == 4


def test_clarification_ends_without_tools():
    decision = dict(needs_clarification=True, request=dict(ambiguity_type='time_range', question='最近指多久？', options=['30天', '90天']))
    result, llm, tools = run([complete(decision)])
    assert result.status == 'clarification_needed'
    # 契约 v1.12：describe_schema 在澄清节点之前调用（phase=prepare），追问时不再调用其他工具。
    assert [name for name, _ in tools.calls] == ['describe_schema']
    assert [(s['phase'], s['tool']) for s in result.state['steps']] == [('prepare', 'describe_schema')]
    assert result.state['visited_nodes'] == ['clarify']


@pytest.mark.parametrize('mode', ['off', 'answered'])
def test_skip_clarification_and_preserve_supplement(mode):
    options = {'clarify': False} if mode == 'off' else {'clarification_answer': '最近30天，仅SUV'}
    result, llm, _ = run(normal_script(clarify=False), **options)
    assert result.status == 'answered' and len(llm.calls) == 4
    if mode == 'answered':
        assert '最近30天，仅SUV' in llm.calls[0]['user']
        assert '最近30天，仅SUV' in llm.calls[1]['messages'][1]['content']


@pytest.mark.parametrize('enabled', [False, True])
def test_semantic_toggle(enabled):
    result, llm, tools = run(normal_script(), semantic_layer=enabled)
    assert bool(result.state['resolved_metrics']) == enabled
    assert any(name == 'metrics_lookup' for name, _ in tools.calls) == enabled
    for call in llm.calls:
        if call['method'] == 'chat_with_tools':
            assert any(s['function']['name'] == 'metrics_lookup' for s in call['tools']) == enabled


def test_retryable_tool_failure_then_success():
    result, _, _ = run(normal_script(calls=2), FakeTools(failures=1))
    execute = [s for s in result.state['steps'] if s['phase'] == 'execute']
    assert len(execute) == 2 and not execute[0]['ok'] and execute[1]['ok']
    assert result.status == 'answered'


@pytest.mark.parametrize('self_check', [False, True])
def test_tool_error_limit_low_without_draft(self_check):
    script = [plan()] + [chat('run_sql')] * 3
    result, llm, _ = run(script, FakeTools(failures=3), clarify=False, self_check=self_check)
    assert result.status == 'error'
    assert len([s for s in result.state['steps'] if s['phase'] == 'execute']) == 3
    assert result.state['answer']['confidence'] == 'low'
    assert result.state['answer']['conclusion'].startswith('未完成分析，暂无可靠结论：')
    assert not result.state['answer']['evidence'] and not result.state['answer']['metrics_used']
    assert not llm.script


def test_tool_budget_limits_execute_and_stops_before_third_call():
    # 验收 8：max_tool_calls=2，LLM 想在 execute 阶段调用 3 次 → 第三次被拦下；prepare 的 3 次不占这个上限。
    script = [plan(), chat('run_sql'), chat('run_sql'), chat('run_sql')]
    result, llm, tools = run(script, clarify=False, max_tool_calls=2)
    assert result.status == 'budget_exceeded'
    assert [s['phase'] for s in result.state['steps']] == ['prepare', 'prepare', 'prepare', 'execute', 'execute']
    assert result.state['budget']['tool_calls'] == len(tools.calls) == 5   # 仍统计全部阶段
    assert result.state['answer']['confidence'] == 'low'
    assert any('预算' in c for c in result.state['answer']['caveats'])


def test_prepare_calls_do_not_consume_execute_budget():
    # 契约 v1.12：prepare 阶段用了 6 次（describe_schema + 问题 + 4 个查询词），execute 仍可用满 max_tool_calls。
    terms = ['均价', '成交量', '上个季度', '车身类型']
    script = [complete(dict(needs_clarification=False, request=None)), plan(terms)] + [chat('run_sql')] * 3 + \
             [chat(), complete(draft().model_dump())]
    result, _, tools = run(script, max_tool_calls=3)
    phases = [s['phase'] for s in result.state['steps']]
    assert phases.count('prepare') == 6 and phases.count('execute') == 3 and phases.count('check') == 1
    assert result.status == 'answered' and result.state['budget']['tool_calls'] == 10


def test_tool_summary_bounded_in_actual_llm_history():
    result, llm, _ = run(normal_script(), FakeTools(huge=True))
    assert result.status == 'answered'
    tool_messages = [m for c in llm.calls if c['method'] == 'chat_with_tools' for m in c['messages'] if m['role'] == 'tool']
    assert tool_messages and all(len(m['content']) <= 2000 for m in tool_messages)
    assert all('r_12345678' in m['content'] for m in tool_messages)


def test_self_check_fails_twice_only_one_retry():
    bad = draft(key_numbers=[dict(name='均价', value=5, unit='USD', sample_size=100, result_ref='r_12345678')])
    result, llm, _ = run(normal_script(answer=bad) + [chat(), complete(bad.model_dump())])
    assert result.state['check_retries'] == 1
    assert result.state['visited_nodes'].count('execute') == 2
    assert result.state['check']['action'] == 'low_confidence'
    assert result.state['answer']['confidence'] == 'low'
    assert any('超出合理范围' in m['content'] for c in llm.calls if c['method'] == 'chat_with_tools' for m in c['messages'])


def test_coverage_overlap_warns_and_no_model_check():
    result, llm, _ = run(normal_script(), FakeTools(sparse=[{'start': '2015-05-01', 'end': '2015-05-31'}]))
    assert result.state['answer']['confidence'] == 'medium'
    assert any('数据覆盖风险' in c for c in result.state['answer']['caveats'])
    assert len(llm.calls) == 5


def test_self_check_off_skips_meta_and_checks():
    result, _, tools = run(normal_script(), self_check=False)
    assert result.state['check'] is None
    assert not any('FROM meta' in args.get('sql', '') for _, args in tools.calls)
    assert result.state['answer']['confidence'] == 'high'


def test_llm_budget_and_exact_tool_limit():
    result, llm, _ = run([plan()], clarify=False, max_llm_calls=1)
    assert result.status == 'budget_exceeded' and len(llm.calls) == 1
    result, _, tools = run(normal_script(), max_tool_calls=1, max_llm_calls=5)   # execute 恰好用满 1 次
    assert result.status == 'answered' and len(tools.calls) == 5


def test_elapsed_budget_after_actual_tool(monkeypatch):
    import agent.graph as graph
    clock = [0.0]
    monkeypatch.setattr(graph.time, 'perf_counter', lambda: clock[0])
    tools = FakeTools()
    def slow_tool(name, args):
        result = tools(name, args)
        clock[0] += 2
        return result
    result, llm, _ = run([], slow_tool, clarify=False, max_seconds=1)
    assert result.status == 'budget_exceeded'
    assert len(result.state['steps']) == 1 and not llm.calls
    assert result.state['budget']['elapsed_s'] == 2


def test_budget_during_check_preserves_draft_and_fail(monkeypatch):
    # check 阶段不受 max_tool_calls 限制；用耗时预算让中止发生在校验查询之后。
    import agent.graph as graph
    clock = [0.0]
    monkeypatch.setattr(graph.time, 'perf_counter', lambda: clock[0])
    tools = FakeTools()
    def caller(name, args):
        if 'FROM meta' in args.get('sql', ''):
            clock[0] += 500
        return tools(name, args)
    bad = draft(key_numbers=[dict(name='均价', value=5, unit='USD', sample_size=100, result_ref='r_12345678')])
    result, _, _ = run(normal_script(answer=bad), caller)
    assert result.status == 'budget_exceeded' and result.state['steps'][-1]['phase'] == 'check'
    assert result.state['answer']['confidence'] == 'low'
    assert any('超出合理范围' in c for c in result.state['answer']['caveats'])


def test_batch_calls_check_budget_before_each_call():
    many = ('chat_with_tools', dict(content='', tool_calls=[
        dict(id=f'call_{i}', name='run_sql', args={'sql': 'SELECT 1'}) for i in range(3)]),
        Usage(input_tokens=1, output_tokens=1))
    result, _, tools = run([plan(), many], clarify=False, max_tool_calls=2)
    assert result.status == 'budget_exceeded' and len(tools.calls) == 5
    assert len([s for s in result.state['steps'] if s['phase'] == 'execute']) == 2


def test_disabled_semantic_tool_cannot_be_executed():
    script = [plan(), chat('metrics_lookup')]
    result, _, tools = run(script, semantic_layer=False, clarify=False, max_retries_per_error=0)
    assert result.status == 'error'
    assert all(name != 'metrics_lookup' for name, _ in tools.calls)
    assert result.state['steps'][-1]['error_type'] == 'forbidden'


def test_nonretryable_error_is_explicit_in_history():
    tools = FakeTools()
    def caller(name, args):
        if name == 'run_sql' and 'FROM meta' not in args.get('sql', ''):
            return dict(ok=False, error=dict(type='forbidden', message='禁止访问', retryable=False))
        return tools(name, args)
    empty = draft(conclusion='无法获取数据。', key_numbers=[], metrics_used=[], sql_used=[])
    # 所有取数都失败：traceability 判 fail，重试一次后仍无数据，置信度 low。
    result, llm, _ = run(normal_script(answer=empty) + [chat('run_sql'), chat(), complete(empty.model_dump())], caller)
    history = [m['content'] for c in llm.calls if c['method'] == 'chat_with_tools' for m in c['messages'] if m['role'] == 'tool']
    assert history and all('retryable=false' in text for text in history)
    assert result.state['check']['action'] == 'low_confidence' and result.state['answer']['confidence'] == 'low'
    assert result.model_dump_json()


def test_llm_exhaustion_returns_serializable_error():
    result, _, _ = run([], clarify=False)
    assert result.status == 'error'
    assert result.state['answer']['confidence'] == 'low'
    assert result.model_dump_json()


# ---- 审查补充：真实 OpenAICompatLLM 代码路径（HTTP 层用 MockTransport 替换，不联网）----

def mock_openai_llm(tmp_path, monkeypatch, replies):
    import json
    import httpx
    registry = tmp_path / 'models.yaml'
    registry.write_text('models:\n  mock:\n    base_url: http://mock.local/v1\n    model_id: mock-model\n'
                        '    api_key_env: MOCK_KEY\n', encoding='utf-8')
    monkeypatch.setenv('MOCK_KEY', 'sk-test')
    llm = OpenAICompatLLM('mock', registry)
    requests = []
    def handler(request):
        requests.append(json.loads(request.content))
        message = replies.pop(0)
        return httpx.Response(200, json={'id': 'x', 'object': 'chat.completion', 'created': 0, 'model': 'mock',
            'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', **message}}],
            'usage': {'prompt_tokens': 11, 'completion_tokens': 7, 'total_tokens': 18}})
    llm.client_kwargs['http_client'] = httpx.Client(transport=httpx.MockTransport(handler))
    return llm, requests


def raw_call(name, arguments, call_id='call_1'):
    return {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': arguments}}


def test_openai_compat_multi_turn_history_and_usage(tmp_path, monkeypatch):
    from agent.context import assistant_message
    from agent.llm import LLMReply
    llm, requests = mock_openai_llm(tmp_path, monkeypatch, [{'content': '好'}])
    history = [{'role': 'system', 'content': '系统'}, {'role': 'user', 'content': '问题'},
               assistant_message(LLMReply(content='', tool_calls=[{'id': 'c1', 'name': 'run_sql', 'args': {'sql': 'SELECT 1'}}])),
               {'role': 'tool', 'tool_call_id': 'c1', 'content': '{"ok": true}'}]
    reply, usage = llm.chat_with_tools(history, SCHEMAS)
    assert reply.content == '好' and usage == Usage(input_tokens=11, output_tokens=7)
    sent = requests[0]['messages']
    assert sent[2]['tool_calls'][0]['id'] == 'c1' and sent[2]['tool_calls'][0]['function']['name'] == 'run_sql'
    assert sent[3] == {'role': 'tool', 'tool_call_id': 'c1', 'content': '{"ok": true}'}
    assert requests[0]['temperature'] == 0


def test_openai_compat_invalid_tool_arguments_not_dropped(tmp_path, monkeypatch):
    # 模型给出非法 JSON 参数时，不能当成「没有工具调用」直接去写草稿。
    llm, _ = mock_openai_llm(tmp_path, monkeypatch, [{'content': '', 'tool_calls': [raw_call('run_sql', '{"sql": SELECT')]}])
    reply, _ = llm.chat_with_tools([{'role': 'user', 'content': 'q'}], SCHEMAS)
    assert len(reply.tool_calls) == 1 and reply.tool_calls[0]['name'] == 'run_sql'
    assert reply.tool_calls[0]['args'] == {'__invalid_arguments__': '{"sql": SELECT'}


@pytest.mark.parametrize('message', [{'content': '我只回文本'}, {'content': None, 'tool_calls': [raw_call('Plan', '{tasks: [')]}])
def test_openai_compat_missing_structured_output_clear_error(tmp_path, monkeypatch, message):
    from agent.models import Plan
    llm, _ = mock_openai_llm(tmp_path, monkeypatch, [message])
    with pytest.raises(ValueError, match='结构化输出缺失.*Plan'):
        llm.complete_json('系统', '问题', Plan)


def test_invalid_tool_arguments_returned_to_model_without_calling_tool():
    bad = ('chat_with_tools', dict(content='', tool_calls=[dict(id='call_1', name='run_sql',
           args={'__invalid_arguments__': '{"sql": SELECT'})]), Usage(input_tokens=1, output_tokens=1))
    script = [plan(), bad, chat('run_sql'), chat(), complete(draft().model_dump())]
    result, llm, tools = run(script, clarify=False)
    assert result.status == 'answered'
    first = [s for s in result.state['steps'] if s['phase'] == 'execute'][0]
    assert first['ok'] is False and first['error_type'] == 'invalid_input'
    assert not any(args.get('__invalid_arguments__') for _, args in tools.calls)
    feedback = [m['content'] for c in llm.calls if c['method'] == 'chat_with_tools' for m in c['messages'] if m['role'] == 'tool']
    assert 'JSON' in feedback[0]


def test_retry_then_pass_uses_new_draft():
    bad = draft(conclusion='错误草稿', key_numbers=[dict(name='均价', value=5, unit='USD', sample_size=100, result_ref='r_12345678')])
    good = draft(conclusion='修正后的草稿')
    result, _, _ = run(normal_script(answer=bad) + [chat(), complete(good.model_dump())])
    assert result.status == 'answered' and result.state['check']['action'] == 'pass'
    assert result.state['answer']['conclusion'] == '修正后的草稿' and result.state['answer']['confidence'] == 'high'
    assert result.state['check_retries'] == 1


def test_metric_consistency_matches_label_as_well_as_name():
    # 真实模型常把 metrics_used 写成中文名；用 label 也必须能触发口径检查。
    definitions = [dict(kind='metric', name='avg_deal_price', label='平均成交价', definition={'sql': 'AVG(selling_price)'})]
    wrong = draft(metrics_used=['平均成交价'], sql_used=['SELECT MAX(selling_price) FROM sales_enriched'])
    assert checks.metric_consistency(wrong, definitions)[0]['severity'] == 'fail'
    assert not checks.metric_consistency(draft(metrics_used=['平均成交价']), definitions)
    from agent import prompts
    assert 'avg_deal_price' in prompts.DRAFT  # 提示词要求 metrics_used 填写指标 name


# ---- 契约 v1.10 补丁 ----

def test_llm_timeout_capped_by_remaining_budget(tmp_path, monkeypatch):
    # O1：timeout = min(llm_timeout_s, 剩余时间预算)，max_retries = llm_max_retries。
    import langchain_openai
    import agent.graph as graph
    recorded = []
    real = langchain_openai.ChatOpenAI
    class Recorder(real):
        def __init__(self, **kwargs):
            recorded.append({'timeout': kwargs['timeout'], 'max_retries': kwargs['max_retries']})
            super().__init__(**kwargs)
    monkeypatch.setattr(langchain_openai, 'ChatOpenAI', Recorder)
    monkeypatch.setattr(graph.time, 'perf_counter', lambda: 0.0)   # 时间冻结：剩余预算恰为 max_seconds
    decision = {'needs_clarification': True, 'request': {'ambiguity_type': 'time_range', 'question': '最近指多久？', 'options': ['30天', '90天']}}
    llm, _ = mock_openai_llm(tmp_path, monkeypatch, [{'content': None, 'tool_calls': [raw_call('ClarifyDecision', json.dumps(decision))]}])
    llm.client_kwargs['max_retries'] = 1
    result = run_agent('最近卖得好的车？', AgentConfig(model='mock', max_seconds=10, llm_timeout_s=60, llm_max_retries=1),
                       FakeTools(), llm, tool_schemas=SCHEMAS)
    assert result.status == 'clarification_needed'
    assert recorded and all(r['timeout'] <= 10 for r in recorded) and recorded[0]['timeout'] == 10
    assert recorded[0]['max_retries'] == 1
    assert AgentConfig(model='x').llm_timeout_s == 60 and AgentConfig(model='x').llm_max_retries == 1
    assert AgentConfig(model='x').max_tool_calls == 30


def test_no_data_draft_retries_once_then_low_confidence():
    # O2：一次取数都没有就给数字 → traceability fail → 重试一次（要求先取数）→ 仍不取数 → low。
    numbers = draft(key_numbers=[dict(name='均价', value=10000, unit='USD', sample_size=100, result_ref=None)])
    script = [complete(dict(needs_clarification=False, request=None)), plan(), chat(), complete(numbers.model_dump()),
              chat(), complete(numbers.model_dump())]
    result, llm, tools = run(script)
    assert result.state['check_retries'] == 1 and result.state['check']['action'] == 'low_confidence'
    assert result.state['answer']['confidence'] == 'low'
    assert any(i['check'] == 'traceability' and i['severity'] == 'fail' for i in result.state['check']['issues'])
    retry = [m['content'] for c in llm.calls if c['method'] == 'chat_with_tools' for m in c['messages'] if m['role'] == 'user'][-1]
    assert '先调用' in retry and '取数' in retry


def test_traceability_warn_when_data_exists():
    step = StepResult(phase='execute', index=1, tool='run_sql', args={}, ok=True, error_type=None,
                      result_ref='r_aaaaaaaa', summary='结果', elapsed_s=0)
    issues = checks.traceability(draft(), [step])
    assert issues and all(i['severity'] == 'warn' for i in issues)
    prepare = StepResult(phase='prepare', index=1, tool='describe_schema', args={}, ok=True, error_type=None,
                         result_ref=None, summary='列', elapsed_s=0)
    assert checks.traceability(draft(), [prepare])[0]['severity'] == 'fail'


def test_draft_kept_when_timeout_found_after_llm_returns(monkeypatch):
    # O3：草稿已返回但调用后超时 → 保留草稿回答，budget_exceeded、low，不再调用工具或 LLM。
    import agent.graph as graph
    clock = [0.0]
    monkeypatch.setattr(graph.time, 'perf_counter', lambda: clock[0])
    class SlowDraftLLM(FakeLLM):
        def complete_json(self, system, user, schema):
            value = super().complete_json(system, user, schema)
            if schema is DraftAnswer:
                clock[0] += 200
            return value
    llm = SlowDraftLLM(normal_script(clarify=False))
    tools = FakeTools()
    result = run_agent('q', AgentConfig(model='f', clarify=False), tools, llm, tool_schemas=SCHEMAS)
    assert result.status == 'budget_exceeded' and result.state['answer']['confidence'] == 'low'
    assert result.state['answer']['conclusion'] == draft().conclusion
    assert result.state['visited_nodes'] == ['clarify', 'plan', 'execute', 'answer']   # 跳过 self_check
    assert not llm.script and not any('FROM meta' in a.get('sql', '') for _, a in tools.calls)
    assert any('耗时' in c for c in result.state['answer']['caveats'])


def test_lookup_terms_merge_into_resolved_metrics():
    # O4：问题和每个查询词分别查询语义层（phase=prepare），按 name 合并去重。
    script = [complete(dict(needs_clarification=False, request=None)), plan(['溢价成交占比', '均价'])] + normal_script(clarify=False)[1:]
    result, _, tools = run(script)
    names = [m['name'] for m in result.state['resolved_metrics']]
    assert 'premium_share' in names and names.count('avg_deal_price') == 1
    lookups = [args['query'] for name, args in tools.calls if name == 'metrics_lookup']
    assert lookups == ['上季度自动挡 SUV 均价是多少？', '溢价成交占比', '均价']
    assert all(s['phase'] == 'prepare' for s in result.state['steps'] if s['tool'] == 'metrics_lookup')
    result, _, tools = run(script, semantic_layer=False)
    assert not result.state['resolved_metrics'] and all(name != 'metrics_lookup' for name, _ in tools.calls)


def test_registry_resolved_from_repo_root_and_cli_backend(tmp_path, monkeypatch):
    import subprocess
    monkeypatch.chdir(tmp_path)   # 不在仓库根目录也能找到 config/models.yaml
    with pytest.raises(ValueError, match='模型未注册'):
        OpenAICompatLLM('missing')
    help_text = subprocess.run([sys.executable, '-m', 'agent.run', '--help'], cwd=ROOT, capture_output=True, text=True).stdout
    assert '--backend' in help_text and 'inprocess' in help_text and 'mcp' in help_text


def test_missing_tool_schemas_raises_value_error():
    # 契约 5.3（v1.10）：缺少 tool_schemas 时抛 ValueError，且不调用任何 LLM 或工具。
    llm, tools = FakeLLM([]), FakeTools()
    with pytest.raises(ValueError, match='tool_schemas'):
        run_agent('问题', AgentConfig(model='fake'), tools, llm)
    assert not llm.calls and not tools.calls


# ---- T05：模型注册表与 Langfuse（全部不联网）----

@pytest.fixture(autouse=True)
def no_langfuse(monkeypatch):
    # 单元测试一律不接入 Langfuse，即使本机设置了相关环境变量。
    for name in ['LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY', 'LANGFUSE_HOST', 'LANGFUSE_BASE_URL']:
        monkeypatch.delenv(name, raising=False)


def test_trace_id_none_without_langfuse_env():
    result, _, _ = run(normal_script())
    assert result.status == 'answered' and result.trace_id is None
    assert 'trace_id' in json.loads(result.model_dump_json())


@pytest.mark.parametrize('hosts,expected', [(['LANGFUSE_BASE_URL'], True), (['LANGFUSE_HOST'], True),
                                             (['LANGFUSE_BASE_URL', 'LANGFUSE_HOST'], True), ([], False)])
def test_langfuse_enabled_requires_keys_and_one_host(monkeypatch, hosts, expected):
    # 契约 5.4（v1.12）：两个密钥 + LANGFUSE_BASE_URL 或 LANGFUSE_HOST 之一。
    from agent import tracing
    monkeypatch.setenv('LANGFUSE_PUBLIC_KEY', 'pk-test')
    monkeypatch.setenv('LANGFUSE_SECRET_KEY', 'sk-test')
    for name in hosts:
        monkeypatch.setenv(name, 'https://example.invalid')
    assert tracing.enabled() is expected
    monkeypatch.delenv('LANGFUSE_SECRET_KEY')
    assert tracing.enabled() is False


def test_traced_run_records_nodes_tools_and_metadata(monkeypatch):
    # 用 LangChain 回调代替 Langfuse 处理器：验证节点和每次工具调用都进入回调，status 在结束时写入。
    from contextlib import contextmanager
    from langchain_core.callbacks import BaseCallbackHandler
    from agent import tracing
    names, finished, opened = [], [], []
    class Recorder(BaseCallbackHandler):
        def on_chain_start(self, serialized, inputs, *, run_id, name=None, **kwargs):
            names.append(name or kwargs.get('run_name'))
    class FakeTrace(tracing.Trace):
        def finish(self, status, answer):
            finished.append((status, answer))
    @contextmanager
    def fake_trace_run(question, config, session_id):
        opened.append((question, config.model, session_id))
        yield FakeTrace('trace-123', [Recorder()])
    monkeypatch.setattr(tracing, 'trace_run', fake_trace_run)
    result, _, tools = run(normal_script())
    assert result.trace_id == 'trace-123' and finished == [('answered', draft().conclusion)]
    assert {'clarify', 'plan', 'execute', 'self_check', 'answer'} <= set(names)
    assert [n for n in names if n and n.startswith('tool:')] == [f'tool:{name}' for name, _ in tools.calls]
    assert opened[0][:2] == ('上季度自动挡 SUV 均价是多少？', 'fake') and opened[0][2].startswith('agent_')


def test_session_id_taken_from_tool_client(tmp_path):
    from agent.run import _session_id
    from tools.client import ToolClient
    db = ROOT / 'data/car_sales.duckdb'
    if not db.exists():
        pytest.skip('真实构建数据库不存在')
    with ToolClient(str(db), 'session_abc', runs_dir=str(tmp_path)) as client:
        assert _session_id(client.call) == 'session_abc'
    assert _session_id(lambda name, args: {}).startswith('agent_')


def test_registry_filled_with_extra_body(monkeypatch):
    import yaml
    registry = yaml.safe_load((ROOT / 'config/models.yaml').read_text(encoding='utf-8'))['models']
    for name in ['deepseek', 'qwen']:
        entry = registry[name]
        assert entry['base_url'].startswith('https://') and not entry['model_id'].startswith('<')
        assert entry['price_per_1m_input_tokens'] and entry['price_per_1m_output_tokens'] and entry['price_currency']
        monkeypatch.setenv(entry['api_key_env'], 'sk-test')
        assert OpenAICompatLLM(name).client_kwargs['extra_body'] == entry['extra_body']


def test_extra_body_sent_in_request(tmp_path, monkeypatch):
    llm, requests = mock_openai_llm(tmp_path, monkeypatch, [{'content': '好'}])
    llm.client_kwargs['extra_body'] = {'thinking': {'type': 'disabled'}}
    llm.chat_with_tools([{'role': 'user', 'content': 'q'}], SCHEMAS)
    assert requests[0]['thinking'] == {'type': 'disabled'}


def test_langfuse_export_timeout_default_and_override(monkeypatch):
    # 联调发现：SDK 默认 5 秒导出超时，到云端网络慢时整批 span 被丢弃。默认放宽到 30 秒，可用 LANGFUSE_TIMEOUT 覆盖。
    from agent import tracing
    assert tracing.client_options() == {'timeout': 30}
    monkeypatch.setenv('LANGFUSE_TIMEOUT', '45')
    assert tracing.client_options() == {'timeout': 45}


def test_qwen_unclosed_json_arguments_repaired(tmp_path, monkeypatch):
    # 联调发现：qwen-plus 的结构化输出有时少了最外层的 }，参数被 LangChain 判为非法 JSON。
    from agent.models import ClarifyDecision
    truncated = ('{"needs_clarification": true, "request": {"ambiguity_type": "time_range", "question": "最近指多久？", '
                 '"options": ["过去30天", "过去90天"]}')
    llm, _ = mock_openai_llm(tmp_path, monkeypatch, [{'content': '', 'tool_calls': [raw_call('ClarifyDecision', truncated)]}])
    decision, usage = llm.complete_json('系统', '问题', ClarifyDecision)
    assert decision.needs_clarification and decision.request.options == ['过去30天', '过去90天']
    assert usage == Usage(input_tokens=11, output_tokens=7)


def test_unrepairable_structured_output_still_fails(tmp_path, monkeypatch):
    from agent.models import Plan
    llm, _ = mock_openai_llm(tmp_path, monkeypatch, [{'content': '', 'tool_calls': [raw_call('Plan', '{"tasks": [1, }')]}])
    with pytest.raises(ValueError, match='结构化输出缺失'):
        llm.complete_json('系统', '问题', Plan)


def test_failed_structured_output_still_counts_tokens():
    # 联调发现：结构化输出失败时这次调用已经计费，但 token 没计入预算（显示为 0）。
    from agent.llm import LLMOutputError
    class BrokenLLM(FakeLLM):
        def complete_json(self, system, user, schema):
            self.calls.append({'method': 'complete_json'})
            raise LLMOutputError('结构化输出缺失', Usage(input_tokens=40, output_tokens=9))
    result = run_agent('q', AgentConfig(model='f'), FakeTools(), BrokenLLM([]), tool_schemas=SCHEMAS)
    assert result.status == 'error' and result.tokens == 49
    assert result.state['budget']['input_tokens'] == 40 and result.state['budget']['llm_calls'] == 1


def test_clarify_prompt_carries_data_background():
    # 联调发现：澄清节点只看到问题文本，会追问数据之外的口径（GMV、指导价、2024 年等）。
    result, llm, tools = run([complete(dict(needs_clarification=True, request=dict(
        ambiguity_type='time_range', question='最近指多久？', options=['30天', '90天'])))])
    system = llm.calls[0]['system']
    assert '二手车' in system and '成交数据' in system and '最大成交日期' in system
    assert '语义层' in system or '统一语义定义' in system
    # 契约 v1.12：字段列表由 describe_schema 的结果自动生成，sales_enriched 的每一列都要出现。
    assert all(column['name'] in system for column in SCHEMA_COLUMNS)
    assert all(column['description'] in system for column in SCHEMA_COLUMNS if column['description'])
    assert result.status == 'clarification_needed'


def test_describe_schema_called_once_and_reused_by_plan():
    result, llm, tools = run(normal_script())
    assert [name for name, _ in tools.calls].count('describe_schema') == 1
    assert result.state['steps'][0]['tool'] == 'describe_schema' and result.state['steps'][0]['phase'] == 'prepare'
    plan_input = next(c['user'] for c in llm.calls if c['method'] == 'complete_json' and c['schema'].__name__ == 'Plan')
    assert all(column['name'] in plan_input for column in SCHEMA_COLUMNS)   # plan 复用了同一份 schema


def test_draft_number_rules_in_prompt_and_schema():
    # 契约 5.4（v1.12）：草稿数字规则同时写进草稿提示词和 KeyNumber 的字段说明。
    from agent import prompts
    from agent.models import KeyNumber
    assert '只放直接回答问题所需的数字' in prompts.DRAFT and '0.2599' in prompts.DRAFT
    schema = DraftAnswer.model_json_schema()
    assert '0–1' in KeyNumber.model_json_schema()['properties']['value']['description']
    assert '只放直接回答问题所需的数字' in schema['properties']['key_numbers']['description']



# ---- 契约 v1.14：澄清提示词中的字段列表来自 columns.yaml ----

def real_schema_tools(tmp_path):
    # 用正式 schema 建一个空库（不需要真实数据），配合仓库中的 metrics.yaml 和 columns.yaml。
    import duckdb
    from data.build_db import DIM_SCHEMAS, SALES_SCHEMA, VIEW_SQL
    from tools.client import ToolClient
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = tmp_path / 'schema.duckdb'
    with duckdb.connect(str(db)) as con:
        for name, schema in DIM_SCHEMAS.items():
            con.execute(f'CREATE TABLE {name} ({schema})')
        con.execute(f'CREATE TABLE sales ({SALES_SCHEMA})')
        con.execute(VIEW_SQL)
    return ToolClient(str(db), 'schema_test', runs_dir=str(tmp_path / 'runs'))


def test_clarify_prompt_lists_values_and_hides_raw_columns(tmp_path):
    prompts_by_switch = {}
    for semantic_layer in [True, False]:
        decision = complete(dict(needs_clarification=True, request=dict(ambiguity_type='time_range', question='最近指多久？', options=['30天', '90天'])))
        with real_schema_tools(tmp_path / str(semantic_layer)) as client:
            llm = FakeLLM([decision])
            run_agent('最近卖得好的车？', AgentConfig(model='fake', semantic_layer=semantic_layer), client.call, llm,
                      tool_schemas=client.tool_schemas())
        prompts_by_switch[semantic_layer] = llm.calls[0]['system']
    system = prompts_by_switch[True]
    assert 'body_type（VARCHAR）' in system and 'Sedan=轿车' in system and 'Pickup=皮卡' in system
    assert 'condition（DOUBLE）：车况评分，已统一为 10–50 分' in system
    assert 'condition_raw' not in system and 'body_raw' not in system and 'seller_id' not in system
    assert prompts_by_switch[True] == prompts_by_switch[False]   # 列说明不受语义层开关影响


# B3 PLAN-01: reception is tolerant, outgoing schema remains constrained.
@pytest.mark.parametrize('terms', [['均价'], ['a', 'b', 'c', 'd'], list('abcde'), list('abcdefghij'), ['', 'a', 'a', ' ', 'e']])
def test_plan_truncates_only_length_and_keeps_raw_count(terms):
    from agent.models import Plan
    original = {'tasks': ['查询'], 'lookup_terms': terms.copy()}
    parsed = Plan.model_validate(original)
    assert parsed.lookup_terms == terms[:4]
    assert parsed.lookup_terms_raw_count == len(terms)
    assert original['lookup_terms'] == terms
    assert Plan.model_validate(parsed).lookup_terms_raw_count == len(terms)
    assert set(parsed.model_dump()) == {'tasks', 'lookup_terms'}


@pytest.mark.parametrize('data', [
    {'tasks': ['查询'], 'lookup_terms': []},
    {'tasks': [], 'lookup_terms': ['均价']},
    {'tasks': ['查询'] * 7, 'lookup_terms': ['均价']},
    {'tasks': ['查询'], 'lookup_terms': 'abcde'},
    {'tasks': ['查询'], 'lookup_terms': ['a', 'b', 'c', 'd', None]},
])
def test_plan_other_validation_is_preserved(data):
    from agent.models import Plan
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Plan.model_validate(data)


def test_plan_model_construct_has_no_raw_count():
    from agent.models import Plan
    fields = dict(tasks=['查询'], lookup_terms=['均价'])
    plan = Plan.model_construct(**fields)
    assert plan.lookup_terms_raw_count is None
    assert plan.model_dump() == fields


def test_plan_accepts_six_tasks():
    from agent.models import Plan
    assert len(Plan(tasks=['查询'] * 6, lookup_terms=['均价']).tasks) == 6


@pytest.mark.parametrize('count', [4, 5, 10])
def test_plan_real_adapter_payload_and_parser(tmp_path, monkeypatch, count):
    from agent.models import Plan
    terms = [f'term{i}' for i in range(count)]
    llm, requests = mock_openai_llm(tmp_path, monkeypatch, [{'content': '', 'tool_calls': [
        raw_call('Plan', json.dumps({'tasks': ['查询'], 'lookup_terms': terms}))]}])
    parsed, usage = llm.complete_json('系统', '问题', Plan)
    params = requests[0]['tools'][0]['function']['parameters']
    assert params['properties']['lookup_terms']['maxItems'] == 4
    assert params['properties']['lookup_terms']['minItems'] == 1
    assert params['properties']['tasks']['maxItems'] == 6
    assert set(params['properties']) == {'tasks', 'lookup_terms'}
    assert parsed.lookup_terms == terms[:4]
    assert parsed.lookup_terms_raw_count == count
    assert usage.input_tokens == 11 and usage.output_tokens == 7


@pytest.mark.parametrize('semantic_layer', [True, False])
def test_plan_truncation_reaches_state_and_bounds_prepare_calls(semantic_layer):
    terms = list('abcdefghij')
    script = [plan(terms)] + normal_script(clarify=False)[1:]
    result, _, tools = run(script, clarify=False, semantic_layer=semantic_layer)
    assert result.status == 'answered'
    assert result.state['lookup_terms_raw_count'] == 10
    lookups = [args['query'] for name, args in tools.calls if name == 'metrics_lookup']
    assert lookups == ([result.state['question']] + terms[:4] if semantic_layer else [])
    assert sum(s['phase'] == 'prepare' for s in result.state['steps']) <= 6
