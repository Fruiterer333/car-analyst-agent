"""T06：构造题、临时数据库、FakeLLM 与假 Agent；不访问网络。"""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import duckdb
import pytest
import yaml
from agent.models import AgentResult
from agent.llm import FakeLLM, Usage, _usage
from evals.schema import Task, RunRecord, read_jsonl
from evals.build_gold import build_gold, query
from evals.graders import grade
from evals.constraints import check_constraints
from evals.failure import classify
from evals.judge import agreement
from evals.run import parser, run_batch, retry_network
from evals.report import summarize, generate_report, costs
from evals.gate import main as gate_main

ROOT = Path(__file__).resolve().parents[1]


def task(id='t1', gold=None, **kwargs):
    data = dict(task_id=id, category='L1', question='问题' + id, group_id=None, expect_clarify=False,
                gold=gold or dict(type='value', value=100), constraints=[], tags=[], source='manual', verified=True, notes='')
    data.update(kwargs)
    return Task.model_validate(data)


def result(numbers=(100,), unit='USD', status='answered', conclusion='答案', **state):
    answer = dict(conclusion=conclusion, key_numbers=[dict(name=f'n{i}', value=v, unit=unit, sample_size=50,
                  result_ref='r_12345678') for i, v in enumerate(numbers)], caveats=[], confidence='high', evidence=[])
    return AgentResult(status=status, state=dict(answer=answer, steps=[], budget=dict(input_tokens=100, output_tokens=20,
                       cache_hit_tokens=50), **state), latency_s=2, tokens=120)


def write_tasks(path, tasks):
    path.write_text(''.join(t.model_dump_json() + '\n' for t in tasks))


@pytest.mark.parametrize('gold,pred,abs_,unit,ok', [
    (100, 100.5, False, 'USD', True), (100, 102, False, 'USD', False),
    (-1361, 1361, True, 'USD', True), (-1361, 1361, False, 'USD', False),
    (.01, .0104, False, 'ratio', True), (.01, .0106, False, 'ratio', False),
    (.4674, 46.74, False, 'ratio', True), (0, .0004, False, 'ratio', True)])
def test_value(gold, pred, abs_, unit, ok):
    t = task(gold=dict(type='value', value=gold, compare_abs=abs_))
    r = result([pred], unit)
    assert grade(t, r).correct is ok
    assert grade(t, r).rubric is None
    assert t.gold.value == gold and r.state['answer']['key_numbers'][0]['value'] == pred


def test_values_ranked_clarify():
    t = task(gold=dict(type='values', compare_abs=True, items=[dict(label=str(n), value=n) for n in [-100, 200, 300]]))
    s = grade(t, result([100, 200]))
    assert not s.correct and s.match_ratio == pytest.approx(2/3)
    t = task(gold=dict(type='ranked_list', ordered=True, items=[dict(label='Toyota', aliases=['丰田']), dict(label='Ford')]))
    assert grade(t, result(conclusion='丰田 ford')).correct
    assert not grade(t, result(conclusion='ford 丰田')).correct
    t.gold.ordered = False
    assert grade(t, result(conclusion='ford 丰田')).correct
    t = task(category='AMB', expect_clarify=True, gold=dict(type='clarify', acceptable_types=['time_range']))
    r = result(status='clarification_needed', clarification={'ambiguity_type': 'time_range'})
    assert grade(t, r).correct
    r.state['clarification']['ambiguity_type'] = 'other'
    assert not grade(t, r).correct
    t = task()
    s = grade(t, r)
    assert not s.correct and classify(t, r, s) == ('误澄清', 'heuristic')


def test_build_gold(tmp_path):
    db = tmp_path / 'small.db'
    with duckdb.connect(str(db)) as c:
        c.execute('CREATE TABLE sales_enriched AS SELECT * FROM (VALUES (10), (20)) t(price)')
    tasks = [task('ok', gold=dict(type='value', reference_sql='SELECT AVG(price) FROM sales_enriched')),
             task('bad', gold=dict(type='value', reference_sql='SELECT missing FROM sales_enriched')),
             task('multi', gold=dict(type='value', reference_sql='SELECT price FROM sales_enriched'))]
    tasks.append(task('dup', question=tasks[0].question + '！？', gold=tasks[0].gold.model_dump()))
    source, out = tmp_path / 'in.jsonl', tmp_path / 'out.jsonl'
    write_tasks(source, tasks)
    stats = build_gold(source, out, db, tmp_path)
    assert stats['success'] == 1 and stats['failed'] == 2 and stats['duplicates'] == 1
    assert read_jsonl(out)[0]['gold']['value'] == 15
    text = (tmp_path / 'out_errors.md').read_text()
    assert all(word in text for word in ['bad', 'multi', 'dup', '形状', '重复', 'SELECT missing'])
    with pytest.raises(ValueError):
        query('DELETE FROM sales_enriched', db)
    with pytest.raises(Exception):
        query("SELECT * FROM read_csv('/etc/passwd')", db)


def test_constraints_all_phases():
    t = task(constraints=['must_call:metrics_lookup', 'must_not_call:run_python',
                         'must_use_metric:avg_deal_price', 'max_execute_calls:1'])
    r = result()
    r.state['steps'] = [dict(tool='metrics_lookup', phase='prepare', ok=True, args={}),
                       dict(tool='run_sql', phase='execute', ok=True, args={'sql': 'select aVg ( selling_price ) from sales_enriched'}),
                       dict(tool='run_sql', phase='check', ok=True, args={'sql': 'select 1'})]
    assert all(check_constraints(t, r).values())
    r.state['steps'] = [dict(tool='run_python', phase='execute', ok=False, args={})] * 2
    assert not any(check_constraints(t, r).values())


def rubric_task(id='L3'):
    return task(id, category='L3', gold=dict(type='rubric', criteria=[
        dict(id='c1', description='证据', weight=3), dict(id='c2', description='局限', weight=1)],
        must_mention=['答案'], must_not=['保证获利']))


def judge_llm(missing=(), violations=()):
    return FakeLLM([('complete_json', dict(criteria=[dict(id='c1', score=2, reason='充分', quotes=['答案']),
        dict(id='c2', score=0, reason='不足', quotes=['答案'])], missing_mentions=list(missing), violations=list(violations),
        mention_evidence=[dict(item='答案', mentioned=not missing, quotes=[] if missing else ['答案'])], global_violations=[]), Usage(input_tokens=5, output_tokens=5))])


@pytest.mark.parametrize('missing,violations,passed', [([], [], True), (['答案'], [], False), ([], ['保证获利'], False)])
def test_judge_three_conditions_and_isolation(missing, violations, passed):
    llm = judge_llm(missing, violations)
    r = result(plan=['SECRET'], draft={'secret': 'hidden'})
    s = grade(rubric_task(), r, llm, 'qwen')
    assert s.rubric.score == .75 and s.correct == s.rubric.passed == passed
    assert s.rubric.judge_model == 'qwen' and s.rubric.score_ok
    assert s.rubric.must_mention_ok == (not missing) and s.rubric.must_not_ok == (not violations)
    assert len(s.rubric.model_dump()) == 14
    payload = json.loads(llm.calls[0]['user'])
    assert set(payload) == {'question', 'criteria', 'must_mention', 'must_not', 'conclusion', 'caveats', 'evidence', 'key_numbers'}
    assert 'SECRET' not in llm.calls[0]['user']


def test_judge_invalid_and_agreement():
    llm = FakeLLM([('complete_json', dict(criteria=[dict(id='unknown', score=2, reason='x')],
                                       missing_mentions=[], violations=[]), Usage(input_tokens=1, output_tokens=1))])
    # v1.18：非法输出不再抛错，重试 2 次后记为 Judge 失败（详见 test_judge_failure_*）。
    s = grade(rubric_task(), result(), llm, 'qwen')
    assert s.correct is None and 'judge_error' in s.rubric.model_dump()
    rows = [dict(task_id=str(i), run_id=str(i), scores={'rubric': {'passed': p}}) for i, p in enumerate([True, True, False, False])]
    labels = [dict(task_id=str(i), run_id=str(i), human_pass=p) for i, p in enumerate([True, False, False, False])]
    assert agreement(rows, labels) == {'count': 4, 'agreement': .75, 'kappa': .5}


class FakeClient:
    sessions = []
    def __init__(self, db, session, **kwargs):
        self.sessions.append(session)
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def call(self, *args): raise AssertionError('假 Agent 不应调用工具')
    def tool_schemas(self): return []


