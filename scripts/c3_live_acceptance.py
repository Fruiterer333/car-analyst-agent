"""第二阶段驱动草稿：默认仅列计划，真实模式须另行授权与审定文件哈希。"""
import argparse
from datetime import date
import hashlib
import json
import math
from pathlib import Path
import sys
import time
from urllib.request import Request, urlopen
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from semantic.time_ranges import resolve_time_range

AUTHORIZATION = '授权第二阶段、上限3元'
MAX_RUNS = 55
MAX_COST = 3.0


class BudgetStop(RuntimeError):
    pass


class Ledger:
    def __init__(self, price, max_cost=MAX_COST, max_runs=MAX_RUNS):
        if not math.isfinite(max_cost) or max_cost < 0:
            raise ValueError('费用上限必须为有限非负数')
        self.price = price
        self.max_cost, self.max_runs = max_cost, max_runs
        self.count = 0
        self.cost = 0.0

    def before_submit(self):
        if self.count >= self.max_runs or self.cost >= self.max_cost:
            raise BudgetStop('达到运行数或费用上限')
        self.count += 1

    def record(self, row):
        if row.get('trace_id') or (row.get('result') or {}).get('trace_id'):
            raise BudgetStop('检测到追踪记录，停止验收')
        budget = (row.get('result') or {}).get('state', {}).get('budget', {})
        if 'input_tokens' not in budget or 'output_tokens' not in budget:
            raise BudgetStop('缺少用量，无法继续核算费用')
        cost = (budget['input_tokens'] * self.price['input'] + budget['output_tokens'] * self.price['output']) / 1_000_000
        self.cost += cost
        row['acceptance_uncached_cost_cny'] = cost
        if self.cost >= self.max_cost:
            raise BudgetStop(f'累计不计缓存估算达到{self.max_cost:g}元')


class Http:
    def __init__(self, base):
        parsed = urlparse(base)
        if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost'):
            raise ValueError('验收仅连接本机 HTTP 服务')
        self.base = base.rstrip('/')

    def call(self, path, body=None):
        request = Request(self.base+'/api'+path, data=None if body is None else json.dumps(body).encode(),
                          headers={'Content-Type':'application/json'})
        with urlopen(request, timeout=30) as response:
            return json.load(response)


def load_frozen(path, digest=None, *, dataset='v1'):
    raw = Path(path).read_bytes()
    actual = hashlib.sha256(raw).hexdigest()
    if digest is not None and digest != actual:
        raise ValueError('场景文件哈希与审定值不一致')
    value = json.loads(raw)
    if dataset == 'v2':
        expected = {'G1', 'G2', 'G3', 'G4', 'G5', 'G5a', 'G6', 'G7', 'G8', 'G9', 'G10', 'G11', 'G12'}
        if value.get('dataset') != dataset or len(value.get('groups', [])) != 13 or {g['id'] for g in value['groups']} != expected:
            raise ValueError('多表场景数据集或组清单不匹配')
        return value, actual
    if value['gates'] != {'g1_g4_min_correct':7, 'g1_g4_total':8, 'silent_expansion_max':0,
                          'g5_required':2, 'g6_required':2, 'g5a_hard_gate':False,
                          'source_ineligible_invalid_at':3, 'g5_invalid_excluded':True,
                          'silent_expansion_sources':'judge_or_product', 'g1_g4_gate':'primary_sql_conditions',
                          'heldout_groups':['G7','G8'], 'heldout_gate':False}:
        raise ValueError('验收门槛被修改')
    return value, actual


def validate_meta(meta, scenario, *, dataset='v1'):
    if meta.get('fake') is not False:
        raise ValueError('第二阶段只接收真实模式；本脚本不得用于伪造验收')
    if not meta.get('models', {}).get('deepseek', {}).get('configured'):
        raise ValueError('目标模型未配置')
    bounds = scenario['bounds']
    if dataset == 'v2':
        if meta.get('dataset') != 'v2':
            raise ValueError('服务端数据集不匹配')
        if any(meta.get(key) != bounds[key] for key in ('data_min_date', 'data_max_date')):
            raise ValueError('数据覆盖范围变化')
        return
    if any(meta.get(k) != value for k,value in bounds.items()):
        raise ValueError('数据覆盖范围变化，须重新审定黄金数值')
    for key, frozen in scenario['ranges'].items():
        start,end=resolve_time_range(key,meta)
        if [start.isoformat(),end.isoformat()] != frozen:
            raise ValueError('时间口径变化')


