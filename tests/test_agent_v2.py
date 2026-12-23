"""车辆拍卖领域多表分析的脚本化流程与确定性检查。"""

import hashlib
import json
from pathlib import Path

import pytest

from agent import checks, context
from agent.llm import FakeLLM
from agent.models import AgentConfig, DraftAnswer, KeyNumber
from agent.models_v2 import DraftAnswerV2, KeyNumberV2
from agent.prompts_v2 import build_prompts
from agent.run import run_agent
from dataset import resolve_agent_profile, resolve_profile
from dataset.v2_layer import load_layer
from tools.client import ToolClient
from v2_small_db import small_v2

USAGE = dict(input_tokens=1, output_tokens=1)


def complete(value):
    return ('complete_json', value, USAGE)


def chat(name=None, args=None):
    calls = [] if name is None else [dict(id='call', name=name, args=args or {})]
    return ('chat_with_tools', dict(content='分析', tool_calls=calls), USAGE)


def draft(sql, value=24, unit='count', metrics=None):
    return dict(conclusion='已依据车辆拍卖数据计算。',
                key_numbers=[dict(name='成交量', value=value, unit=unit, sample_size=30, result_ref='r_00000001')],
                time_start='2015-01-01', time_end='2015-04-01', metrics_used=metrics if metrics is not None else ['deal_count'],
                sql_used=[sql])