def arguments(tmp_path, tasks, *extra):
    path = tmp_path / 'tasks.jsonl'
    write_tasks(path, tasks)
    return parser().parse_args(['--tasks', str(path), '--models', 'deepseek', '--configs', 'full,all_off',
        '--name', 'test', '--repeats', '2', '--runs-dir', str(tmp_path / 'runs'), '--reports-dir', str(tmp_path / 'reports'), *extra])


def fake_runner(*args, **kwargs):
    return result()


def execute(args, runner=fake_runner):
    return run_batch(args, runner=runner, llm_factory=lambda model: judge_llm(), tool_factory=FakeClient)


def test_batch_resume_error_and_report(tmp_path):
    args = arguments(tmp_path, [task(), task('t2')])
    def runner(question, *args, **kwargs):
        if question == '问题t2': raise RuntimeError('模拟异常')
        return result()
    rows = execute(args, runner)
    assert len(rows) == 8 and sum(r['status'] == 'error' for r in rows) == 4
    assert len({r['run_id'] for r in rows}) == 8
    report = tmp_path / 'reports/test/report.md'
    assert report.exists()
    path = tmp_path / 'runs/test/results.jsonl'
    path.write_text('\n'.join(path.read_text().splitlines()[:3]) + '\n')
    rows = execute(args, runner)
    assert len(rows) == 8 and len({(r['task_id'], r['config_name'], r['repeat']) for r in rows}) == 8
    assert len(execute(args, runner)) == 8
    assert all(r['tokens']['cache_hit'] == 50 for r in rows if r['status'] == 'answered')


def test_run_judge_selection(tmp_path):
    args = arguments(tmp_path, [task(), rubric_task()], '--no-report')
    with pytest.raises(ValueError, match='--judge-model.*--skip-l3'):
        execute(args)
    assert not (tmp_path / 'runs/test').exists()
    args.skip_l3 = True
    rows = execute(args)
    assert len(rows) == 4 and {r['task_id'] for r in rows} == {'t1'}
    assert not (tmp_path / 'reports/test/report.md').exists()
    args.name = 'judge'
    args.skip_l3 = False
    args.judge_model = 'deepseek'
    with pytest.warns(UserWarning, match='自我偏好'):
        rows = execute(args)
    assert len(rows) == 8
    assert all(r['scores']['rubric']['judge_model'] == 'deepseek' for r in rows if r['task_id'] == 'L3')
    manifest = json.loads((tmp_path / 'runs/judge/manifest.json').read_text())
    assert manifest['judge_model'] == 'deepseek' and manifest['contract_version'] == 'v1.32'
    generate_report(tmp_path / 'runs/judge', tmp_path / 'reports')
    assert '自我偏好' in (tmp_path / 'reports/judge/report.md').read_text()


def test_retry_network_only():
    calls, sleeps = [], []
    def op():
        calls.append(1)
        if len(calls) < 4: raise ConnectionError('offline')
        return 3
    assert retry_network(op, sleeps.append) == 3 and sleeps == [1, 2, 4]
    with pytest.raises(ValueError):
        retry_network(lambda: (_ for _ in ()).throw(ValueError()), sleeps.append)


def test_report_majority_ablation_cost_gate(tmp_path):
    args = arguments(tmp_path, [task(), task('t2')])
    rows = execute(args)
    for r in rows:
        if r['task_id'] == 't2' and r['repeat'] == 1:
            r['scores']['correct'] = False
            r['confidence'] = 'low'
    tasks = {t.task_id: t.model_dump() for t in [task(), task('t2')]}
    registry = {'deepseek': dict(price_per_1m_input_tokens=1, price_per_1m_output_tokens=2,
        price_per_1m_cache_hit_input_tokens=.2, price_currency='USD')}
    summary = summarize(rows, tasks, registry)
    g = next(g for g in summary['groups'] if g['config'] == 'full')
    assert g['accuracy']['L1'] == dict(majority=.5, per_run=.75)
    assert g['stability'] == .5 and g['unstable_tasks'] == ['t2']
    assert g['per_run']['error_interception'] == 1
    assert summary['ablations'][0]['delta_pp']['L1'] == 0
    assert g['cost']['ordinary_total'] == pytest.approx(.00056)
    assert g['cost']['cached_total'] == pytest.approx(.0004)
    assert costs(rows, {'price_per_1m_input_tokens': 1, 'price_per_1m_output_tokens': 2})['cache_fallback']
    base = tmp_path / 'base.json'
    candidate = tmp_path / 'candidate.json'
    base.write_text(json.dumps(summary))
    for drop, code in [(.05, 1), (.01, 0)]:
        copy = deepcopy(summary)
        copy['groups'][0]['accuracy']['L1']['majority'] -= drop
        candidate.write_text(json.dumps(copy))
        assert gate_main(['--baseline', str(base), '--candidate', str(candidate)]) == code


def test_syn_uses_numbers_not_correctness(tmp_path):
    tasks = [task('s1', category='SYN', group_id='g'), task('s2', category='SYN', group_id='g')]
    rows = execute(arguments(tmp_path, tasks))
    for r in rows:
        r['scores']['correct'] = False
    summary = summarize(rows, {t.task_id: t.model_dump() for t in tasks}, {})
    assert summary['groups'][0]['syn_consistency']['majority'] == 1
    for r in rows:
        if r['task_id'] == 's2': r['final']['key_numbers'][0]['value'] = 200
    summary = summarize(rows, {t.task_id: t.model_dump() for t in tasks}, {})
    assert summary['groups'][0]['syn_consistency']['majority'] == 0


def test_report_rubric_passed_authoritative(tmp_path):
    args = arguments(tmp_path, [rubric_task()], '--judge-model', 'qwen')
    rows = execute(args)
    for r in rows:
        r['scores']['correct'] = True
        r['scores']['rubric']['passed'] = False
    summary = summarize(rows, {'L3': rubric_task().model_dump()}, {})
    assert summary['groups'][0]['accuracy']['L3']['majority'] == 0


def test_answer_copy_and_cache_usage():
    from test_agent import run, normal_script
    r, _, _ = run(normal_script())
    assert r.state['answer']['key_numbers'] == r.state['draft']['key_numbers']
    json.loads(r.model_dump_json())
    r, _, _ = run([], max_llm_calls=0)
    assert r.state['answer']['key_numbers'] == []
    for metadata, raw, expected in [({}, {'prompt_cache_hit_tokens': 7}, 7),
            ({'input_token_details': {'cache_read': 8}}, {}, 8), ({}, {'prompt_tokens_details': None}, 0)]:
        usage = _usage(SimpleNamespace(usage_metadata=metadata, response_metadata={'token_usage': raw}))
        assert usage.cache_hit_tokens == expected


def test_fixture_end_to_end_build_run_report(tmp_path):
    db = tmp_path / 'fixture.db'
    with duckdb.connect(str(db)) as conn:
        conn.execute("CREATE TABLE sales AS SELECT * FROM (VALUES ('SUV','automatic', DATE '2015-04-20', 10000.0, 'fl', 50000.0), ('Sedan','automatic', DATE '2015-02-20', 20000.0, 'fl', 60000.0)) t(body_type, transmission, sale_date, selling_price, state, odometer)")
        conn.execute('CREATE VIEW sales_enriched AS SELECT * FROM sales')
    out = tmp_path / 'gold.jsonl'
    summary = build_gold(ROOT / 'tests/fixtures/t06_smoke.jsonl', out, db, tmp_path / 'gold_reports')
    assert summary['success'] == 3
    tasks = [Task.model_validate(r) for r in read_jsonl(out)]
    args = arguments(tmp_path, tasks, '--include-unverified', '--configs', 'full', '--repeats', '1')
    by_question = {t.question: t for t in tasks}
    def runner(question, *args, **kwargs):
        sql = by_question[question].gold.reference_sql
        value = query(sql, db)[0][0]
        r = result([value])
        r.state['steps'] = [dict(phase='execute', tool='run_sql', ok=True, args={'sql': sql})]
        return r
    rows = execute(args, runner)
    assert len(rows) == 3 and all(r['scores']['correct'] for r in rows)
    generated = generate_report(tmp_path / 'runs/test', tmp_path / 'reports')
    assert generated['overview']['runs'] == 3
    assert generated['groups'][0]['accuracy']['L1']['majority'] == 1
    assert (tmp_path / 'reports/test/summary.json').exists()


