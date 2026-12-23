"""真实 LangGraph 主循环；仅依赖注入的 LLM 和 ToolCaller。"""
import json
import time
from typing import Callable

from langchain_core.runnables import RunnableLambda
from langgraph.graph import StateGraph, START, END

from agent import checks, context, prompts
from agent.llm import INVALID_ARGUMENTS, LLMOutputError
from agent.models import (MIN_ATTEMPT_SECONDS, AgentState, Answer, CheckResult, ClarifyDecision, DraftAnswer, Plan, StepResult)
from dataset import DatasetProfile, resolve_agent_profile

ToolCaller = Callable[[str, dict], dict]


class StopFlow(Exception):
    """当前调用已记账，交给确定性回答节点结束。"""


class AgentNodes:
    def __init__(self, config, tool_caller, llm, tool_schemas, started, *, profile: DatasetProfile | None = None):
        self.profile = resolve_agent_profile(profile)
        self.config, self.tool_caller, self.llm = config, tool_caller, llm
        self.schemas = [s for s in tool_schemas if config.semantic_layer or s['function']['name'] != 'metrics_lookup']
        self.allowed = {s['function']['name'] for s in self.schemas}
        self.started = started
        self.prompts = prompts
        self.draft_model, self.answer_model = DraftAnswer, Answer
        if self.profile.name == 'v2':
            from agent.models_v2 import DraftAnswerV2, AnswerV2
            from agent.prompts_v2 import build_prompts
            from dataset.v2_layer import load_layer
            store = getattr(getattr(tool_caller, '__self__', None), 'store', None)
            self.result_reader = getattr(store, 'read', None) or getattr(tool_caller, 'result_reader', None)
            self.layer = load_layer(self.profile.semantic_path.parent)
            self.prompts = build_prompts(self.profile.semantic_path.parent)
            self.draft_model, self.answer_model = DraftAnswerV2, AnswerV2

    def summarize_tool(self, result):
        return context.tool_summary(result, profile=self.profile) if self.profile.name == 'v2' else context.tool_summary(result)

    def stop(self, state, reason, status='budget_exceeded'):
        state.update(status=status, stop_reason=reason)
        raise StopFlow(reason)

    def refresh_time(self, state):
        state['budget'].elapsed_s = time.perf_counter() - self.started

    def guard(self, state, kind=None):
        self.refresh_time(state)
        if state['budget'].elapsed_s >= self.config.max_seconds:
            self.stop(state, '耗时预算已超限')
        if kind and getattr(state['budget'], kind) >= getattr(self.config, 'max_' + kind):
            self.stop(state, f'{kind} 预算已用尽，停止新增调用')

    def call_llm(self, state, method, *args, on_timeout=None):
        self.guard(state, 'llm_calls')
        remaining = self.config.max_seconds - state['budget'].elapsed_s
        if remaining < MIN_ATTEMPT_SECONDS:
            self.stop(state, '剩余时间不足 1 秒，停止新增模型调用')
        if hasattr(self.llm, 'bind_budget'):
            self.llm.bind_budget(self.started, self.config.max_seconds, self.config.llm_timeout_s, time.perf_counter)
        elif hasattr(self.llm, 'set_timeout'):
            # 同步请求无法从外部打断，所以把剩余时间预算直接作为本次请求的超时上限。
            self.llm.set_timeout(min(self.config.llm_timeout_s, remaining))
        state['budget'].llm_calls += 1
        try:
            reply, usage = getattr(self.llm, method)(*args)
        except LLMOutputError as exc:
            self.add_usage(state, exc.usage)   # 回复不可用，但这次调用已经计费
            raise
        self.add_usage(state, usage)
        budget = state['budget']
        self.refresh_time(state)
        if on_timeout and budget.elapsed_s >= self.config.max_seconds:
            on_timeout(reply)   # 回复已经付费拿到，交给调用方保留后再中止
        self.guard(state)
        return reply

    def add_usage(self, state, usage):
        budget = state['budget']
        budget.input_tokens += usage.input_tokens
        budget.output_tokens += usage.output_tokens
        budget.cache_hit_tokens += usage.cache_hit_tokens
        budget.tokens = budget.input_tokens + budget.output_tokens

    def call_tool(self, state, name, args, phase):
        # 契约 5.4（v1.12）：max_tool_calls 只限制 execute 阶段；Budget.tool_calls 仍统计全部阶段。
        self.guard(state)
        executed = sum(1 for s in state['steps'] if s.phase == 'execute')
        if phase == 'execute' and executed >= self.config.max_tool_calls:
            self.stop(state, 'execute 阶段的工具调用预算已用尽，停止新增调用')
        state['budget'].tool_calls += 1
        started = time.perf_counter()
        try:
            if phase == 'execute' and name not in self.allowed:
                result = {'ok': False, 'error': {'type': 'forbidden', 'message': '工具不在当前允许列表中', 'retryable': False}}
            elif INVALID_ARGUMENTS in args:
                result = {'ok': False, 'error': {'type': 'invalid_input', 'retryable': True,
                          'message': f'工具参数不是合法 JSON，请重新生成参数：{str(args[INVALID_ARGUMENTS])[:200]}'}}
            else:
                # 包成 Runnable 调用，开启 Langfuse 时工具调用作为当前节点的子观测记录；未开启时等同直接调用。
                result = RunnableLambda(lambda a: self.tool_caller(name, a)).invoke(
                    args, config={'run_name': f'tool:{name}', 'tags': ['tool', phase]})
        except Exception as exc:
            result = {'ok': False, 'error': {'type': 'internal', 'message': f'ToolCaller 异常: {type(exc).__name__}', 'retryable': False}}
        error = result.get('error')
        state['steps'].append(StepResult(phase=phase, index=len(state['steps']) + 1, tool=name, args=args,
            ok=result['ok'], error_type=error['type'] if error else None, result_ref=result.get('result_ref'),
            summary=self.summarize_tool(result), elapsed_s=time.perf_counter() - started))
        if result['ok']:
            state.update(last_failed_tool=None, consecutive_errors=0)
        else:
            state['consecutive_errors'] = state['consecutive_errors'] + 1 if state['last_failed_tool'] == name else 1
            state['last_failed_tool'] = name
        self.guard(state)
        if state['consecutive_errors'] > self.config.max_retries_per_error:
            self.stop(state, f'{name} 连续工具错误超限', 'error')
        return result

    def wrapped(self, name):
        def node(state):
            state['visited_nodes'].append(name)
            try:
                getattr(self, name)(state)
            except StopFlow:
                pass
            except Exception as exc:
                timed_out = getattr(exc, 'budget_exceeded', False) or (
                    hasattr(self.llm, 'bind_budget') and time.perf_counter() - self.started >= self.config.max_seconds)
                status = 'budget_exceeded' if timed_out else 'error'
                state.update(status=status, stop_reason=f'{name} 节点失败：{type(exc).__name__}: {exc}')
            self.refresh_time(state)
            return state
        return node

    def clarify(self, state):
        # 输入问题/补充；先取一次 schema（plan 复用）；输出澄清请求；追问结束，否则规划或中止回答。
        self.guard(state)
        schema = self.call_tool(state, 'describe_schema', {}, 'prepare')
        state['schema_text'] = context.schema_summary(schema)
        if not self.config.clarify or state['clarification_answer'] is not None:
            return
        # 契约 5.4（v1.12）：数据背景由 describe_schema 的结果自动生成，不手工维护字段清单。
        system = self.prompts.CLARIFY + '\n' + self.prompts.CLARIFY_SCHEMA + state['schema_text']
        if self.profile.name == 'v2':
            self.guard(state, 'llm_calls')
            metadata = self.tool_caller('metrics_lookup', {'query': ''}).get('data_context', {})
            if metadata.get('data_min_date') and metadata.get('data_max_date'):
                system += (f"\n数据起始日 data_min_date={metadata['data_min_date']}；"
                           f"数据截止日 T（data_max_date）={metadata['data_max_date']}。")
        decision = self.call_llm(state, 'complete_json', system, context.clarify_text(state), ClarifyDecision)
        if decision.needs_clarification:
            state.update(clarification=decision.request, status='clarification_needed')

    def plan(self, state):
        # 输入问题和澄清节点取到的 schema；准备语义层并生成计划；然后执行或中止回答。
        if self.config.semantic_layer:
            result = self.call_tool(state, 'metrics_lookup', {'query': context.metric_query(state)}, 'prepare')
            state['resolved_metrics'] = result.get('matches', [])
            state['data_context'] = result.get('data_context', {})
        text = context.planning_context(state, state['schema_text'], state['data_context'])
        plan = self.call_llm(state, 'complete_json', self.prompts.PLAN, text, Plan)
        state['plan'] = plan.tasks
        state['lookup_terms_raw_count'] = plan.lookup_terms_raw_count
        if self.config.semantic_layer:
            # 整句问题常常匹配不上同义词，再用规划给出的短词逐个查询，按 name 合并去重。
            for term in plan.lookup_terms:
                result = self.call_tool(state, 'metrics_lookup', {'query': term}, 'prepare')
                known = {m['name'] for m in state['resolved_metrics']}
                state['resolved_metrics'] += [m for m in result.get('matches', []) if m['name'] not in known]
                state['data_context'] = state['data_context'] or result.get('data_context', {})

    def execute(self, state):
        # 输入计划/上次检查；循环取证并生成草稿；然后检查或中止回答。
        if not state['messages']:
            state['messages'] = [{'role': 'system', 'content': self.prompts.EXECUTE}, {'role': 'user', 'content':
                context.planning_context(state, state['schema_text'], state['data_context'])}]
        elif state['check'] and state['check'].action == 'retry':
            state['messages'].append({'role': 'user', 'content': self.prompts.RETRY + json.dumps(state['check'].issues, ensure_ascii=False)})
        while True:
            reply = self.call_llm(state, 'chat_with_tools', state['messages'], self.schemas)
            state['messages'].append(context.assistant_message(reply))
            if not reply.tool_calls:
                # 草稿返回后才发现超时：保留草稿，直接进入回答（budget_exceeded、low），不再调用工具或 LLM。
                state['draft'] = self.call_llm(state, 'complete_json', self.prompts.DRAFT,
                    json.dumps(state['messages'], ensure_ascii=False), self.draft_model,
                    on_timeout=lambda draft: state.update(draft=draft))
                return
            for call in reply.tool_calls:
                result = self.call_tool(state, call['name'], call['args'], 'execute')
                state['messages'].append({'role': 'tool', 'tool_call_id': call['id'], 'content': self.summarize_tool(result)})

    def self_check(self, state):
        if self.profile.name == 'v2':
            return self.self_check_v2(state)
        # 输入草稿和轨迹；确定性检查；最多一次回到执行，否则回答。
        if not self.config.self_check:
            state['check'] = None
            return
        draft = state['draft']
        issues = checks.value_range(draft) + checks.sample_size(draft) + checks.traceability(draft, state['steps'])
        if self.config.semantic_layer:
            issues += checks.metric_consistency(draft, state['resolved_metrics'])
        # 即使覆盖查询触及预算，也保留已经得到的检查问题。
        failed = any(i['severity'] == 'fail' for i in issues)
        state['check'] = CheckResult(passed=not failed, issues=issues, action='low_confidence' if failed else 'pass')
        result = self.call_tool(state, 'run_sql', {'sql': "SELECT value FROM meta WHERE key = 'sparse_periods'"}, 'check')
        try:
            if not result['ok']:
                raise ValueError('查询失败')
            periods = json.loads(result['preview'][0]['value'])
            issues += checks.coverage(draft, periods)
        except (ValueError, KeyError, IndexError, TypeError):
            issues.append(checks.issue('coverage', 'warn', '数据覆盖信息不可用，无法核验稀疏区间'))
        failed = any(i['severity'] == 'fail' for i in issues)
        action = 'pass'
        if failed:
            action = 'retry' if state['check_retries'] == 0 else 'low_confidence'
            if action == 'retry':
                state['check_retries'] += 1
        state['check'] = CheckResult(passed=not failed, issues=issues, action=action)

    def self_check_v2(self, state):
        if not self.config.self_check:
            state['check'] = None
            return
        draft = state['draft']
        issues = checks.value_range_v2(draft, state['steps'], self.result_reader) + checks.sample_size(draft) + checks.traceability(draft, state['steps'])
        if self.config.semantic_layer:
            issues += checks.metric_consistency_v2(draft, state['resolved_metrics'], self.layer)
        failed = any(item['severity'] == 'fail' for item in issues)
        state['check'] = CheckResult(passed=not failed, issues=issues, action='low_confidence' if failed else 'pass')
        keys = ['sparse_periods', *[name + '_row_count' for name in self.layer.dataset.db_tables_allowed]]
        selected = ', '.join("'" + key.replace("'", "''") + "'" for key in keys)
        result = self.call_tool(state, 'run_sql', {'sql': f'SELECT key, value FROM meta WHERE key IN ({selected})'}, 'check')
        if result['ok']:
            meta = {row['key']: row['value'] for row in result['preview']}
            issues += checks.count_bound_v2(draft, meta, self.layer.dataset.db_tables_allowed)
            try:
                issues += checks.coverage(draft, json.loads(meta['sparse_periods']))
            except (ValueError, KeyError, TypeError):
                issues.append(checks.issue('coverage', 'warn', '数据覆盖信息不可用'))
        else:
            issues.append(checks.issue('count_bound', 'fail', '业务表行数元数据查询失败'))
        failed = any(item['severity'] == 'fail' for item in issues)
        action = 'retry' if failed and state['check_retries'] == 0 else 'low_confidence' if failed else 'pass'
        if action == 'retry':
            state['check_retries'] += 1
        state['check'] = CheckResult(passed=not failed, issues=issues, action=action)

    def answer(self, state):
        # 输入草稿/中止原因/检查；不调用模型，确定性组装 Answer 后结束。
        draft, check = state['draft'], state['check']
        reason = state['stop_reason']
        caveats = [i['message'] for i in check.issues] if check else []
        if self.profile.name == 'v2':
            for step in state['steps']:
                try:
                    warnings = json.loads(step.summary).get('guard_warnings', [])
                except ValueError:
                    warnings = []
                caveats.extend(item['message'] for item in warnings if item['message'] not in caveats)
        if reason:
            caveats.append(reason)
        time_range = None
        if draft:
            if draft.time_start is not None and draft.time_end is not None:
                time_range = f'{draft.time_start.isoformat()} 至 {draft.time_end.isoformat()}（含两端）'
            caveats.append('所用时间范围：' + (time_range or '草稿未提供明确时间范围'))
        else:
            caveats.append('所用时间范围：未完成分析，尚未确定')
        low = state['status'] in ('budget_exceeded', 'error') or (check and check.action == 'low_confidence')
        warn = check and any(i['severity'] == 'warn' for i in check.issues)
        evidence = []
        if draft:
            sources = {s.result_ref: s for s in state['steps'] if s.ok and s.result_ref}
            for number in draft.key_numbers:
                if number.result_ref in sources:
                    evidence.append({'step_index': sources[number.result_ref].index, 'result_ref': number.result_ref,
                                     'description': f'{number.name}：{number.value} {number.unit}'})
        state['answer'] = self.answer_model(conclusion=draft.conclusion if draft else f'未完成分析，暂无可靠结论：{reason or "未生成草稿"}',
            key_numbers=draft.key_numbers if draft else [], evidence=evidence, confidence='low' if low else 'medium' if warn else 'high', caveats=caveats,
            time_range_used=time_range, metrics_used=draft.metrics_used if draft else [])


def build_graph(config, tool_caller, llm, tool_schemas, started, *, profile: DatasetProfile | None = None):
    nodes = AgentNodes(config, tool_caller, llm, tool_schemas, started, profile=profile)
    graph = StateGraph(AgentState)
    for name in ['clarify', 'plan', 'execute', 'self_check', 'answer']:
        graph.add_node(name, nodes.wrapped(name))
    stopped = lambda s: s['status'] in ('error', 'budget_exceeded')
    graph.add_edge(START, 'clarify')
    graph.add_conditional_edges('clarify', lambda s: END if s['status'] == 'clarification_needed' else 'answer' if stopped(s) else 'plan', [END, 'answer', 'plan'])
    graph.add_conditional_edges('plan', lambda s: 'answer' if stopped(s) else 'execute', ['answer', 'execute'])
    graph.add_conditional_edges('execute', lambda s: 'answer' if stopped(s) else 'self_check', ['answer', 'self_check'])
    graph.add_conditional_edges('self_check', lambda s: 'execute' if not stopped(s) and s['check'] and s['check'].action == 'retry' else 'answer', ['execute', 'answer'])
    graph.add_edge('answer', END)
    return graph.compile()
