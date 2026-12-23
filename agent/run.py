"""Agent 入口：核心支持假依赖，CLI 使用真实 LLM 和 inprocess 工具。"""
import argparse
from copy import deepcopy
from pathlib import Path
import time
import uuid

from agent import tracing
from agent.followup import resolve, unsafe_time, validate_source_dataset
from agent.graph import ToolCaller, build_graph
from agent.llm import LLMClient, OpenAICompatLLM
from agent.models import AgentConfig, AgentResult, Budget
from dataset import DatasetProfile, resolve_agent_profile


def run_agent(question: str, config: AgentConfig, tool_caller: ToolCaller,
              llm: LLMClient, clarification_answer: str | None = None,
              *, tool_schemas: list[dict] | None = None, followup_context: dict | None = None,
              profile: DatasetProfile | None = None) -> AgentResult:
    profile = resolve_agent_profile(profile)
    # 契约 5.3（v1.10）：缺少 tool_schemas 时抛 ValueError，通常传 ToolClient.tool_schemas()。
    if tool_schemas is None:
        raise ValueError('run_agent 缺少 tool_schemas，请传入 ToolClient.tool_schemas() 的返回值')
    started = time.perf_counter()
    initial = dict(question=question, clarification_answer=clarification_answer, clarification=None,
                   resolved_metrics=[], plan=[], steps=[], check=None, answer=None, budget=Budget(),
                   draft=None, data_context={}, schema_text='', messages=[], status='answered', stop_reason=None,
                   check_retries=0, last_failed_tool=None, consecutive_errors=0, visited_nodes=[])
    if followup_context is not None:
        initial['followup_context'] = deepcopy(followup_context)
        validate_source_dataset(initial, profile)
        if not config.clarify and (unsafe_time(initial) if profile.name == 'v1' else unsafe_time(initial, profile=profile)):
            initial['followup_time_disabled'] = True
    graph = build_graph(config, tool_caller, llm, tool_schemas, started, profile=profile)
    with tracing.trace_run(question, config, _session_id(tool_caller)) as trace:
        # 未接入 Langfuse 时 callbacks 为空，行为与之前完全一致。
        result = graph.invoke(initial, config={'callbacks': trace.callbacks} if trace.callbacks else None)
        if followup_context is not None:
            result['followup'] = resolve(result) if profile.name == 'v1' else resolve(result, profile=profile)
        answer = result['answer'].conclusion if result['answer'] else None
        trace.finish(result['status'], answer)
    elapsed = time.perf_counter() - started
    result['budget'].elapsed_s = elapsed
    # 统一转成 JSON 数据，保留日期、模型及全部内部状态。
    output = AgentResult(status=result['status'], state=result, latency_s=elapsed, tokens=result['budget'].tokens,
                         trace_id=trace.trace_id)
    return AgentResult.model_validate_json(output.model_dump_json())


def _session_id(tool_caller):
    """tool_caller 是 ToolClient.call 时取它的会话名，使 trace 与 runs/<session_id>/ 对应；否则新生成一个。"""
    store = getattr(getattr(tool_caller, '__self__', None), 'store', None)
    directory = getattr(store, 'directory', None)
    return directory.name if directory is not None else 'agent_' + uuid.uuid4().hex[:12]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('question')
    parser.add_argument('--model', required=True)
    parser.add_argument('--no-semantic', action='store_true')
    parser.add_argument('--no-clarify', action='store_true')
    parser.add_argument('--no-self-check', action='store_true')
    parser.add_argument('--db', default='data/car_sales.duckdb')
    parser.add_argument('--backend', choices=['inprocess', 'mcp'], default='inprocess')
    parser.add_argument('--dataset', default='v1')
    args = parser.parse_args()
    try:
        profile = resolve_agent_profile(args.dataset)
        if profile.name == 'v2':
            from dataset.v2 import require_database
            if args.db == parser.get_default('db'):
                args.db = str(profile.db_path)
            require_database(args.db)
    except ValueError as exc:
        parser.error(str(exc))
    config = AgentConfig(model=args.model, semantic_layer=not args.no_semantic,
                         clarify=not args.no_clarify, self_check=not args.no_self_check)
    try:
        llm = OpenAICompatLLM(config.model, timeout_s=config.llm_timeout_s, max_retries=config.llm_max_retries)
    except ValueError as exc:
        parser.error(str(exc))
    from tools.client import ToolClient  # 只有 CLI 适配具体工具实现。
    session = 'agent_' + uuid.uuid4().hex[:12]
    client = (ToolClient(args.db, session, backend=args.backend) if profile.name == 'v1' else
              ToolClient.for_profile(profile, db_path=args.db, session_id=session, backend=args.backend))
    with client:
        result = run_agent(args.question, config, client.call, llm, tool_schemas=client.tool_schemas(), profile=profile)
    text = result.model_dump_json(indent=2)
    (Path('runs') / session / 'result.json').write_text(text, encoding='utf-8')
    print(text)


if __name__ == '__main__':
    main()