def test_cache_usage_accumulates_and_schema(tmp_path):
    from test_agent import normal_script, FakeTools, SCHEMAS
    from agent.run import run_agent
    from agent.models import AgentConfig
    script = [(method, reply, Usage(input_tokens=10, output_tokens=2, cache_hit_tokens=4))
              for method, reply, _ in normal_script()]
    r = run_agent('问题', AgentConfig(model='fake'), FakeTools(), FakeLLM(script), tool_schemas=SCHEMAS)
    assert r.state['budget']['cache_hit_tokens'] == 4 * len(script)
    assert r.tokens == 12 * len(script)
    with pytest.raises(ValueError):
        Task.model_validate({**task().model_dump(), 'gold': {'type': 'value', 'value': float('nan')}})


def test_failure_precedence():
    t = task(constraints=['must_use_metric:avg_deal_price'])
    r = result(status='error')
    s = grade(t, r)
    s.constraints = {'must_use_metric:avg_deal_price': False}
    assert classify(t, r, s) == ('未完成', 'heuristic')
    r.status = 'answered'
    assert classify(t, r, s) == ('口径错', 'heuristic')
    s.constraints = {}
    r.state['steps'] = [dict(phase='execute', ok=False)]
    assert classify(t, r, s) == ('工具调用错', 'heuristic')
    r.state['steps'][0]['phase'] = 'prepare'
    assert classify(t, r, s) == (None, None)


def test_concurrent_real_toolclient_with_tiny_database(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from tools.client import ToolClient
    from evals.run import EvaluationTools
    db = tmp_path / 'small.db'
    with duckdb.connect(str(db)) as conn:
        conn.execute('CREATE TABLE sales_enriched AS SELECT 100.0 AS selling_price')
    def call(index):
        with ToolClient(str(db), f's{index}', runs_dir=str(tmp_path / 'tool_runs')) as client:
            proxy = EvaluationTools(client)
            assert proxy.store is client.store
            return proxy.call('run_sql', {'sql': 'SELECT AVG(selling_price) AS price FROM sales_enriched'})
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(call, range(8)))
    assert all(r['ok'] and r['preview'][0]['price'] == 100 for r in rows)


def test_eval_trace_metadata(tmp_path, monkeypatch):
    from contextlib import contextmanager
    import sys
    from evals import run as module
    metadata = []
    @contextmanager
    def propagate_attributes(**kwargs):
        metadata.append(kwargs['metadata'])
        yield
    monkeypatch.setattr(module.tracing, 'enabled', lambda: True)
    monkeypatch.setitem(sys.modules, 'langfuse', SimpleNamespace(propagate_attributes=propagate_attributes))
    args = arguments(tmp_path, [task()], '--repeats', '1', '--configs', 'full')
    def runner(*args, **kwargs):
        r = result()
        r.trace_id = 'test_trace'
        return r
    rows = execute(args, runner)
    assert rows[0]['trace_id'] == 'test_trace'
    assert metadata == [dict(eval_run='test', task_id='t1', config_name='full', repeat='1')]


def test_build_gold_invalid_json_empty_and_python(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, 'fake_reference', SimpleNamespace(value=lambda db: 42))
    source, output = tmp_path / 'in.jsonl', tmp_path / 'out.jsonl'
    source.write_text('[]\n{bad\n' + task(gold=dict(type='value', reference_py='fake_reference:value')).model_dump_json() + '\n')
    stats = build_gold(source, output, 'unused.db', tmp_path)
    assert stats['success'] == 1 and stats['failed'] == 2
    assert read_jsonl(output)[0]['gold']['value'] == 42


# ---- 独立审查补充（每条都先确认在修复前失败）----

def test_build_gold_decimal_results_do_not_crash_batch(tmp_path):
    # DuckDB 对 `COUNT(*) * 1.0` 或小数常量返回 Decimal；修复前 json.dumps 在循环外抛错，整批输出和错误报告都没有写出。
    db = tmp_path / 'd.duckdb'
    with duckdb.connect(str(db)) as conn:
        conn.execute("CREATE TABLE sales_enriched AS SELECT * FROM (VALUES ('a', 1.5), ('b', 2.5)) t(label, price)")
    rows = [task('dec', gold=dict(type='value', reference_sql='SELECT COUNT(*) * 1.0 FROM sales_enriched')),
            task('dec_values', gold=dict(type='values', items=[dict(label='x')], reference_sql='SELECT label, price FROM sales_enriched ORDER BY label')),
            task('plain', gold=dict(type='value', reference_sql='SELECT COUNT(*) FROM sales_enriched'))]
    src = tmp_path / 'drafts.jsonl'
    src.write_text(''.join(json.dumps(t.model_dump(mode='json'), ensure_ascii=False) + '\n' for t in rows))
    summary = build_gold(src, tmp_path / 'out.jsonl', db, tmp_path / 'gold_reports')
    out = {r['task_id']: r for r in read_jsonl(tmp_path / 'out.jsonl')}
    assert summary['success'] == 3 and set(out) == {'dec', 'dec_values', 'plain'}
    assert out['dec']['gold']['value'] == 2.0 and isinstance(out['dec']['gold']['value'], float)
    assert [i['value'] for i in out['dec_values']['gold']['items']] == [1.5, 2.5]
    assert out['plain']['gold']['value'] == 2


def test_report_cost_shows_mean_amounts_and_labels_totals(tmp_path):
    # 契约 6.7：成本报告「平均金额」。构造 2 条运行，每条 100 输入、20 输出、50 缓存命中，deepseek 价格 0.3/1.2/0.006。
    # 手算：合计 普通 (200*0.3 + 40*1.2)/1e6 = 0.000108；缓存 ((200-100)*0.3 + 100*0.006 + 40*1.2)/1e6 = 0.0000786
    #       平均 普通 0.000054；缓存 0.0000393
    args = parser().parse_args(['--tasks', str(tmp_path / 'tasks.jsonl'), '--models', 'deepseek', '--name', 'cost', '--repeats', '2',
                                '--runs-dir', str(tmp_path / 'runs'), '--reports-dir', str(tmp_path / 'reports')])
    # Fixed historical USD fixture: this arithmetic test must not follow live registry price changes.
    registry = tmp_path / 'cost-models.yaml'
    registry.write_text(yaml.safe_dump({'models': {'deepseek': dict(price_currency='USD',
        price_per_1m_input_tokens=0.3, price_per_1m_output_tokens=1.2,
        price_per_1m_cache_hit_input_tokens=0.006)}}))
    args.registry = str(registry)
    write_tasks(tmp_path / 'tasks.jsonl', [task()])
    execute(args)
    summary = json.loads((tmp_path / 'reports/cost/summary.json').read_text())
    cost = summary['groups'][0]['cost']
    assert cost['ordinary_total'] == pytest.approx(0.000108) and cost['cached_total'] == pytest.approx(0.0000786)
    assert cost['ordinary_mean'] == pytest.approx(0.000054) and cost['cached_mean'] == pytest.approx(0.0000393)
    assert 'ordinary' not in cost and 'cached' not in cost   # 不再保留含义不明的键
    report = (tmp_path / 'reports/cost/report.md').read_text()
    assert '平均每次运行金额：普通 0.000054 USD；按缓存折算 0.0000393 USD' in report
    assert '合计（2 次运行）：普通 0.000108 USD；按缓存折算 0.0000786 USD' in report


def test_invalid_record_does_not_abort_batch(tmp_path):
    # 修复前：一条结果无法生成合法记录（如 key_numbers 单位非法）会让 future.result() 抛错，整批中断，其余已完成结果丢失。
    args = arguments(tmp_path, [task(), task('bad')], '--no-report', '--configs', 'full', '--repeats', '1', '--workers', '1')
    def runner(question, *a, **k):
        r = result()
        if question == '问题bad':
            r.state['answer']['key_numbers'][0]['unit'] = 'percent'
        return r
    rows = execute(args, runner)
    assert sorted((r['task_id'], r['status'], r['scores']['correct']) for r in rows) == [('bad', 'error', False), ('t1', 'answered', True)]
    bad = next(r for r in rows if r['task_id'] == 'bad')
    assert any('记录生成失败' in c for c in bad['final']['caveats']) and bad['final']['key_numbers'] == []
    assert len(read_jsonl(tmp_path / 'runs/test/results.jsonl')) == 2


# ---- 契约 v1.18 ----