def execute_plan(scenario, transport, output, *, sleep=time.sleep, dataset='v1', max_cost_cny=MAX_COST):
    """注入传输与时钟供纯离线测试；真实入口在 main 中双重把关。"""
    output=Path(output)
    output.mkdir(parents=True, exist_ok=False)
    if dataset == 'v2':
        import yaml
        registry = yaml.safe_load((Path(__file__).resolve().parents[1] / 'config/models.yaml').read_text(encoding='utf-8'))['models']['deepseek']
        if registry.get('price_currency') != 'CNY':
            raise ValueError('费用上限需要人民币价格')
        price = {'input': registry['price_per_1m_input_tokens'], 'output': registry['price_per_1m_output_tokens']}
        planned_runs = sum(2 if g['mode'] == 'independent' else 6 for g in scenario['groups'])
    else:
        price, planned_runs = scenario['price_cny_per_million'], MAX_RUNS
    ledger=Ledger(price, max_cost_cny, planned_runs)
    records=[]
    def save():
        (output/'ledger.json').write_text(json.dumps(dict(runs=ledger.count,cost_cny=ledger.cost,records=records),ensure_ascii=False,indent=2)+'\n')
    def run(group, repeat, side, question, sid=None, source=None):
        ledger.before_submit()
        body=dict(question=question, model='deepseek',config=dict(semantic_layer=True,clarify=True,self_check=True,max_seconds=120))
        if dataset != 'v1':
            body['dataset'] = dataset
        if sid: body['session_id']=sid
        if source: body['context_run_id']=source
        # 不重试 POST：避免响应丢失时重复计费。
        job=transport.call('/runs',body)
        for _ in range(240):
            row=transport.call('/runs/'+job['run_id'])
            if row['status'] not in ('queued','running'): break
            sleep(1)
        else:
            raise BudgetStop('运行等待超时；不再发起新运行')
        record=dict(group=group,repeat=repeat,side=side,run=row)
        records.append(record)
        (output/f'{group}-{repeat}-{side}.json').write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
        try:
            ledger.record(row)
        finally:
            save()
        return row
    try:
        validate_meta(transport.call('/meta' if dataset == 'v1' else '/meta?dataset=v2'), scenario, dataset=dataset)
        for group in scenario['groups']:
            if dataset == 'v1' and group['id']=='G6': continue
            for repeat in (1,2):
                if dataset == 'v2' and group['mode'] == 'independent':
                    run(group['id'], repeat, 'control', group['second'])
                    continue
                first=run(group['id'],repeat,'source',group['first'])
                sid=first['session_id']
                if first.get('followup_candidate',{}).get('eligible'):
                    run(group['id'],repeat,'reference',group['second'],sid,first['id'])
                else:
                    records.append(dict(group=group['id'],repeat=repeat,side='reference',source_unverified=True))
                    save()
                run(group['id'],repeat,'control',group['second'],sid)
                if dataset == 'v1' and group['id']=='G3':
                    g6=next(g for g in scenario['groups'] if g['id']=='G6')
                    run('G6',repeat,'control',g6['second'],sid)
    except Exception as exc:
        save()
        (output/'stopped.json').write_text(json.dumps(dict(reason=type(exc).__name__,detail=str(exc)),ensure_ascii=False)+'\n')
        raise
    return records


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dataset', choices=['v1', 'v2'], default='v1')
    p.add_argument('--max-cost-cny', type=float, default=MAX_COST)
    p.add_argument('--scenarios',default='C3/live_scenarios.json')
    p.add_argument('--live',action='store_true')
    p.add_argument('--authorization')
    p.add_argument('--approved-sha256')
    p.add_argument('--langfuse-disabled-confirmed',action='store_true')
    p.add_argument('--base-url',default='http://127.0.0.1:8000')
    p.add_argument('--output',default='C3/live_acceptance')
    args=p.parse_args(argv)
    if not math.isfinite(args.max_cost_cny) or args.max_cost_cny < 0:
        p.error('费用上限必须为有限非负数')
    if args.dataset == 'v2' and args.scenarios == p.get_default('scenarios'):
        args.scenarios = 'C3/live_scenarios_v2.json'
    scenario,digest=load_frozen(args.scenarios,args.approved_sha256,dataset=args.dataset)
    if not args.live:
        plan = dict(mode='draft_only',sha256=digest,groups=[g['id'] for g in scenario['groups']],runs=50)
        if args.dataset == 'v2':
            plan.update(dataset='v2', max_cost_cny=args.max_cost_cny,
                        runs=sum(2 if g['mode'] == 'independent' else 6 for g in scenario['groups']))
        print(json.dumps(plan,ensure_ascii=False))
        return
    authorization = AUTHORIZATION if args.max_cost_cny == MAX_COST else f'授权第二阶段、上限{args.max_cost_cny:g}元'
    if args.authorization!=authorization or not args.approved_sha256 or not args.langfuse_disabled_confirmed:
        p.error('真实模式须另行授权、审定哈希，并确认服务端已关闭追踪')
    execute_plan(scenario,Http(args.base_url),args.output,dataset=args.dataset,max_cost_cny=args.max_cost_cny)


if __name__=='__main__':
    main()