@pytest.fixture
def tools(small_v2, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from uuid import UUID
    from itertools import count
    from tools import result_store
    sequence = count(1)
    monkeypatch.setattr(result_store, 'uuid', SimpleNamespace(uuid4=lambda: UUID(int=next(sequence) << 96)))
    monkeypatch.setenv('DATASET_GUARD', 'block')
    with ToolClient.for_profile('v2', db_path=str(small_v2), session_id='agent', runs_dir=str(tmp_path)) as client:
        yield client


def run(tools, actions, **config):
    llm = FakeLLM(actions)
    result = run_agent('成交量', AgentConfig(model='fake', clarify=False, **config), tools.call, llm,
                       tool_schemas=tools.tool_schemas(), profile='v2')
    return result, llm


def plan():
    return complete(dict(tasks=['编译并查询成交量'], lookup_terms=['deal_count']))


def test_compile_query_answer(tools):
    sql = tools.implementation.assembly.compile_query('deal_count')['sql']
    result, llm = run(tools, [plan(), chat('compile_metric_sql', {'metric': 'deal_count'}),
                             chat('run_sql', {'sql': sql}), chat(), complete(draft(sql))])
    assert result.status == 'answered'
    assert result.state['check']['passed']
    assert result.state['answer']['confidence'] == 'high'
    assert [s['tool'] for s in result.state['steps'] if s['phase'] == 'execute'] == ['compile_metric_sql', 'run_sql']
    assert any('SELECT' in json.dumps(call.get('messages', [])) for call in llm.calls)


def test_blocked_join_retry(tools):
    sql = tools.implementation.assembly.compile_query('deal_count')['sql']
    bad = 'SELECT l.lot_id FROM auction_lots l JOIN inspections i ON l.vin=i.vin'
    result, llm = run(tools, [plan(), chat('run_sql', {'sql': bad}), chat('run_sql', {'sql': sql}), chat(), complete(draft(sql))])
    steps = [s for s in result.state['steps'] if s['phase'] == 'execute']
    assert [s['ok'] for s in steps] == [False, True]
    assert 'R3' in steps[0]['summary'] and 'R2' in steps[0]['summary']
    assert result.state['check']['passed']
    assert any('R3' in json.dumps(call.get('messages', [])) for call in llm.calls)


def test_clarification_stops(tools):
    llm = FakeLLM([complete(dict(needs_clarification=True, request=dict(ambiguity_type='time_range',
                          question='按成交日还是上拍日？', options=['成交日', '上拍日'])))])
    result = run_agent('比较两个冲突时间口径', AgentConfig(model='fake'), tools.call, llm,
                       tool_schemas=tools.tool_schemas(), profile='v2')
    assert result.status == 'clarification_needed'
    assert result.state['visited_nodes'] == ['clarify']
    assert len(llm.calls) == 1
    assert 'data_min_date=2015-01-01' in llm.calls[0]['system']
    assert 'T（data_max_date）=2015-04-01' in llm.calls[0]['system']


def test_clarify_dates_budget_and_followup():
    calls = []
    bounds = dict(data_min_date='2014-01-01', data_max_date='2015-07-21')

    def tool(name, args):
        calls.append((name, args))
        if name == 'describe_schema':
            return dict(ok=True, columns=[])
        assert (name, args) == ('metrics_lookup', {'query': ''})
        return dict(ok=True, matches=[], data_context=bounds)

    llm = FakeLLM([complete(dict(needs_clarification=True, request=dict(ambiguity_type='metric_definition',
                                 question='用什么指标衡量划算？', options=['成交价', '买方应付'])))])
    source = dict(dataset='v2', source_run_id='source', bounds=bounds,
                  time=dict(start='2015-06-22', end='2015-07-21', field='deal_date'))
    result = run_agent('哪种更划算？', AgentConfig(model='fake', max_tool_calls=0), tool, llm,
                       tool_schemas=[], profile='v2', followup_context=source)
    assert result.status == 'clarification_needed'
    assert calls == [('describe_schema', {}), ('metrics_lookup', {'query': ''})]
    assert [step['tool'] for step in result.state['steps']] == ['describe_schema']
    assert result.state['budget']['tool_calls'] == 1 and result.state['data_context'] == {}
    message, = llm.calls
    assert 'data_min_date=2014-01-01' in message['system'] and 'T（data_max_date）=2015-07-21' in message['system']
    assert '[追问上下文' in message['user'] and '沿用时间范围：2015-06-22 至 2015-07-21' in message['user']


@pytest.mark.parametrize('clarify,answer', [(False, None), (True, '按成交日'), (True, None)])
def test_no_date_lookup_without_clarify_model(clarify, answer):
    calls = []

    def tool(name, args):
        calls.append(name)
        return dict(ok=True, columns=[])

    llm = FakeLLM([] if answer is None and clarify else [plan()])
    config = AgentConfig(model='fake', clarify=clarify, semantic_layer=False, max_llm_calls=len(llm.script))
    result = run_agent('比较成交量', config, tool, llm, answer, tool_schemas=[], profile='v2')
    assert calls == ['describe_schema']
    assert [call['system'] for call in llm.calls] == ([] if answer is None and clarify else [build_prompts().PLAN])
    assert result.status == 'budget_exceeded'


def test_missing_filter_self_check_retries(tools):
    sql = tools.implementation.assembly.compile_query('deal_count')['sql']
    bad = sql.replace("(d.status = 'completed') AND ", '')
    assert bad != sql
    result, llm = run(tools, [plan(), chat('run_sql', {'sql': bad}), chat(), complete(draft(bad, 30)),
                            chat('run_sql', {'sql': sql}), chat(), complete(draft(sql))])
    assert result.state['check_retries'] == 1
    assert result.state['visited_nodes'].count('self_check') == 2
    assert result.state['check']['passed']
    assert any('metric_consistency' in json.dumps(c.get('messages', [])) for c in llm.calls)
    assert any('R5' in item for item in result.state['answer']['caveats'])


def test_budget_stops_before_model(tools):
    result, llm = run(tools, [], max_llm_calls=0)
    assert result.status == 'budget_exceeded'
    assert result.state['answer']['confidence'] == 'low'
    assert result.state['budget']['llm_calls'] == 0 and llm.calls == []


@pytest.mark.parametrize('value,valid', [(1, True), (5, True), (3, True), (0, False), (6, False)])
def test_score_five_range(value, valid):
    value = DraftAnswerV2(**draft('SELECT 1', value, 'score_5', []))
    assert (not checks.value_range_v2(value)) == valid


@pytest.mark.parametrize('unit,value,valid', [('USD', 100, True), ('USD', 99, False), ('miles', 0, True),
                                             ('score', 50, True), ('ratio', 6, False), ('years', 41, False)])
def test_original_ranges_retained(unit, value, valid):
    value = DraftAnswerV2(**draft('SELECT 1', value, unit, []))
    assert (not checks.value_range_v2(value)) == valid


@pytest.mark.parametrize('mutation,valid', [('none', True), ('filter', False), ('time', False),
                                          ('base', False), ('expression', False), ('comment', False)])
def test_metric_definition_checks(tools, mutation, valid):
    sql = tools.implementation.assembly.compile_query('deal_count')['sql']
    sql = {'none': sql, 'filter': sql.replace("d.status = 'completed'", 'TRUE'),
           'time': sql.replace('d.deal_date', 'd.auction_date'),
           'base': sql.replace('FROM deals', 'FROM auction_lots'),
           'expression': sql.replace('COUNT(*)', 'SUM(d.deal_id)'),
           'comment': sql.replace("d.status = 'completed'", "TRUE /* d.status = 'completed' */")}[mutation]
    assert (not checks.metric_consistency_v2(DraftAnswerV2(**draft(sql)), [], load_layer())) == valid


@pytest.mark.parametrize('value,valid', [(0, True), (60, True), (61, False)])
def test_count_bound(value, valid):
    answer = DraftAnswerV2(**draft('SELECT 1', value))
    assert (not checks.count_bound_v2(answer, {'inspections_row_count': '60', 'deals_row_count': '30'}, ['inspections', 'deals'])) == valid


def test_count_bound_missing_metadata():
    assert checks.count_bound_v2(DraftAnswerV2(**draft('SELECT 1')), {}, ['deals'])[0]['severity'] == 'fail'


@pytest.mark.parametrize('name', ['CLARIFY', 'PLAN', 'EXECUTE', 'DRAFT'])
def test_prompts_include_semantic_definitions(name):
    layer = load_layer()
    text = getattr(build_prompts(), name)
    assert all(item in text for item in layer.dataset.conventions)
    assert all(metric.name in text and metric.sql in text for metric in layer.metrics.metrics)


def test_clarify_semantic_catalog():
    text = build_prompts().CLARIFY
    catalog = load_layer().metrics
    for dim in catalog.dimensions:
        assert all(value in text for value in (dim.name, dim.label, dim.column, dim.notes, *dim.synonyms))
    for metric in catalog.metrics:
        assert f'{metric.name}：{"、".join(metric.synonyms)}' in text
    for period in catalog.time_ranges:
        assert f'{period.name}（{period.label}）：{period.definition}' in text
    assert all(term in text for term in ('grade_band', '车况档', '<2.5', '2.5–3.5', '>=3.5', '无检测',
                                         'last_quarter', '最近完整自然季度', 'last_90_days', '[T-89天, T]'))


def test_clarify_decision_boundaries():
    text = build_prompts().CLARIFY
    assert all(rule in text for rule in (
        '不要为了提供更完美的答案追加非必要追问', '只有缺少尚未由系统约定确定的必要参数时才澄清',
        '以数据截止日 T 为基准', '绝不以今天或现实日历为基准', '最近 N 天、上个季度、上个完整季度',
        '问题未写出 T 不算缺参数', '不晚于 T 的最近一个该月', '不同指标使用不同字段不构成冲突',
        '按哪个时间算', '按发生时间', '委托分析、解释原因、评估或说明局限时，直接进入分析',
        '各指标按各自默认时间字段处理', '仍必须澄清：用户主动问应选何种口径', '划算', '周转快',
        '占比分母不明', '对象范围不明', '这批车', '分组在语义层无定义', '东部和西部'))


def test_clarify_defaults_do_not_require_confirmation():
    text = build_prompts().CLARIFY
    assert all(rule in text for rule in (
        '日期、月份或时间字段时直接执行（needs_clarification=false）', '不要复述规则后再向用户确认',
        '跨表按其他表的维度筛选或分组', '按州、按车型', 'cancel_date 等其他日期列，均不构成时间口径冲突',
        '按所求指标自身的默认时间字段处理', '排名或“最高/前几”仅缺条数时直接进入分析', '不要追问取前几名',
        '地名、州名、品牌、车型、车身类型', 'SUV、佛罗里达州', '规范映射在执行阶段查库处理',
        '不要在澄清阶段猜测字段无对应值或追问取值范围', '仅当“这批车”等指代不明时才就对象范围澄清'))


@pytest.mark.parametrize('name,digest', [
    ('PLAN', '13c9770d11e59a6efbc8ac84a081eebd4f0cf7a0ef30df9296113d0a334deebb'),
    ('EXECUTE', '9c909facecbb568ea0e1458bed1f948e0c72f9323ca08a2eb7bb83a004e61649'),
    ('DRAFT', '21fbdc70eec5793c456971e0c2d7ff0ebefa75ece0bf60151815edfe07c5a760'),
])
def test_non_clarify_prompt_baseline(name, digest):
    assert hashlib.sha256(getattr(build_prompts(), name).encode()).hexdigest() == digest


def test_model_schemas_are_separate():
    assert 'score_5' in KeyNumberV2.model_json_schema()['properties']['unit']['enum']
    assert 'score_5' not in KeyNumber.model_json_schema()['properties']['unit']['enum']
    assert 'KeyNumberV2' in DraftAnswerV2.model_json_schema()['$defs']
    assert 'KeyNumberV2' not in DraftAnswer.model_json_schema()['$defs']


def test_context_preserves_warnings_and_compiled_sql():
    result = dict(ok=True, sql='SELECT 1', guard_warnings=[dict(rule='R4', message='R4：可能扇出')], preview=[{'text': 'x'*9000}])
    summary = json.loads(context.tool_summary(result, profile='v2'))
    assert summary['guard_warnings'] == result['guard_warnings'] and summary['sql'] == 'SELECT 1'
    assert 'guard_warnings' not in context.tool_summary(result)


def test_multitable_schema_summary(tools):
    summary = context.schema_summary(tools.call('describe_schema', {}))
    assert 'auction_lots' in summary and 'inspection_id' in summary and 'conventions' in summary


def test_agent_profile_does_not_enable_service_profile():
    assert resolve_agent_profile('v2').name == 'v2'
    assert resolve_agent_profile().name == 'v1'
    with pytest.raises(ValueError, match='v2 尚未接入'):
        resolve_profile('v2')