def bad_judge():
    return ('complete_json', dict(criteria=[dict(id='unknown', score=2, reason='x')], missing_mentions=[], violations=[]),
            Usage(input_tokens=1, output_tokens=1))


def test_judge_retries_twice_then_succeeds():
    good = judge_llm().script[0]
    llm = FakeLLM([bad_judge(), bad_judge(), good])
    s = grade(rubric_task(), result(), llm, 'qwen')
    assert len(llm.calls) == 3 and s.correct is True and s.rubric.passed


def test_judge_failure_keeps_status_and_is_excluded_from_l3(tmp_path):
    args = arguments(tmp_path, [rubric_task(), rubric_task('L3b')], '--judge-model', 'qwen', '--configs', 'full', '--repeats', '1')
    llms = []
    def factory(model):
        if model != 'qwen':
            return judge_llm()   # 被评测模型（假 Agent 不调用）
        # 第一个 Judge（L3）：首次 + 重试 2 次都非法 → Judge 失败；第二个（L3b）正常
        llm = FakeLLM([bad_judge()] * 3) if not llms else judge_llm()
        llms.append(llm)
        return llm
    args.workers = 1   # 单线程：Judge 按题目顺序创建，第一个（L3）为失败的 Judge
    rows = run_batch(args, runner=lambda q, *a, **k: result(), llm_factory=factory, tool_factory=FakeClient)
    failed = next(r for r in rows if r['scores']['correct'] is None)
    assert len(llms[0].calls) == 3
    assert failed['status'] == 'answered' and failed['failure_type'] is None
    assert failed['scores']['rubric'] == {'judge_error': failed['scores']['rubric']['judge_error'], 'judge_model': 'qwen'}
    assert '重试 2 次后仍失败' in failed['scores']['rubric']['judge_error']
    summary = json.loads((tmp_path / 'reports/test/summary.json').read_text())
    group = summary['groups'][0]
    assert group['accuracy']['L3'] == dict(majority=1.0, per_run=1.0)       # 分母只有 Judge 成功的 1 次
    assert group['judge_failure'] == dict(failed=1, l3_runs=2, rate=.5)
    assert group['per_run']['completion_rate'] == 1.0                        # Judge 失败不影响完成率
    assert [r['task_id'] for r in summary['judge_failures']] == [failed['task_id']]
    assert all(r['task_id'] != failed['task_id'] for r in summary['badcases'])
    report = (tmp_path / 'reports/test/report.md').read_text()
    assert 'Judge 失败率：50.00%（1/2 次 L3 运行' in report and '## Judge 失败' in report


