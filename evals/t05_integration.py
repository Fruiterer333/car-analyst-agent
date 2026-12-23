"""T05 联调：用真实模型和 inprocess 工具跑指定题目，结果写入 reports/t05_runs/，终端只打印摘要。

用法：python -m evals.t05_integration --model deepseek L1-02 L1-01 ...
不打印、不保存任何密钥；Langfuse 是否接入由环境变量决定（契约 5.4）。
"""
import argparse
import json
from pathlib import Path
import re
import uuid

from agent.llm import OpenAICompatLLM
from agent.models import AgentConfig
from agent.run import run_agent
from tools.client import ToolClient

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'reports' / 't05_runs'
# SYN-01 的第三种问法。
EXTRA = {'SYN-01-3': '上个季度 SUV 一般卖多少钱？'}


def load_questions():
    text = (ROOT / 'evals' / 'm0_candidates.md').read_text(encoding='utf-8')
    rows = re.findall(r'^\| ((?:L1|L2|L3|AMB)-\d{2}) \| ([^|]+?) \|', text, re.M)
    return {**{qid: question.strip() for qid, question in rows}, **EXTRA}


def summarize(qid, model, result):
    state = result.state
    answer = state.get('answer') or {}
    draft = state.get('draft') or {}
    return {
        'id': qid, 'model': model, 'status': result.status, 'confidence': answer.get('confidence'),
        'clarified': state.get('clarification') is not None,
        'clarification': state.get('clarification'),
        'key_numbers': [(n['name'], n['value'], n['unit']) for n in draft.get('key_numbers', [])],
        'conclusion': answer.get('conclusion'),
        'tool_calls': state['budget']['tool_calls'], 'llm_calls': state['budget']['llm_calls'],
        'tokens': result.tokens, 'input_tokens': state['budget']['input_tokens'],
        'output_tokens': state['budget']['output_tokens'], 'latency_s': round(result.latency_s, 1),
        'trace_id': result.trace_id, 'stop_reason': state.get('stop_reason'),
        'steps': [(s['phase'], s['tool'], s['ok'], s['error_type']) for s in state['steps']],
        'check': state.get('check'), 'caveats': answer.get('caveats'),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ids', nargs='+')
    parser.add_argument('--model', required=True)
    parser.add_argument('--db', default=str(ROOT / 'data' / 'car_sales.duckdb'))
    parser.add_argument('--no-clarify', action='store_true', help='只用于连通性检查；3.4 一律用默认配置')
    parser.add_argument('--tag', default='', help='结果文件名后缀，避免覆盖同题的其他运行')
    args = parser.parse_args()
    questions = load_questions()
    config = AgentConfig(model=args.model, clarify=not args.no_clarify)
    llm = OpenAICompatLLM(config.model, timeout_s=config.llm_timeout_s, max_retries=config.llm_max_retries)
    OUT.mkdir(parents=True, exist_ok=True)
    for qid in args.ids:
        session = f't05_{qid.lower().replace("-", "_")}_{args.model}_{uuid.uuid4().hex[:6]}'
        with ToolClient(args.db, session, backend='inprocess') as client:
            result = run_agent(questions[qid], config, client.call, llm, tool_schemas=client.tool_schemas())
        (OUT / f'{qid}__{args.model}{args.tag}.json').write_text(result.model_dump_json(indent=2), encoding='utf-8')
        print(json.dumps(summarize(qid, args.model, result), ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
