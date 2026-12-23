"""线程池批量评测；主线程串行追加记录，组合键支持续跑。"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import threading
import uuid
import warnings
import yaml
from openai import APIConnectionError
from agent.llm import OpenAICompatLLM
from agent.models import MIN_ATTEMPT_SECONDS, AgentConfig, AgentResult
from agent.run import run_agent
from agent import tracing
from tools.client import ToolClient
from evals.schema import RunRecord, Scores, load_tasks, read_jsonl, task_files
from evals.graders import grade
from evals.constraints import check_constraints
from evals.failure import classify


CONTRACT_VERSION = 'v1.32'
REPO_ROOT = Path(__file__).resolve().parents[1]

# 历史原因保留：T03 曾在建连后执行 SET，同进程多线程会冲突；现已改为建连时传入配置
# （tools/impl.py CONNECTION_SETTINGS，见 tests/test_tools.py 的无锁并发测试），这把锁已不是必需。
# 它只串行化数据库工具，LLM 请求仍并发。
_DATABASE_LOCK = threading.RLock()


class EvaluationTools:
    def __init__(self, client):
        self.client = client
        self.store = getattr(client, 'store', None)

    def call(self, name, args):
        if name in ('describe_schema', 'metrics_lookup', 'run_sql'):
            with _DATABASE_LOCK:
                return self.client.call(name, args)
        return self.client.call(name, args)


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def is_network_error(exc):
    return getattr(exc, 'status_code', None) == 429 or isinstance(
        exc, (ConnectionError, TimeoutError, APIConnectionError))


class RetryBudgetExceeded(RuntimeError):
    budget_exceeded = True


def retry_network(operation, sleep=time.sleep, *, before_attempt=None, before_sleep=None):
    for attempt in range(4):
        if before_attempt:
            before_attempt()
        try:
            return operation()
        except Exception as exc:
            if not is_network_error(exc):
                raise
            # 耗尽预算优先于重试次数耗尽；最后一次不再等待。
            if before_sleep:
                before_sleep(0 if attempt == 3 else 2 ** attempt, exc)
            if attempt == 3:
                raise
            sleep(2 ** attempt)


class RetryingLLM:
    """评测层重试；Agent 传入自己的起点，Judge 不绑定截止时间。"""
    def __init__(self, inner):
        self.inner = inner
        self.deadline = None
        self.last_error = None
        self.timeout_s = None

    def bind_budget(self, started, max_seconds, timeout_s, clock):
        self.deadline = started + max_seconds
        self.timeout_s = timeout_s
        self.clock = clock

    def set_timeout(self, seconds):
        if hasattr(self.inner, 'set_timeout'):
            self.inner.set_timeout(seconds)

    def check_remaining(self, delay=0, error=None):
        if error is not None:
            self.last_error = error
        remaining = self.deadline - self.clock()
        # delay=0 且已有异常表示第四次已失败：此时只判断是否已到截止时间。
        final_failure = error is not None and delay == 0
        if remaining <= 0 or (not final_failure and remaining - delay < MIN_ATTEMPT_SECONDS):
            detail = f'{type(self.last_error).__name__}: {self.last_error}' if self.last_error else '尚未发起请求'
            raise RetryBudgetExceeded('重试时间预算不足；最后异常：' + detail) from self.last_error
        return remaining

    def before_attempt(self):
        self.set_timeout(min(self.timeout_s, self.check_remaining()))

    def call(self, method, *args):
        self.last_error = None
        callbacks = {} if self.deadline is None else dict(
            before_attempt=self.before_attempt, before_sleep=self.check_remaining)
        try:
            reply = retry_network(lambda: getattr(self.inner, method)(*args), **callbacks)
        except Exception as exc:
            if not isinstance(exc, RetryBudgetExceeded):
                self.last_error = exc
            raise
        # 已恢复的网络错误不能让后续工具失败被误标为 network。
        self.last_error = None
        return reply

    def complete_json(self, *args):
        return self.call('complete_json', *args)

    def chat_with_tools(self, *args):
        return self.call('chat_with_tools', *args)


def error_result(exc, latency):
    return AgentResult(status='error', state={'steps': [], 'budget': {}, 'answer': {
        'conclusion': '', 'key_numbers': [], 'caveats': [f'{type(exc).__name__}: {exc}'], 'confidence': 'low'}},
        latency_s=latency, tokens=0)


def make_llm(factory, model):
    # 由评测层统一管理最多三次网络重试，避免与 SDK 重试相乘。
    inner = factory(model, max_retries=0) if factory is OpenAICompatLLM else factory(model)
    return RetryingLLM(inner)


def evaluated_llm(factory, model, args, run_id, role):
    llm = make_llm(factory, model)
    if getattr(args, '_cost_ledger', None) is not None:
        from evals.cost_budget import MeteredLLM
        llm.inner = MeteredLLM(llm.inner, args._cost_ledger, run_id, role, model)
    return llm


def evaluate_one(task, model, config_name, repeat, args, configs, runner, llm_factory, tool_factory, commit=None):
    if getattr(args, 'mock', False):
        from evals.mock import MockLLM
        result_reader = None
        llm_factory = lambda _: MockLLM(task, lambda ref: result_reader(ref))
    run_id = 'eval_' + uuid.uuid4().hex
    config = AgentConfig(model=model, **configs[config_name])
    started = time.perf_counter()
    llm = None
    try:
        llm = evaluated_llm(llm_factory, model, args, run_id, 'agent')
        metadata = dict(eval_run=args.name, task_id=task.task_id, config_name=config_name, repeat=str(repeat))
        scope = nullcontext()
        if tracing.enabled():
            from langfuse import propagate_attributes
            scope = propagate_attributes(metadata=metadata)
        selected = getattr(args, 'dataset', 'v1')
        options = {}
        if selected == 'v2':
            from dataset import resolve_agent_profile
            profile = resolve_agent_profile(selected)
            options['profile'] = profile
            tools = tool_factory.for_profile(profile, db_path=args.db, session_id=run_id, backend='inprocess',
                                             semantic_path=args.semantic, runs_dir=str(Path(args.runs_dir) / args.name / 'tools'))
        else:
            tools = tool_factory(args.db, run_id, backend='inprocess')
        with scope, tools as client:
            caller = EvaluationTools(client).call
            if getattr(args, 'mock', False):
                references = set()
                def result_reader(ref):
                    if ref not in references:
                        raise ValueError('只能读取本次成功工具调用产生的结果引用')
                    frame = client.store.read(ref)
                    return frame.astype(object).where(frame.notna(), None).to_dict(orient='records')
                def mock_caller(name, arguments):
                    reply = caller(name, arguments)
                    if reply.get('ok') and reply.get('result_ref'):
                        references.add(reply['result_ref'])
                    return reply
                mock_caller.result_reader = client.store.read
                tool_call = mock_caller
            else:
                tool_call = caller
            result = runner(task.question, config, tool_call, llm, tool_schemas=client.tool_schemas(), **options)
    except Exception as exc:
        result = error_result(exc, time.perf_counter() - started)
        result.state.update(error_category='network' if is_network_error(exc) else 'agent', error_type=type(exc).__name__)
    if result.status in ('error', 'budget_exceeded'):
        error = llm.last_error if llm is not None else None
        result.state.setdefault('error_category', 'budget' if result.status == 'budget_exceeded' else 'network' if error and is_network_error(error) else 'agent')
        result.state.setdefault('error_type', type(error).__name__ if error else None)
    try:
        judge = evaluated_llm(llm_factory, args.judge_model, args, run_id, 'judge') if task.gold.type == 'rubric' and result.status == 'answered' else None
        # Judge 失败（重试 2 次后）不会抛错：correct 为 None，status 保持 agent 原值（契约 6.4 v1.18）。
        from evals.judge_audit import audit_scope
        audit = (audit_scope(Path(args.runs_dir) / args.name, task.task_id, repeat, run_id)
                 if getattr(args, 'dataset', 'v1') == 'v2' and judge is not None else nullcontext())
        with audit:
            scores = grade(task, result, judge, args.judge_model)
        scores.constraints = (check_constraints(task, result, args.semantic, dataset='v2')
                              if getattr(args, 'dataset', 'v1') == 'v2' else check_constraints(task, result, args.semantic))
    except Exception as exc:
        # 不伪造 Judge 分数；保留已有 Agent 轨迹与 Token，记录评测失败。
        result.status = 'error'
        result.state.update(error_category='eval', error_type=type(exc).__name__)
        result.state.setdefault('answer', {})
        if result.state['answer'] is None:
            result.state['answer'] = {}
        result.state['answer'].setdefault('caveats', []).append(f'评测失败: {type(exc).__name__}: {exc}')
        result.state['answer']['confidence'] = 'low'
        scores = Scores(correct=False)
    try:
        return build_record(task, model, config_name, repeat, args, configs, run_id, result, scores, commit)
    except Exception as exc:
        # 结果无法生成合法记录（如 key_numbers 不合规）时记为 error，不中断整批；保留 Token 与 trace_id。
        broken = error_result(exc, result.latency_s)
        broken.state.update(error_category='eval', error_type=type(exc).__name__)
        broken.state['answer']['caveats'] = [f'记录生成失败: {type(exc).__name__}: {exc}'[:500]]
        broken.state['budget'] = result.state.get('budget', {})
        broken.tokens, broken.trace_id = result.tokens, result.trace_id
        return build_record(task, model, config_name, repeat, args, configs, run_id, broken, Scores(correct=False), commit)


def build_record(task, model, config_name, repeat, args, configs, run_id, result, scores, commit=None):
    failure, source = classify(task, result, scores)
    answer = result.state.get('answer') or {}
    budget = result.state.get('budget', {})
    steps = result.state.get('steps', [])
    record_type = RunRecord
    if getattr(args, 'dataset', 'v1') == 'v2':
        from evals.schema_v2 import RunRecordV2
        record_type = RunRecordV2
    return record_type(task_id=task.task_id, run_id=run_id, repeat=repeat, eval_run=args.name, config_name=config_name,
        config=dict(model=model, **configs[config_name]), status=result.status, confidence=answer.get('confidence'),
        clarified=result.status == 'clarification_needed',
        final={k: answer.get(k, '' if k == 'conclusion' else []) for k in ('conclusion', 'key_numbers', 'caveats')},
        scores=scores, failure_type=failure, failure_type_source=source, trace_id=result.trace_id,
        latency_s=result.latency_s, tokens=dict(input=budget.get('input_tokens', 0), output=budget.get('output_tokens', 0),
        cache_hit=budget.get('cache_hit_tokens', 0), total=result.tokens),
        steps_summary={**{p: sum(s['phase'] == p for s in steps) for p in ('prepare', 'execute', 'check')},
                       'errors': sum(not s['ok'] for s in steps)}, git_commit=commit,
        error_category=result.state.get('error_category'), error_type=result.state.get('error_type'),
        lookup_terms_raw_count=result.state.get('lookup_terms_raw_count'),
        clarification=result.state.get('clarification') if result.status == 'clarification_needed' else None)


def record_key(row):
    return row['task_id'], row['config']['model'], row['config_name'], row['repeat']


def git_state():
    """运行时 HEAD 的 commit 与工作区是否有未提交改动；不在 git 仓库中时均为 None。"""
    def git(*command):
        done = subprocess.run(['git', *command], cwd=REPO_ROOT, capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else None
    commit = git('rev-parse', 'HEAD')
    status = git('status', '--porcelain')
    return commit, None if status is None else bool(status)


def load_existing(path, record_type=RunRecord):
    """读取已有记录。最后一行不完整（进程被强制终止）时丢弃该行、打印警告，并从文件中截掉它，
    避免后续追加的记录接在半行后面（契约 6.8 v1.18）。其他行损坏时报错。"""
    if not path.exists():
        return []
    data = path.read_bytes()
    if data and not data.endswith(b'\n'):
        tail = data[data.rfind(b'\n') + 1:]
        try:
            record_type.model_validate(json.loads(tail))
            with path.open('ab') as handle:   # 记录完整、只缺换行：补上换行
                handle.write(b'\n')
        except ValueError:
            warnings.warn(f'{path} 最后一行不完整，已丢弃：{tail[:80]!r}', UserWarning)
            with path.open('r+b') as handle:
                handle.truncate(len(data) - len(tail))
    rows = []
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        if line.strip():
            try:
                rows.append(record_type.model_validate(json.loads(line)).model_dump(mode='json'))
            except ValueError as exc:
                raise ValueError(f'{path} 第 {number} 行损坏，无法续跑：{exc}') from exc
    return rows


def select_tasks(args):
    tasks = load_tasks(args.tasks)
    if args.filter:
        key, values = args.filter.split('=', 1)
        if key != 'category' or not set(values.split(',')) <= {'L1', 'L2', 'L3', 'AMB', 'SYN'}:
            raise ValueError('--filter 仅支持 category=L1,L2,L3,AMB,SYN')
        tasks = [t for t in tasks if t.category in values.split(',')]
    tasks = [t for t in tasks if (t.verified or args.include_unverified) and not (args.skip_l3 and t.category == 'L3')]
    for task in tasks:
        task.ready()
    if any(t.category == 'L3' for t in tasks) and not args.judge_model:
        raise ValueError('选题包含 L3：请传入 --judge-model <模型名>，或添加 --skip-l3 显式跳过 L3')
    return tasks


def run_batch(args, runner=run_agent, llm_factory=OpenAICompatLLM, tool_factory=ToolClient):
    dataset = getattr(args, 'dataset', 'v1')
    tracing_enabled = bool(tracing.enabled())
    if dataset == 'v2':
        tracing_enabled = tracing_enabled or any(os.environ.get(name) for name in (*tracing.KEY_ENV, *tracing.HOST_ENV))
        if tracing_enabled:
            raise ValueError('v2 禁止启用追踪（tracing_enabled）；请仅在运行进程中清除追踪环境变量')
    elif getattr(args, 'mock', False) and tracing_enabled:
        raise ValueError('mock 演练禁止启用追踪；请仅在演练进程中清除追踪环境变量')
    if getattr(args, 'mock', False) and dataset != 'v2':
        raise ValueError('离线批量演练目前只支持 --dataset v2')
    if dataset not in ('v1', 'v2'):
        raise ValueError('不支持的数据集')
    if dataset == 'v2':
        from dataset.v2 import PROFILE, require_database
        if args.db == 'data/car_sales.duckdb':
            args.db = str(PROFILE.db_path)
        if args.semantic == 'semantic/metrics.yaml':
            args.semantic = str(PROFILE.semantic_path)
        require_database(args.db)
    tasks = select_tasks(args)
    models, names = list(dict.fromkeys(args.models.split(','))), list(dict.fromkeys(args.configs.split(',')))
    registry = yaml.safe_load(Path(args.registry).read_text())['models']
    configs = yaml.safe_load(Path(args.config_file).read_text())
    if args.workers < 1 or args.repeats < 1 or Path(args.name).name != args.name or args.name in ('.', '..'):
        raise ValueError('workers/repeats 须为正数，name 须为单个目录名')
    if not set(models + ([args.judge_model] if args.judge_model else [])) <= set(registry):
        raise ValueError('模型未注册')
    if not set(names) <= set(configs):
        raise ValueError('未知消融配置')
    if args.judge_model in models:
        warnings.warn(f'{args.judge_model} 同时担任被评测模型和 Judge，存在自我偏好风险', UserWarning)
    directory = Path(args.runs_dir) / args.name
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'results.jsonl'
    hashes = {str(p.resolve()): hashlib.sha256(p.read_bytes()).hexdigest() for p in task_files(args.tasks)}
    commit, dirty = git_state()
    if dirty:
        warnings.warn('工作区有未提交改动：正式评测（基线、消融、模型对比）须在工作区干净时运行', UserWarning)
    # 契约 6.8：续跑只用于中断后补跑，以下各项须与首次运行的 manifest 完全相同。
    identity = dict(git_commit=commit, dirty=dirty, contract_version=CONTRACT_VERSION, task_hashes=hashes,
                    models=sorted(models), configs=sorted(names), repeats=args.repeats, judge_model=args.judge_model,
                    task_ids=sorted(t.task_id for t in tasks), config_definitions=configs)
    if dataset != 'v1':
        identity['dataset'] = dataset
        identity['tracing_enabled'] = tracing_enabled
    if getattr(args, 'mock', False):
        identity['mock'] = True
    manifest_path = directory / 'manifest.json'
    previous = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
    if previous:
        original_limit = previous.get('max_cost_cny', previous.get('cost', {}).get(
            'max_cost_cny', previous.get('args', {}).get('max_cost_cny')))
        if hasattr(args, 'max_cost_cny') and args.max_cost_cny != original_limit:
            raise ValueError(f'续跑 --max-cost-cny 与原 manifest 不一致：原值 {original_limit!r}，'
                             f'本次 {args.max_cost_cny!r}；请沿用原上限或使用新的 --name')
        if original_limit is not None:
            args.max_cost_cny = original_limit
    metered = dataset == 'v2' or hasattr(args, 'max_cost_cny') or bool(previous and 'cost_prices' in previous)
    if metered:
        identity['max_cost_cny'] = getattr(args, 'max_cost_cny', None)
        identity['cost_prices'] = {model: {key: value for key, value in registry[model].items()
                                         if key.startswith('price_')} for model in sorted(set(models + ([args.judge_model] if args.judge_model else [])))}
    public_args = {key: value for key, value in vars(args).items() if not key.startswith('_')
                   and not (key == 'dataset' and value == 'v1')}
    if previous:
        if previous.get('mock', False) != getattr(args, 'mock', False):
            raise ValueError('同名续跑 mock 模式不一致')
        if previous.get('dataset', 'v1') != dataset:
            raise ValueError('同名续跑 dataset 不一致')
        changed = [key for key, value in identity.items()
                   if (original_limit if key == 'max_cost_cny' else previous.get(key)) != value]
        if changed:
            raise ValueError(f'同名续跑与首次运行不一致（{", ".join(changed)}）；'
                             '续跑只用于中断后补跑，需要增加模型、配置或重复次数时请使用新的 --name')
        manifest = previous
        if metered:
            manifest['max_cost_cny'] = identity['max_cost_cny']
        manifest.setdefault('resumes', []).append(dict(started_at=utcnow(), command=sys.argv))
        manifest['ended_at'] = None
    else:
        manifest = dict(command=sys.argv, args=public_args, **identity, started_at=utcnow(), ended_at=None,
                        execution_mode='real_agent' if runner is run_agent else 'injected_test_runner',
                        tasks=[t.model_dump(mode='json') for t in tasks], resumes=[])
    if getattr(args, 'mock', False):
        manifest['execution_mode'] = 'mock_models_real_tools'
    record_type = RunRecord
    if dataset == 'v2':
        from evals.schema_v2 import RunRecordV2
        record_type = RunRecordV2
    existing = load_existing(path, record_type)
    if metered:
        from evals.cost_budget import CostLedger
        ledger_path = directory / 'usage.json'
        if existing and not ledger_path.exists():
            raise ValueError('续跑缺少费用账本，无法核对主模型和 Judge 用量')
        args._cost_ledger = CostLedger(ledger_path, identity['cost_prices'], getattr(args, 'max_cost_cny', None))
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    done = {record_key(r) for r in existing}
    jobs = [j for j in itertools.product(tasks, models, names, range(1, args.repeats + 1))
            if (j[0].task_id, j[1], j[2], j[3]) not in done]
    total = len(existing) + len(jobs)
    with ThreadPoolExecutor(max_workers=args.workers) as pool, path.open('a', encoding='utf-8') as output:
        def completed():
            if not metered:
                futures = [pool.submit(evaluate_one, *job, args, configs, runner, llm_factory, tool_factory, commit) for job in jobs]
                yield from as_completed(futures)
                return
            remaining, pending = iter(jobs), set()
            while True:
                with args._cost_ledger.lock:
                    while len(pending) < args.workers and not args._cost_ledger.exhausted():
                        job = next(remaining, None)
                        if job is None:
                            break
                        pending.add(pool.submit(evaluate_one, *job, args, configs, runner, llm_factory, tool_factory, commit))
                if not pending:
                    break
                finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                yield from finished
        for future in completed():
            record = future.result()
            output.write(record.model_dump_json() + '\n')
            output.flush()
            existing.append(record.model_dump(mode='json'))
            print(f"{len(existing)}/{total} 正确率={sum(r['scores']['correct'] is True for r in existing)/len(existing):.1%} tokens={sum(r['tokens']['total'] for r in existing)}")
    manifest['ended_at'] = utcnow()
    if metered:
        args._cost_ledger.save()
        manifest['cost'] = dict(**args._cost_ledger.totals(), max_cost_cny=args._cost_ledger.limit,
                               stopped_by_cost=len(existing) < total and args._cost_ledger.exhausted())
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    if not args.no_report:
        from evals.report import generate_report
        generate_report(directory, args.reports_dir, args.registry)
    return existing


def parser():
    p = argparse.ArgumentParser()
    p.add_argument('--dataset', choices=['v1', 'v2'], default=argparse.SUPPRESS)
    p.add_argument('--max-cost-cny', type=float, default=argparse.SUPPRESS)
    p.add_argument('--mock', action='store_true', default=argparse.SUPPRESS)
    for name in ('tasks', 'models', 'name'):
        p.add_argument('--' + name, required=True)
    p.add_argument('--configs', default='full')
    p.add_argument('--repeats', type=int, default=1)
    p.add_argument('--workers', type=int, default=4)
    p.add_argument('--filter')
    p.add_argument('--judge-model')
    for name in ('include-unverified', 'skip-l3', 'no-report'):
        p.add_argument('--' + name, action='store_true')
    for name, default in {'db': 'data/car_sales.duckdb', 'semantic': 'semantic/metrics.yaml',
                          'registry': 'config/models.yaml', 'config-file': 'evals/configs.yaml',
                          'runs-dir': 'runs/eval', 'reports-dir': 'reports/eval'}.items():
        p.add_argument('--' + name, default=default)
    return p


def main():
    p = parser()
    try:
        run_batch(p.parse_args())
    except ValueError as exc:
        p.error(str(exc))


if __name__ == '__main__':
    main()