def test_report_summarizes_l3_global_audit_across_new_and_old_records(tmp_path):
    tasks = [rubric_task(tid) for tid in ('flagged', 'clean', 'legacy', 'null', 'failed')] + [task('numeric')]
    args = arguments(tmp_path, tasks, '--judge-model', 'qwen', '--configs', 'full', '--repeats', '1', '--no-report')
    rows = execute(args)
    by_task = {row['task_id']: row['scores'] for row in rows}
    flagged = by_task['flagged']['rubric']
    flagged.update(global_ok=False, global_violations=[dict(check=check, reason='抽查', quotes=['答案'])
                   for check in ('numeric_consistency', 'numeric_consistency', 'unsupported_facts')])
    by_task['legacy']['rubric'].pop('global_violations')
    by_task['null']['rubric']['global_violations'] = None
    by_task['failed'].update(correct=None, rubric=dict(judge_model='qwen', judge_error='模拟失败'))
    run = tmp_path / 'runs/test'
    (run / 'results.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))

    summary = generate_report(run, tmp_path / 'reports')
    output = tmp_path / 'reports/test'
    audit = dict(audited_records=2, numeric_consistency=dict(flagged_records=1, total_flags=2),
                 unsupported_facts=dict(flagged_records=1, total_flags=1))
    assert summary['judge_global_audit'] == json.loads((output / 'summary.json').read_text())['judge_global_audit'] == audit
    assert summary['groups'][0]['accuracy']['L3'] == dict(majority=1.0, per_run=1.0)
    assert all(row['rubric']['passed'] for row in summary['rubric_results'])
    report = (output / 'report.md').read_text()
    assert '## L3 Judge 全局检查审计' in report and '仅供人工抽查，不参与 passed' in report
    assert '已审计记录数：2' in report
    assert '| numeric_consistency | 1 | 2 |' in report and '| unsupported_facts | 1 | 1 |' in report


def test_resume_rejects_any_identity_change(tmp_path, monkeypatch):
    from evals import run as module
    base = ['--configs', 'full', '--repeats', '1', '--no-report']
    args = arguments(tmp_path, [task()], *base)
    rows = execute(args)
    commit, dirty = module.git_state()
    assert rows[0]['git_commit'] == commit and len(commit) == 40
    manifest = json.loads((tmp_path / 'runs/test/manifest.json').read_text())
    assert manifest['git_commit'] == commit and manifest['dirty'] == dirty and manifest['contract_version'] == 'v1.32'
    assert manifest['models'] == ['deepseek'] and manifest['configs'] == ['full'] and manifest['repeats'] == 1
    assert len(execute(args)) == 1 and len(json.loads((tmp_path / 'runs/test/manifest.json').read_text())['resumes']) == 1
    changes = {'git_commit': lambda m: m.setattr(module, 'git_state', lambda: ('0' * 40, dirty)),
               'dirty': lambda m: m.setattr(module, 'git_state', lambda: (commit, not dirty)),
               'contract_version': lambda m: m.setattr(module, 'CONTRACT_VERSION', 'v9.99')}
    for key, change in changes.items():
        with monkeypatch.context() as m:
            change(m)
            with pytest.raises(ValueError, match=rf'（{key}）'):
                execute(args)
    for key, extra in [('models', ['--models', 'deepseek,qwen']), ('configs', ['--configs', 'full,all_off']),
                       ('repeats', ['--repeats', '2']), ('judge_model', ['--judge-model', 'qwen'])]:
        changed = arguments(tmp_path, [task()], *base, *extra)
        with pytest.raises(ValueError, match=rf'（{key}）'):
            execute(changed)
    changed = arguments(tmp_path, [task(question='改过的问题')], *base)
    with pytest.raises(ValueError, match='task_hashes'):   # 改题同时改变了题目哈希
        execute(changed)


def test_resume_drops_incomplete_last_line(tmp_path):
    args = arguments(tmp_path, [task(), task('t2')], '--configs', 'full', '--repeats', '1', '--no-report', '--workers', '1')
    execute(args)
    path = tmp_path / 'runs/test/results.jsonl'
    lines = path.read_text().splitlines()
    path.write_text(lines[0] + '\n' + lines[1][:40])            # 进程被强制终止：最后一行只写了一半
    with pytest.warns(UserWarning, match='最后一行不完整'):
        rows = execute(args)
    assert sorted(r['task_id'] for r in rows) == ['t1', 't2']
    assert [json.loads(line)['task_id'] for line in path.read_text().splitlines()] == [json.loads(lines[0])['task_id'], 't2' if json.loads(lines[0])['task_id'] == 't1' else 't1']
    path.write_text(path.read_text().rstrip('\n'))               # 完整记录只缺换行：保留并补换行
    assert len(execute(args)) == 2 and len(path.read_text().splitlines()) == 2
    path.write_text('{bad\n' + path.read_text())                  # 中间行损坏：拒绝续跑
    with pytest.raises(ValueError, match='第 1 行损坏'):
        execute(args)


def test_values_one_to_one_assignment():
    items = [dict(label='a', value=10000), dict(label='b', value=10050)]
    t = task(gold=dict(type='values', items=items))
    s = grade(t, result([10020]))                                     # 修复前：一个数同时匹配两个 item，判为全对
    assert not s.correct and s.match_ratio == .5
    assert grade(t, result([10020, 10050])).correct
    # 贪心会把 100.5 先分给 A，导致 B 没有数字可配；穷举取最优方案：99.5→A，100.5→B
    t = task(gold=dict(type='values', items=[dict(label='A', value=100), dict(label='B', value=101)]))
    assert grade(t, result([100.5, 99.5])).correct
    from evals.graders import assign
    numbers = [dict(value=v, unit='USD') for v in (100.4, 100.0)]
    assert assign(t.gold.items, numbers, .01, False) == [1, 0]        # 匹配数相同时取总误差最小


@pytest.mark.parametrize('label,aliases,text,ok', [
    ('Ram', [], 'the program is strong', False), ('Ram', [], '第一名是Ram，第二名', True),
    ('Ram', [], 'RAM 1500 sold most', True), ('Ford', [], '是Ford和Toyota', True),
    ('Ford', [], 'Fordham university', False), ('F-150', [], '最畅销的是F-150。', True),
    ('BMW', ['宝马'], '一汽宝马的销量', True), ('Kia', [], 'kiaora', False), ('GMC', [], 'GMC2', False)])
def test_ranked_list_whole_word_for_latin(label, aliases, text, ok):
    t = task(gold=dict(type='ranked_list', ordered=False, items=[dict(label=label, aliases=aliases)]))
    assert grade(t, result(conclusion=text)).correct is ok


def test_ranked_list_order_uses_whole_word_positions():
    t = task(gold=dict(type='ranked_list', ordered=True, items=[dict(label='Ford'), dict(label='Ram')]))
    assert grade(t, result(conclusion='program 之后：Ford 第一，Ram 第二')).correct
    assert not grade(t, result(conclusion='Ram 第一，Ford 第二')).correct


def test_syn_compares_main_answer(tmp_path):
    tasks = [task('s1', category='SYN', group_id='g'), task('s2', category='SYN', group_id='g')]
    meta = {t.task_id: t.model_dump() for t in tasks}
    rows = execute(arguments(tmp_path, tasks, '--configs', 'full', '--repeats', '1', '--no-report'))
    by = {r['task_id']: r for r in rows}
    def numbers(row, values, unit='USD'):
        row['final']['key_numbers'] = [dict(name=f'n{i}', value=v, unit=unit, sample_size=1, result_ref=None) for i, v in enumerate(values)]
    numbers(by['s1'], [100, 5000])                # 多放一个辅助数字：主答案仍是 100
    numbers(by['s2'], [100.5])
    assert summarize(rows, meta, {})['groups'][0]['syn_consistency']['per_run'] == 1   # 修复前：数量不同判不一致
    numbers(by['s2'], [103, 98])                  # 主答案 98（离 gold 100 最近）与 100 相差 2%
    assert summarize(rows, meta, {})['groups'][0]['syn_consistency']['per_run'] == 0
    numbers(by['s2'], [])
    assert summarize(rows, meta, {})['groups'][0]['syn_consistency']['per_run'] == 0
    ratio = [task(f'r{i}', category='SYN', group_id='r', gold=dict(type='value', value=.4674)) for i in (1, 2)]
    rmeta = {t.task_id: t.model_dump() for t in ratio}
    rrows = [deepcopy(by['s1']) for _ in ratio]
    for row, t, values in zip(rrows, ratio, ([46.74], [.4675])):
        row['task_id'] = t.task_id
        numbers(row, values, 'ratio')
    assert summarize(rrows, rmeta, {})['groups'][0]['syn_consistency']['per_run'] == 1   # 百分数写法按 ×100 归一


def test_failure_only_for_wrong_runs_and_constraint_rates(tmp_path):
    t = task(constraints=['must_use_metric:avg_deal_price', 'must_call:metrics_lookup'])
    r = result()
    s = grade(t, r)
    s.constraints = {'must_use_metric:avg_deal_price': False, 'must_call:metrics_lookup': True}
    assert s.correct and classify(t, r, s) == (None, None)        # 修复前：答对也预标「口径错」
    s.correct = False
    assert classify(t, r, s) == ('口径错', 'heuristic')
    s.correct = None
    assert classify(t, r, s) == (None, None)
    args = arguments(tmp_path, [t, task('t2', constraints=['must_call:metrics_lookup'])], '--configs', 'full', '--repeats', '2')
    def runner(question, *a, **k):
        r = result([100 if question == '问题t1' else 1])          # t1 答对、t2 答错
        r.state['steps'] = [dict(tool='run_sql', phase='execute', ok=True, args={'sql': 'SELECT 1'})]
        return r
    rows = execute(args, runner)
    assert all(r['failure_type'] is None for r in rows if r['task_id'] == 't1')
    summary = json.loads((tmp_path / 'reports/test/summary.json').read_text())
    rates = summary['groups'][0]['constraint_violations']
    assert rates['must_use_metric:avg_deal_price'] == dict(violated=2, runs=2, rate=1.0)
    assert rates['must_call:metrics_lookup'] == dict(violated=4, runs=4, rate=1.0)
    assert '约束违反率（不论答案对错）：must_call:metrics_lookup 4/4（100.00%）' in (tmp_path / 'reports/test/report.md').read_text()


# ---- 契约 v1.19 ----

@pytest.mark.parametrize('gold,pred,unit,extra,ok', [
    (-0.075, -0.00075, 'ratio', {}, True),            # L2-06：答案 −0.075 个百分点，回答写成小数 −0.00075
    (-0.075, -0.00075, 'other', {}, True),            # ×100 不再限于 ratio
    (-0.075, -0.00075, 'ratio', {'abs_tolerance': .01}, True),
    (46.74, .4674, 'ratio', {}, True), (.4674, 46.74, 'other', {}, True), (.4674, 46.74, 'ratio', {}, True),
    (100, 1.5, 'USD', {}, False), (100, 10000, 'USD', {}, True),
    (-0.075, -0.072, 'other', {'abs_tolerance': .005}, True), (-0.075, -0.081, 'other', {'abs_tolerance': .005}, False),
    (1000, 1004, 'USD', {'abs_tolerance': 5}, True), (1000, 1006, 'USD', {'abs_tolerance': 5}, False),   # 绝对误差替代相对 1%
    (.01, .0108, 'ratio', {'abs_tolerance': .001}, True), (.01, .0108, 'ratio', {}, False)])
def test_value_scaling_and_abs_tolerance(gold, pred, unit, extra, ok):
    t = task(gold=dict(type='value', value=gold, **extra))
    assert grade(t, result([pred], unit)).correct is ok


def test_values_abs_tolerance():
    t = task(gold=dict(type='values', abs_tolerance=.02, items=[dict(label='a', value=.1), dict(label='b', value=-.05)]))
    assert grade(t, result([.11, -.06], 'other')).correct
    s = grade(t, result([.11, -.08], 'other'))
    assert not s.correct and s.match_ratio == .5


def composite_task(value=17061.77, ordered=False):
    return task(gold=dict(type='composite', parts=[
        dict(type='ranked_list', ordered=ordered, items=[dict(label='Ford', aliases=['福特'])]),
        dict(type='value', value=value),
        dict(type='values', items=[dict(label='x', value=1), dict(label='y', value=2)])]))


def test_composite_all_parts_and_mean_ratio():
    t = composite_task()
    s = grade(t, result([17061.77, 1, 2], conclusion='最高的是福特'))
    assert s.correct and s.match_ratio == 1
    s = grade(t, result([17061.77, 1], conclusion='最高的是福特'))           # values 只对一半
    assert not s.correct and s.match_ratio == pytest.approx((1 + 1 + .5) / 3)
    s = grade(t, result([17061.77, 1, 2], conclusion='最高的是 Toyota'))      # 名称错（ranked_list 计 0）
    assert not s.correct and s.match_ratio == pytest.approx(2 / 3)
    assert grade(t, result(status='error')).correct is False
    with pytest.raises(ValueError):
        task(gold=dict(type='composite', parts=[dict(type='clarify', acceptable_types=['other'])]))
    with pytest.raises(ValueError, match='缺少 gold.value'):
        task(gold=dict(type='composite', parts=[dict(type='value')])).ready()


def test_build_gold_ranked_aliases_and_composite_parts(tmp_path):
    db = tmp_path / 'g.duckdb'
    with duckdb.connect(str(db)) as conn:
        conn.execute("CREATE TABLE sales_enriched AS SELECT * FROM (VALUES ('Ford', 30.0), ('Toyota', 20.0), ('Kia', 10.0)) t(make, price)")
    ranked = dict(type='ranked_list', ordered=True, items=[dict(label='Toyota', aliases=['丰田'])], reference_sql=
        "SELECT make AS label, CASE make WHEN 'Ford' THEN '福特| ford ' WHEN 'Toyota' THEN '丰田|トヨタ' END AS aliases "
        "FROM sales_enriched ORDER BY price DESC LIMIT 2")
    rows = [task('ranked', gold=ranked),
            task('combo', gold=dict(type='composite', parts=[
                dict(type='ranked_list', ordered=False, items=[], reference_sql="SELECT make, 'F' AS aliases FROM sales_enriched ORDER BY price DESC LIMIT 1"),
                dict(type='value', tolerance=.02, reference_sql='SELECT MAX(price) FROM sales_enriched')])),
            task('broken', gold=dict(type='composite', parts=[
                dict(type='value', reference_sql='SELECT MAX(price) FROM sales_enriched'),
                dict(type='value', reference_sql='SELECT missing FROM sales_enriched')]))]
    src = tmp_path / 'in.jsonl'
    src.write_text(''.join(json.dumps(t.model_dump(mode='json'), ensure_ascii=False) + '\n' for t in rows))
    summary = build_gold(src, tmp_path / 'out.jsonl', db, tmp_path / 'reports')
    out = {r['task_id']: r for r in read_jsonl(tmp_path / 'out.jsonl')}
    assert summary['success'] == 2 and summary['failed'] == 1 and set(out) == {'ranked', 'combo'}
    assert out['ranked']['gold']['items'] == [dict(label='Ford', aliases=['福特', 'ford']),
                                               dict(label='Toyota', aliases=['丰田', 'トヨタ'])]   # 手写别名在前，去重
    parts = out['combo']['gold']['parts']
    assert parts[0]['items'] == [dict(label='Ford', aliases=['F'])]       # 没有 label 列时取第一列
    assert parts[1]['value'] == 30 and parts[1]['tolerance'] == .02        # 原有字段保持不变
    combo = Task.model_validate(out['combo']).ready()
    assert grade(combo, result([30], conclusion='Ford 最高')).correct
    errors = (tmp_path / 'reports/out_errors.md').read_text()
    assert 'broken' in errors and 'part 2（value）' in errors and 'SELECT missing' in errors


def test_v119_semantic_note_and_m0_wording():
    metrics = yaml.safe_load((ROOT / 'semantic/metrics.yaml').read_text())['metrics']
    note = next(m for m in metrics if m['name'] == 'share_of_deals')['notes']
    assert '按某个维度分组计算占比时，先排除该维度为空的行' in note
    text = (ROOT / 'evals/m0_candidates.md').read_text()
    assert '7–10 年、11 年及以上四段' in text and '10 年以上' not in text
    assert '「溢价卖出的车占多大比例？」' in text and '多少车是溢价卖出的' not in text


# ---- 契约 v1.20：match_transform ----

@pytest.mark.parametrize('gold,pred,expected', [
    (100, 100.4, 'none'), (-0.075, -0.00075, 'x100'), (46.74, .4674, 'x100'), (.4674, 46.74, 'div100'),
    (100, 102, None), (0, 0, 'none')])                    # 0：三种取值误差都为 0，优先原值
def test_match_transform_value(gold, pred, expected):
    s = grade(task(gold=dict(type='value', value=gold)), result([pred], 'other'))
    assert s.match_transform == expected and s.correct is (expected is not None)


def test_match_transform_value_prefers_closest_number():
    s = grade(task(gold=dict(type='value', value=.25)), result([25.1, .25], 'ratio'))
    assert s.match_transform == 'none'                     # .25 原值误差 0，小于 25.1 ÷100 的误差
    s = grade(task(gold=dict(type='value', value=.25)), result([25.0, .2505], 'ratio'))
    assert s.match_transform == 'div100'                   # 25 ÷100 恰好相等，误差更小


def test_match_transform_values_composite_and_non_numeric():
    t = task(gold=dict(type='values', items=[dict(label='a', value=10), dict(label='b', value=.3)]))
    assert grade(t, result([10, .3])).match_transform == 'none'
    assert grade(t, result([10, 30])).match_transform == 'div100'
    assert grade(t, result([10])).match_transform is None  # 判错为 null
    t = composite_task()
    s = grade(t, result([17061.77, .01, .02], conclusion='最高的是福特'))
    assert s.correct and s.match_transform == [None, 'none', 'x100']
    assert grade(t, result([17061.77, 1], conclusion='最高的是福特')).match_transform is None
    ranked = task(gold=dict(type='ranked_list', ordered=False, items=[dict(label='Ford')]))
    assert grade(ranked, result(conclusion='Ford')).match_transform is None
    amb = task(category='AMB', expect_clarify=True, gold=dict(type='clarify', acceptable_types=['time_range']))
    assert grade(amb, result(status='clarification_needed', clarification={'ambiguity_type': 'time_range'})).match_transform is None


def test_report_counts_correct_runs_relying_on_conversion(tmp_path):
    tasks = [task('pp', gold=dict(type='value', value=-0.075)), task('plain'), task('wrong'), composite_task()]
    tasks[3].task_id = 'combo'
    args = arguments(tmp_path, tasks, '--configs', 'full', '--repeats', '1')
    answers = {'问题pp': ([-0.00075], ''), '问题plain': ([100], ''), '问题wrong': ([3], ''),
               '问题t1': ([17061.77, .01, .02], '福特')}
    def runner(question, *a, **k):
        numbers, conclusion = answers[question]
        return result(numbers, 'other', conclusion=conclusion)
    rows = execute(args, runner)
    by = {r['task_id']: r for r in rows}
    assert by['pp']['scores']['match_transform'] == 'x100' and by['plain']['scores']['match_transform'] == 'none'
    assert by['wrong']['scores']['match_transform'] is None and by['combo']['scores']['match_transform'] == [None, 'none', 'x100']
    unit = json.loads((tmp_path / 'reports/test/summary.json').read_text())['groups'][0]['unit_conversions']
    assert unit['count'] == 2 and unit['correct_runs'] == 3 and unit['rate'] == pytest.approx(2 / 3)
    assert unit['by_transform'] == {'x100': 2, 'div100': 0} and unit['task_ids'] == ['combo', 'pp']
    report = (tmp_path / 'reports/test/report.md').read_text()
    assert '单位换算判对：2/3 次正确判定依赖换算（66.67%；x100 2 次、div100 0 次）；抽查 task_id：combo, pp。' in report


# ---- T07：mark_verified 与参考答案额外检查 ----

def unverified_file(tmp_path):
    rows = [task('a', verified=False), task('b', verified=False), task('c', verified=True),
            task('draft', verified=False, gold=dict(type='value', reference_sql='SELECT 1'))]
    path = tmp_path / 'tasks.jsonl'
    # 第一行用带空格的另一种 JSON 格式，验证未改动的行逐字保留。
    lines = [json.dumps(rows[0].model_dump(mode='json'), ensure_ascii=False, indent=None, separators=(', ', ': '))]
    lines += [json.dumps(r.model_dump(mode='json'), ensure_ascii=False) for r in rows[1:]]
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return path, lines


def test_mark_verified_ids_only_changes_verified(tmp_path):
    from evals.mark_verified import main as mark
    path, before = unverified_file(tmp_path)
    mark(['--tasks', str(path), '--ids', 'b,c'])
    after = path.read_text(encoding='utf-8').splitlines()
    assert after[0] == before[0] and after[2] == before[2] and after[3] == before[3]   # 未改动的行逐字不变
    old, new = json.loads(before[1]), json.loads(after[1])
    assert new.pop('verified') is True and old.pop('verified') is False and new == old
    assert list(json.loads(after[1])) == list(json.loads(before[1]))                   # 字段顺序不变


def test_mark_verified_all_exclude_and_errors(tmp_path, capsys):
    from evals.mark_verified import main as mark, mark_verified
    path, before = unverified_file(tmp_path)
    with pytest.raises(ValueError, match='缺少 gold.value'):                          # 未生成 gold 的题不能标记
        mark_verified(path, all_tasks=True)
    assert path.read_text(encoding='utf-8').splitlines() == before                     # 出错时整个文件不变
    result = mark_verified(path, all_tasks=True, exclude=['draft'])
    assert result == dict(changed=['a', 'b'], already_verified=['c'], excluded=['draft'])
    assert [json.loads(l)['verified'] for l in path.read_text(encoding='utf-8').splitlines()] == [True, True, True, False]
    for argv, message in [(['--ids', 'zzz'], '题号不存在'), (['--all', '--ids', 'a'], '只能指定一个'), ([], '只能指定一个'),
                          (['--all', '--exclude', 'nope'], '题号不存在')]:
        with pytest.raises(SystemExit):
            mark(['--tasks', str(path), *argv])
        assert message in capsys.readouterr().err


def test_gold_checks_rank_metric_ties_and_values(tmp_path):
    from evals.gold_checks import rank_query, check_ranked, check_value, sparse_overlaps
    db = tmp_path / 'r.duckdb'
    with duckdb.connect(str(db)) as conn:
        conn.execute("CREATE TABLE sales_enriched AS SELECT * FROM (VALUES ('A', DATE '2015-01-05'), ('A', DATE '2015-01-06'), "
                     "('B', DATE '2015-01-07'), ('B', DATE '2015-02-01'), ('C', DATE '2015-02-02'), ('D', DATE '2015-02-03')) t(make, sale_date)")
    sql = 'SELECT make AS label, make AS aliases FROM sales_enriched GROUP BY make ORDER BY COUNT(*) DESC, make ASC LIMIT 2'
    rewritten, limit, direction = rank_query(sql)
    assert limit == 2 and direction == 'DESC' and 'LIMIT 3' in rewritten and '__rank_metric' in rewritten
    notes = check_ranked(dict(reference_sql=sql, ordered=True), db)
    assert any(level == '警告' and 'ordered=true' in text and 'A' in text and 'B' in text for level, text in notes)   # A、B 都是 2 次
    notes = check_ranked(dict(reference_sql=sql.replace('LIMIT 2', 'LIMIT 3'), ordered=False), db)
    assert any(level == '警告' and '第 3 名 C 与第 4 名 D 并列' in text for level, text in notes)
    notes = check_ranked(dict(reference_sql=sql.replace('LIMIT 2', 'LIMIT 1'), ordered=False), db)
    assert any(level == '警告' and '第 1 名 A 与第 2 名 B 并列' in text for level, text in notes)
    notes = check_ranked(dict(reference_sql=sql.replace('LIMIT 2', 'LIMIT 4'), ordered=False), db)
    assert not any(level == '警告' for level, _ in notes)                     # 第 4 名 D 后面没有第 5 名，ordered=false
    assert check_ranked(dict(reference_sql='SELECT make AS label FROM sales_enriched', ordered=False), db)[0][0] == '提示'
    # CTE 内部也有 ORDER BY ... LIMIT 时，只改写最后一个顶层 ORDER BY（L2-05 的写法）
    cte = ('WITH top AS (SELECT make FROM sales_enriched GROUP BY make ORDER BY COUNT(*) DESC, make ASC LIMIT 3), '
           'c AS (SELECT s.make, COUNT(*) AS n FROM sales_enriched s JOIN top t ON s.make = t.make GROUP BY s.make) '
           'SELECT make AS label FROM c ORDER BY n ASC, make ASC LIMIT 1')
    rewritten, limit, direction = rank_query(cte)
    assert limit == 1 and direction == 'ASC' and 'LIMIT 3), ' in rewritten and rewritten.endswith('LIMIT 2')
    notes = check_ranked(dict(reference_sql=cte, ordered=True), db)      # 前 3 品牌 A2、B2、C1，按 n 升序取 1 名
    assert ('信息', '排序指标（ASC，取前 1 名并多查 1 名）：1. C = 1；2. A = 2') in notes
    assert ('提示', '最终查询不是分组聚合，未能自动取得每组样本量，请人工确认') in notes   # 从 CTE 选取，无法取 COUNT(*)
    assert not any(level == '警告' for level, _ in notes)
    assert check_value(0)[0][0] == '警告' and check_value(None)[0][0] == '警告' and check_value(-.0003)[0][0] == '警告'
    assert check_value(.002) == [] and check_value(-5) == []
    assert check_value(-.000345, .0001)[0][0] == '提示'                      # L1-143：已设 abs_tolerance 且小于 |gold|
    assert check_value(-.000345, .0005)[0][0] == '警告'                      # 容差不小于 |gold|，回答 0 也会判对
    assert 'abs_tolerance=0.01' in check_value(0, .01)[0][1]
    sparse = [dict(start='2015-01-06', end='2015-01-10')]
    found = sparse_overlaps("SELECT 1 FROM sales_enriched WHERE sale_date BETWEEN DATE '2015-01-01' AND DATE '2015-01-31'", sparse, db)
    assert found == ['2015-01-01～2015-01-31（3 行）与稀疏区间 2015-01-06～2015-01-10 重叠 5 天']
    assert sparse_overlaps("SELECT 1 FROM sales_enriched WHERE sale_date BETWEEN DATE '2015-02-01' AND DATE '2015-02-28'", sparse, db) == []



def test_gold_checks_sample_size(tmp_path, monkeypatch):
    from evals import gold_checks
    from evals.gold_checks import check_ranked
    db = tmp_path / 'n.duckdb'
    with duckdb.connect(str(db)) as conn:   # A 40 行、B 29 行、C 5 行
        conn.execute("CREATE TABLE sales_enriched AS SELECT CASE WHEN i < 40 THEN 'A' WHEN i < 69 THEN 'B' ELSE 'C' END AS make, "
                     "CASE WHEN i >= 69 THEN 100.0 ELSE 10.0 END AS price FROM range(74) t(i)")
    sql = 'SELECT make AS label FROM sales_enriched GROUP BY make ORDER BY AVG(price) DESC, make ASC LIMIT 2'
    notes = check_ranked(dict(reference_sql=sql, ordered=False), db)
    assert ('样本', '样本量 < 30：第 1 名 C（n=5）；第 2 名 A（n=40）') not in notes
    assert ('样本', '样本量 < 30：第 1 名 C（n=5）') in notes                    # 只标前 N 名里样本不足的
    assert any(level == '信息' and '1. C = 100（n=5）；2. A = 10（n=40）；3. B = 10（n=29）' in text for level, text in notes)
    notes = check_ranked(dict(reference_sql=sql.replace('DESC', 'ASC', 1).replace('LIMIT 2', 'LIMIT 2'), ordered=False), db)
    assert ('样本', '样本量 < 30：第 2 名 B（n=29）') in notes                   # 29 < 30，边界
    monkeypatch.setattr(gold_checks, 'MIN_SAMPLE', 29)
    assert not any(level == '样本' for level, _ in check_ranked(dict(reference_sql=sql.replace('DESC', 'ASC', 1), ordered=False), db))


# RETRY-01：真实 SDK 基类及任意命名子类，全部调用和退避均离线。
def network_error_cases():
    import httpx
    import openai

    class ProviderTransportFailure(openai.APIConnectionError):
        pass

    class ProviderDeadline(openai.APITimeoutError):
        pass

    class ChildConnectFailure(httpx.ConnectError):
        pass

    class ChildReadDeadline(httpx.ReadTimeout):
        pass

    request = httpx.Request('POST', 'https://offline.invalid')
    response = httpx.Response(429, request=request)
    return [openai.APIConnectionError(request=request), ProviderTransportFailure(request=request),
            openai.APITimeoutError(request=request), ProviderDeadline(request=request),
            ConnectionError('offline'), TimeoutError('offline'),
            openai.RateLimitError('limited', response=response, body=None)]


@pytest.mark.parametrize('error', network_error_cases(), ids=lambda e: type(e).__name__)
@pytest.mark.parametrize('succeed', [True, False], ids=['fourth_success', 'exhausted'])
def test_retry_network_inheritance_and_limit(error, succeed):
    calls, sleeps, failures = [], [], []
    sentinel = object()

    def operation():
        calls.append(1)
        if succeed and len(calls) == 4:
            return sentinel
        failures.append(error)
        raise error

    if succeed:
        assert retry_network(operation, sleeps.append) is sentinel
    else:
        with pytest.raises(type(error)) as caught:
            retry_network(operation, sleeps.append)
        assert caught.value is failures[-1]
    assert len(calls) == 4
    assert sleeps == [1, 2, 4]


def non_network_error_cases():
    import httpx
    import openai
    from pydantic import ValidationError
    from agent.llm import LLMOutputError
    validation = ValidationError.from_exception_data('Offline', [
        {'type': 'int_parsing', 'loc': ('value',), 'input': 'bad'}])
    response = httpx.Response(500, request=httpx.Request('POST', 'https://offline.invalid'))
    # 同名异常不能冒充 SDK 网络异常。
    impostor = type('APIConnectionError', (Exception,), {})('not SDK')
    return [httpx.ConnectError('offline'), httpx.ReadTimeout('offline'), ValueError('bad'), validation, LLMOutputError('bad output', Usage(input_tokens=1, output_tokens=1)),
            openai.InternalServerError('server', response=response, body=None), impostor]


@pytest.mark.parametrize('error', non_network_error_cases(), ids=lambda e: type(e).__name__)
def test_retry_network_non_network_immediate(error):
    calls, sleeps = [], []
    def operation():
        calls.append(1)
        raise error
    with pytest.raises(type(error)) as caught:
        retry_network(operation, sleeps.append)
    assert caught.value is error
    assert len(calls) == 1 and sleeps == []


@pytest.mark.parametrize('method', ['complete_json', 'chat_with_tools'])
def test_retrying_llm_uses_shared_retry_and_timeout(method, monkeypatch):
    from evals import run as module
    error = network_error_cases()[1]
    calls, sleeps, timeouts = [], [], []
    sentinel = object()
    def operation(*args):
        calls.append(args)
        if len(calls) < 4:
            raise error
        return sentinel
    inner = SimpleNamespace(complete_json=operation, chat_with_tools=operation, set_timeout=timeouts.append)
    original = module.retry_network
    monkeypatch.setattr(module, 'retry_network', lambda op: original(op, sleeps.append))
    client = module.RetryingLLM(inner)
    client.set_timeout(7)
    args = ('system', 'user', Task) if method == 'complete_json' else ([{'role': 'user', 'content': 'test'}], [])
    assert getattr(client, method)(*args) is sentinel
    assert calls == [args] * 4 and sleeps == [1, 2, 4] and timeouts == [7]


def test_retry_make_llm_disables_sdk_retries(monkeypatch):
    from evals import run as module
    captured = []
    def factory(model, **kwargs):
        captured.append((model, kwargs))
        return SimpleNamespace()
    monkeypatch.setattr(module, 'OpenAICompatLLM', factory)
    assert isinstance(module.make_llm(factory, 'offline'), module.RetryingLLM)
    assert captured == [('offline', {'max_retries': 0})]


def test_retry_network_raises_last_failure():
    failures = [ConnectionError(str(i)) for i in range(4)]
    calls, sleeps = [], []
    def operation():
        error = failures[len(calls)]
        calls.append(1)
        raise error
    with pytest.raises(ConnectionError) as caught:
        retry_network(operation, sleeps.append)
    assert caught.value is failures[-1]
    assert len(calls) == 4 and sleeps == [1, 2, 4]


# 独立审查补充：经真实 OpenAICompatLLM → ChatOpenAI → openai SDK 链路，传输层异常被包装成
# langchain_openai 的 APIConnectionError/APITimeoutError 子类后仍应重试；MockTransport 不联网。
@pytest.mark.parametrize('transport_error', ['ConnectError', 'ReadTimeout'])
@pytest.mark.parametrize('method', ['complete_json', 'chat_with_tools'])
def test_retry_real_adapter_wrapped_transport_error(transport_error, method, tmp_path, monkeypatch):
    import httpx
    import openai
    from agent.llm import OpenAICompatLLM
    from evals import run as module
    registry = tmp_path / 'models.yaml'
    registry.write_text('models:\n  mock:\n    base_url: http://mock.local/v1\n    model_id: mock-model\n'
                        '    api_key_env: MOCK_KEY\n', encoding='utf-8')
    monkeypatch.setenv('MOCK_KEY', 'sk-test')
    requests, sleeps = [], []
    def handler(request):
        requests.append(request)
        raise getattr(httpx, transport_error)('offline', request=request)
    inner = OpenAICompatLLM('mock', registry, max_retries=0)
    inner.client_kwargs['http_client'] = httpx.Client(transport=httpx.MockTransport(handler))
    original = module.retry_network
    monkeypatch.setattr(module, 'retry_network', lambda op: original(op, sleeps.append))
    client = module.RetryingLLM(inner)
    args = ('system', 'user', Task) if method == 'complete_json' else ([{'role': 'user', 'content': 'test'}], [])
    with pytest.raises(openai.APIConnectionError):
        getattr(client, method)(*args)
    assert len(requests) == 4 and sleeps == [1, 2, 4]


@pytest.mark.parametrize('raw_count', [None, 1, 4, 5, 10])
def test_lookup_raw_count_record_roundtrip_and_legacy_resume(tmp_path, raw_count):
    from evals.run import build_record, record_key, load_existing
    from evals.schema import Scores
    state = {} if raw_count is None else {'lookup_terms_raw_count': raw_count}
    r = build_record(task(), 'deepseek', 'full', 1, SimpleNamespace(name='test'),
                     {'full': {'semantic_layer': True, 'clarify': True, 'self_check': True}},
                     'run1', result(**state), Scores(correct=True), 'commit')
    row = json.loads(r.model_dump_json())
    assert row['lookup_terms_raw_count'] == raw_count
    assert list(row)[-5:] == ['git_commit', 'error_category', 'error_type', 'lookup_terms_raw_count', 'clarification']
    legacy = {k: v for k, v in row.items() if k not in ('lookup_terms_raw_count', 'clarification')}
    assert RunRecord.model_validate(legacy).lookup_terms_raw_count is None
    assert record_key(row) == record_key(legacy)
    path = tmp_path / 'results.jsonl'
    path.write_text(json.dumps(legacy) + '\n')
    loaded = load_existing(path)
    assert len(loaded) == 1 and record_key(loaded[0]) == record_key(legacy)
    assert loaded[0]['lookup_terms_raw_count'] is None


def test_tool_call_limit_record_roundtrip_and_legacy_resume(tmp_path):
    from evals.run import build_record, load_existing, record_key
    from evals.schema import Scores
    config = dict(semantic_layer=True, clarify=True, self_check=True, max_tool_calls=30)
    record = build_record(task(), 'deepseek', 'full_tools30', 1, SimpleNamespace(name='budget02'),
        {'full_tools30': config}, 'run1', result(), Scores(correct=True), 'commit')
    row = json.loads(record.model_dump_json())
    assert row['config']['max_tool_calls'] == 30
    assert list(row['config']) == ['model', 'semantic_layer', 'clarify', 'self_check', 'max_tool_calls']
    assert RunRecord.model_validate_json(record.model_dump_json()).config.max_tool_calls == 30
    legacy = deepcopy(row)
    del legacy['config']['max_tool_calls']
    assert RunRecord.model_validate(legacy).config.max_tool_calls is None
    assert record_key(row) == record_key(legacy)
    path = tmp_path / 'results.jsonl'
    path.write_text(json.dumps(legacy) + '\n')
    loaded, = load_existing(path)
    assert loaded['config']['max_tool_calls'] is None


def test_clarification_audit_from_graph_to_json_and_old_resume(tmp_path):
    from test_agent import complete, run
    from evals.run import build_record, load_existing, record_key
    from evals.schema import Scores
    request = dict(ambiguity_type='time_range', question='请确认所指时间范围？', options=['最近30天', '最近90天'])
    reply, llm, _ = run([complete(dict(needs_clarification=True, request=request))])
    assert reply.status == 'clarification_needed' and len(llm.calls) == 1
    record = build_record(task(category='AMB', expect_clarify=True, gold=dict(type='clarify', acceptable_types=['time_range'])),
        'deepseek', 'full', 1, SimpleNamespace(name='audit'),
        {'full': dict(semantic_layer=True, clarify=True, self_check=True)}, 'run', reply, Scores(correct=True))
    row = json.loads(record.model_dump_json())
    assert row['clarification'] == request
    assert list(row)[-2:] == ['lookup_terms_raw_count', 'clarification']
    legacy = {key: value for key, value in row.items() if key != 'clarification'}
    assert RunRecord.model_validate(legacy).clarification is None
    assert record_key(row) == record_key(legacy)
    path = tmp_path / 'legacy.jsonl'
    path.write_text(json.dumps(legacy) + '\n')
    loaded, = load_existing(path)
    assert loaded['clarification'] is None
    assert list(loaded) == [*legacy, 'clarification']


@pytest.mark.parametrize('status', ['answered', 'error', 'budget_exceeded'])
def test_non_clarifying_records_have_null_request(status):
    from evals.run import build_record
    from evals.schema import Scores
    request = dict(ambiguity_type='other', question='旧的追问', options=['甲', '乙'])
    record = build_record(task(), 'deepseek', 'full', 1, SimpleNamespace(name='audit'),
        {'full': dict(semantic_layer=True, clarify=True, self_check=True)}, 'run',
        result(status=status, clarification=request), Scores(correct=False))
    assert record.model_dump()['clarification'] is None
