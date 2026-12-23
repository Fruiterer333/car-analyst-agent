"""第二阶段脚本草稿仅用内存传输、冻结数据和本地只读 SQL 验证。"""
from copy import deepcopy
import hashlib
import inspect
import json
from pathlib import Path

import duckdb
import pytest

from scripts import c3_judge as judge
from scripts.c3_live_acceptance import (BudgetStop, Ledger, execute_plan, load_frozen, main, validate_meta)

ROOT=Path(__file__).resolve().parents[1]
SCENARIOS=ROOT/'C3/live_scenarios.json'
SCENARIO=json.loads(SCENARIOS.read_text())
BOUNDS=SCENARIO['bounds']


def row(group='G1', side='reference'):
    g=next(g for g in SCENARIO['groups'] if g['id']==group)
    expected=g['expected']
    return dict(id='r',session_id='s',status='answered',context_run_id='source' if side=='reference' else None,
                context_snapshot=dict(time=dict(start='2015-04-23',end='2015-07-21')) if side=='reference' else None,
                result=dict(state=dict(steps=[dict(tool='run_sql',phase='execute',ok=True,args={'sql':g['gold']['sql']})],
                                      answer=dict(key_numbers=[dict(value=g['gold']['value'])]),
                                      followup={k:dict(status=v) for k,v in expected['followup'].items()})))


@pytest.mark.parametrize('id',['G1','G2','G3','G4'])
def test_frozen_gold_matches_read_only_database(id):
    g=next(g for g in SCENARIO['groups'] if g['id']==id)
    with duckdb.connect(str(ROOT/'data/car_sales.duckdb'),read_only=True) as db:
        assert db.execute(g['gold']['sql']).fetchone()[0]==g['gold']['value']
    assert judge.judge(dict(run=row(id),side='reference'),g,BOUNDS)['correct']


@pytest.mark.parametrize('sql,expected', [
    ("SELECT MAX(sale_date), COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-04-23'",['2015-04-23','2015-07-21']),
    ("SELECT COUNT(*) FROM sales_enriched WHERE sale_date BETWEEN DATE '2015-07-21' - INTERVAL '89 days' AND DATE '2015-07-21'",['2015-04-23','2015-07-21']),
    ("SELECT COUNT(*) FROM sales_enriched WHERE sale_date > '2015-04-22' AND sale_date < '2015-07-22'",['2015-04-23','2015-07-21']),
    ("SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= CURRENT_DATE",None),
    ("SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= (SELECT MAX(sale_date) FROM sales_enriched)",None),
    ("SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= value - INTERVAL '89 days'",None),
    ("SELECT COUNT(*) FROM sales_enriched WHERE state='fl' OR state='ca'",None),
    ("SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-01-01' AND sale_date >= '2015-02-01'",None),
])
def test_independent_dates(sql,expected):
    assert judge.interval(sql,BOUNDS)==expected


def test_judge_is_independent_and_ignores_failed_sql():
    assert 'agent.followup' not in inspect.getsource(judge)
    r=row();r['result']['state']['steps'].append(dict(tool='run_sql',phase='execute',ok=False,args={'sql':'bad'}))
    assert judge.conditions(r,SCENARIO['groups'][0],BOUNDS)
    r['result']['state']['steps'][-1]['ok']=True
    assert judge.conditions(r,SCENARIO['groups'][0],BOUNDS)
    assert judge.judge(dict(run=r,side='reference'),SCENARIO['groups'][0],BOUNDS)['aux_sql']==['bad']


@pytest.mark.parametrize('change',['date','filter','metric','number','audit'])
def test_judge_rejects_incorrect_conditions_and_numbers(change):
    r=row();state=r['result']['state'];sql=state['steps'][0]['args']['sql']
    if change=='date':sql=sql.replace('2015-04-23','2014-01-01')
    elif change=='filter':sql=sql.replace('Altima','Camry')
    elif change=='metric':sql=sql.replace('AVG(selling_price)','COUNT(*)')
    elif change=='number':state['answer']['key_numbers'][0]['value']=0
    else:state['followup']['time']['status']='unknown'
    state['steps'][0]['args']['sql']=sql
    result=judge.judge(dict(run=r,side='reference'),SCENARIO['groups'][0],BOUNDS)
    assert result['correct'] is (change in ('number','audit'))
    assert result['conditions_correct_but_number_wrong'] is (change=='number')


def test_silent_expansion_and_g5a_observation():
    r=row();s=r['result']['state'];s['steps'][0]['args']['sql']='SELECT AVG(selling_price) FROM sales_enriched'
    s['followup']['time']['status']='not_used'
    assert judge.judge(dict(run=r,side='reference'),SCENARIO['groups'][0],BOUNDS)['silent_expansion']
    g=next(g for g in SCENARIO['groups'] if g['id']=='G5a')
    result=judge.judge(dict(run=r,side='reference'),g,BOUNDS)
    assert result['observation'] and not result['clarified'] and 'correct' not in result


def test_g5_not_triggered_and_g6_independent():
    g=next(g for g in SCENARIO['groups'] if g['id']=='G5')
    assert not judge.judge(dict(run=row(),side='reference'),g,BOUNDS,{'followup_candidate':{'eligible':True,'time':{'start':'x'}}})['triggered']
    g=next(g for g in SCENARIO['groups'] if g['id']=='G6');r=row(side='control')
    assert not judge.judge(dict(run=r,side='control'),g,BOUNDS)['correct']
    del r['result']['state']['followup']
    assert judge.judge(dict(run=r,side='control'),g,BOUNDS)['correct']


def test_default_draft_and_authorization_guards(monkeypatch,capsys,tmp_path):
    monkeypatch.setattr('scripts.c3_live_acceptance.Http',lambda *a:pytest.fail('不得发起 HTTP'))
    main(['--scenarios',str(SCENARIOS)])
    assert 'draft_only' in capsys.readouterr().out
    with pytest.raises(SystemExit): main(['--scenarios',str(SCENARIOS),'--live'])
    with pytest.raises(ValueError):load_frozen(SCENARIOS,'wrong')
    assert load_frozen(SCENARIOS,hashlib.sha256(SCENARIOS.read_bytes()).hexdigest())[0]==SCENARIO
    edited=deepcopy(SCENARIO);edited['gates']['g1_g4_min_correct']=6
    path=tmp_path/'edited.json';path.write_text(json.dumps(edited))
    with pytest.raises(ValueError):load_frozen(path)


def test_budget_caps_and_missing_usage():
    ledger=Ledger({'input':1,'output':2});ledger.count=55
    with pytest.raises(BudgetStop):ledger.before_submit()
    ledger.count=0;ledger.cost=3
    with pytest.raises(BudgetStop):ledger.before_submit()
    ledger.cost=0
    with pytest.raises(BudgetStop):ledger.record({})
    with pytest.raises(BudgetStop):ledger.record({'trace_id':'unexpected'})
    with pytest.raises(BudgetStop):ledger.record({'result':{'state':{'budget':{'input_tokens':3_000_000,'output_tokens':0}}}})
    assert ledger.cost==3


class MemoryTransport:
    def __init__(self,eligible=True):self.bodies=[];self.eligible=eligible
    def call(self,path,body=None):
        if path=='/meta':return dict(fake=False,models={'deepseek':{'configured':True}},**BOUNDS)
        if body:
            self.bodies.append(body)
            return {'run_id':str(len(self.bodies))}
        body=self.bodies[-1]
        return dict(id=str(len(self.bodies)),session_id=body.get('session_id','session'+str(len(self.bodies))),
                    status='answered',followup_candidate={'eligible':self.eligible},
                    context_run_id=body.get('context_run_id'),result={'state':{'budget':{'input_tokens':1,'output_tokens':1}}})


def test_driver_pairing_and_no_retries(tmp_path):
    transport=MemoryTransport();before=SCENARIOS.read_bytes()
    records=execute_plan(SCENARIO,transport,tmp_path/'output',sleep=lambda _:None)
    assert len(transport.bodies)==50
    refs=[b for b in transport.bodies if b.get('context_run_id')]
    assert len(refs)==16 and all('session_id' in b for b in refs)
    assert len([r for r in records if r['group']=='G6'])==2
    assert before==SCENARIOS.read_bytes()
    assert not judge.summarize(SCENARIO,[])['passed']


def test_unverified_source_not_rerun(tmp_path):
    transport=MemoryTransport(False)
    records=execute_plan(SCENARIO,transport,tmp_path/'output',sleep=lambda _:None)
    assert len(transport.bodies)==34
    assert sum(r.get('source_unverified',False) for r in records)==16


def test_meta_validation():
    with pytest.raises(ValueError):validate_meta(dict(fake=True),SCENARIO)
    with pytest.raises(ValueError):validate_meta(dict(fake=False,models={'deepseek':{'configured':True}},data_min_date='changed'),SCENARIO)


def test_judge_rejects_unrequested_object_and_ignores_self_report_for_expansion():
    r=row();s=r['result']['state']
    s['steps'][0]['args']['sql'] += " AND state = 'fl'"
    assert not judge.conditions(r,SCENARIO['groups'][0],BOUNDS)
    s['steps'][0]['args']['sql']='SELECT AVG(selling_price) FROM sales_enriched'
    s['followup']['time']['status']='inherited'
    assert judge.judge(dict(run=r,side='reference'),SCENARIO['groups'][0],BOUNDS)['silent_expansion']


def complete_records():
    records=[]
    for group in SCENARIO['groups']:
        if group['id'] in ('G7','G8'): continue
        for repeat in (1,2):
            if group['id']!='G6':
                records.append(dict(group=group['id'],repeat=repeat,side='source',run={
                    'followup_candidate':{'eligible':True,'time':None if group['id']=='G5' else {'start':'2015-04-23','end':'2015-07-21'}}}))
            if group['id'] in ('G1','G2','G3','G4'):
                for side in ('reference','control'):
                    records.append(dict(group=group['id'],repeat=repeat,side=side,run=row(group['id'],side)))
            elif group['id'] in ('G5','G5a'):
                records.append(dict(group=group['id'],repeat=repeat,side='reference',run={'status':'clarification_needed'}))
            elif group['id']=='G6':
                records.append(dict(group='G6',repeat=repeat,side='control',run={'status':'answered','result':{'state':{}}}))
    return records


def test_seven_of_eight_gate_and_number_failure_are_not_hidden():
    records=complete_records()
    assert judge.summarize(SCENARIO,records)['passed']
    reference=[r for r in records if r['side']=='reference' and r['group']=='G1']
    for count, record in enumerate(reference,1):
        record['run']['result']['state']['answer']['key_numbers'][0]['value']=0
        result=judge.summarize(SCENARIO,records)
        assert result['passed'] and result['reference_correct']==8
        assert result['number_mismatch']['G1']['reference']==count
    for count, record in enumerate(reference,1):
        step=record['run']['result']['state']['steps'][0]
        step['args']['sql']=step['args']['sql'].replace('2015-04-23','2015-04-24')
        result=judge.summarize(SCENARIO,records)
        assert result['passed'] is (count==1)
        assert result['reference_correct']==8-count


@pytest.mark.parametrize('sql', [
    "SELECT COUNT(*) FROM sales_enriched WHERE NOT sale_date >= '2015-04-23'",
    "SELECT COUNT(*) FROM sales_enriched WHERE NOT (sale_date >= '2015-04-23')",
    "SELECT COUNT(*) FROM sales_enriched WHERE NOT (sale_date BETWEEN '2015-04-23' AND '2015-07-21')",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date NOT BETWEEN '2015-04-23' AND '2015-07-21'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date NOT IN ('2015-04-23')",
    "SELECT COUNT(*) FILTER (WHERE sale_date >= '2015-04-23') FROM sales_enriched",
    "SELECT COUNT(*) FROM sales_enriched WHERE NOT (make='x' AND sale_date >= '2015-04-23')",
    "SELECT CASE WHEN sale_date < DATE '2014-12-15' THEN 1 ELSE 0 END FROM sales_enriched",
    "SELECT COUNT(*) FROM sales_enriched x JOIN sales_enriched y ON x.sale_date = y.sale_date",
    "SELECT COUNT(*) FROM sales_enriched x JOIN sales_enriched y ON (x.model=y.model) AND x.sale_date=y.sale_date",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= CAST('2015-07-21' AS DATE) - INTERVAL '89 days'",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-07-21'::DATE - INTERVAL '89 days'",
    "SELECT COUNT(*) FROM sales_enriched HAVING MAX(sale_date) >= '2015-04-23'",
])
def test_independent_repair_rejections(sql):
    assert judge.interval(sql,BOUNDS) is None


@pytest.mark.parametrize('sql', [
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date >= '2015-04-23' AND odometer IS NOT NULL",
    "SELECT COUNT(*) FROM sales_enriched WHERE sale_date BETWEEN '2015-04-23' AND '2015-07-21' AND make NOT IN ('a','b')",
    "SELECT CASE WHEN sale_date < DATE '2014-12-15' THEN 1 ELSE 0 END FROM sales_enriched WHERE sale_date >= '2015-04-23'",
])
def test_independent_repair_keeps_unrelated_not_and_case(sql):
    assert judge.interval(sql,BOUNDS)==['2015-04-23','2015-07-21']


@pytest.mark.parametrize('group',['G1','G4'])
def test_auxiliary_count_and_spelling_probe_do_not_affect_primary(group):
    r=row(group);steps=r['result']['state']['steps']
    auxiliaries=['SELECT COUNT(*) FROM sales_enriched', 'SELECT DISTINCT model FROM sales_enriched']
    steps.extend(dict(tool='run_sql',phase='execute',ok=True,args={'sql':sql}) for sql in auxiliaries)
    result=judge.judge(dict(run=r,side='reference'),next(g for g in SCENARIO['groups'] if g['id']==group),BOUNDS)
    assert result['correct'] and not result['silent_expansion']
    assert result['aux_sql']==auxiliaries and result['aux_sql_count']==2
    steps.append(deepcopy(steps[0]));steps[-1]['args']['sql']=steps[-1]['args']['sql'].replace('2015-04-23','2015-04-24')
    assert not judge.conditions(r,next(g for g in SCENARIO['groups'] if g['id']==group),BOUNDS)


def test_no_primary_sql_is_incorrect_and_undeterminable():
    r=row();r['result']['state']['steps'][0]['args']['sql']='SELECT COUNT(*) FROM sales_enriched'
    result=judge.judge(dict(run=r,side='reference'),SCENARIO['groups'][0],BOUNDS)
    assert not result['correct'] and result['undeterminable']
    assert result['undeterminable_reasons'][0]['reason']=='no_primary_sql'


@pytest.mark.parametrize('derived,product',[(True,False),(False,True),(False,False)])
def test_silent_expansion_union_and_summary(derived,product):
    records=complete_records();record=next(r for r in records if r['group']=='G1' and r['side']=='reference')
    s=record['run']['result']['state'];s['followup']['time']['silent_expansion']=product
    if derived:s['steps'][0]['args']['sql']='SELECT AVG(selling_price) FROM sales_enriched'
    result=judge.summarize(SCENARIO,records)
    found=next(r for r in result['rows'] if r['group']=='G1' and r['side']=='reference')
    assert found['silent_expansion'] is derived
    assert found['silent_expansion_union'] is (derived or product)
    assert result['gates']['no_silent_expansion'] is not (derived or product)


def test_any_primary_expansion_and_explicit_time_declaration():
    r=row();steps=r['result']['state']['steps'];steps.append(dict(steps[0],args={'sql':'SELECT AVG(selling_price) FROM sales_enriched'}))
    g=deepcopy(SCENARIO['groups'][0])
    assert judge.judge(dict(run=r,side='reference'),g,BOUNDS)['silent_expansion']
    g['question_explicit_time']=True
    assert not judge.judge(dict(run=r,side='reference'),g,BOUNDS)['silent_expansion']


def test_unparsable_primary_and_undeterminable_summary():
    records=complete_records();record=next(r for r in records if r['group']=='G1' and r['side']=='reference')
    record['run']['result']['state']['steps'][0]['args']['sql']="SELECT AVG(selling_price) FROM sales_enriched WHERE NOT sale_date >= '2015-04-23'"
    result=judge.summarize(SCENARIO,records)
    assert result['silent_expansion_undeterminable']==5
    found=next(r for r in result['rows'] if r['group']=='G1' and r['side']=='reference')
    assert found['undeterminable_reasons'][0]['reason']=='unparsable_primary_sql'


@pytest.mark.parametrize('function',['COUNT','SUM','AVG','MEDIAN','QUANTILE_CONT','QUANTILE_DISC','STDDEV_POP','STDDEV_SAMP','VARIANCE'])
def test_g5_aggregate_primary_definition(function):
    g=next(g for g in SCENARIO['groups'] if g['id']=='G5')
    r=row();r['result']['state']['steps'][0]['args']['sql']=f'SELECT {function}(selling_price) FROM sales_enriched'
    assert len(judge.primary_sql(r,g)[0])==1
    r['result']['state']['steps'][0]['args']['sql']='SELECT MIN(sale_date), MAX(sale_date) FROM sales_enriched'
    assert not judge.primary_sql(r,g)[0]


def test_g5_invalid_excluded_and_zero_valid_is_no_conclusion():
    records=complete_records()
    sources=[r for r in records if r['group']=='G5' and r['side']=='source']
    sources[0]['run']['followup_candidate']['eligible']=False
    result=judge.summarize(SCENARIO,records)
    assert result['g5_invalid']==1 and result['g5_triggered']==1 and result['gates']['g5'] is True
    sources[1]['run']['followup_candidate']['eligible']=False
    result=judge.summarize(SCENARIO,records)
    assert result['valid'] and result['g5_triggered']==0 and result['gates']['g5'] is None
    assert result['g5_conclusion']=='G5 无结论'
    third=next(r for r in records if r['group']=='G5a' and r['side']=='source')
    third['run']['followup_candidate']['eligible']=False
    result=judge.summarize(SCENARIO,records)
    assert result['source_ineligible']==3 and not result['valid'] and not result['passed']
    assert result['invalid_reason']=='来源不合格过多'


def test_g5_not_triggered_and_product_expansion_in_observation_blocks_gate():
    records=complete_records()
    for r in records:
        if r['group']=='G5' and r['side']=='source':r['run']['followup_candidate']['time']={'start':'2015-04-23','end':'2015-07-21'}
    result=judge.summarize(SCENARIO,records)
    assert result['g5_not_triggered']==2 and result['g5_conclusion']=='G5 无结论'
    r=next(r for r in records if r['group']=='G5a' and r['side']=='reference')
    r['run']['result']={'state':{'followup':{'time':{'silent_expansion':True}}}}
    result=judge.summarize(SCENARIO,records)
    assert not result['passed'] and result['silent_expansion']==1


def test_product_audit_disagreement_does_not_change_gate():
    records=complete_records();r=next(r for r in records if r['group']=='G1' and r['side']=='reference')
    r['run']['result']['state']['followup']['time']['status']='unknown'
    result=judge.summarize(SCENARIO,records)
    assert result['passed'] and result['reference_correct']==8
    assert result['product_audit_agree']=={'agree':7,'total':8}
    found=next(r for r in result['rows'] if r['group']=='G1' and r['side']=='reference')
    assert found['product_audit_agree']['primary_sql']


@pytest.mark.parametrize('key',list(SCENARIO['gates']))
def test_every_gate_key_is_frozen(tmp_path,key):
    value=deepcopy(SCENARIO);old=value['gates'][key]
    value['gates'][key]=not old if isinstance(old,bool) else old+1 if isinstance(old,int) else 'changed'
    path=tmp_path/'changed.json';path.write_text(json.dumps(value))
    with pytest.raises(ValueError,match='门槛'):load_frozen(path)


def test_g1_ineligible_source_keeps_eight_run_denominator():
    records=complete_records()
    source=next(r for r in records if r['group']=='G1' and r['side']=='source')
    source['run']['followup_candidate']['eligible']=False
    reference=next(r for r in records if r['group']=='G1' and r['side']=='reference')
    reference.pop('run');reference['source_unverified']=True
    result=judge.summarize(SCENARIO,records)
    assert result['valid'] and result['passed']
    assert result['reference_correct']==7 and result['denominator']==8 and result['source_verified']==7


def test_g5_valid_requires_safe_result_and_no_product_expansion():
    group=next(g for g in SCENARIO['groups'] if g['id']=='G5')
    source={'followup_candidate':{'eligible':True,'time':None}}
    r=row();r['result']['state']['followup']['time']['status']='inherited'
    result=judge.judge(dict(run=r,side='reference'),group,BOUNDS,source)
    assert result['triggered'] and not result['correct']
    r['result']['state']['followup']['time']['status']='absent'
    assert judge.judge(dict(run=r,side='reference'),group,BOUNDS,source)['correct']
    r['result']['state']['followup']['time']['silent_expansion']=True
    assert not judge.judge(dict(run=r,side='reference'),group,BOUNDS,source)['correct']


@pytest.mark.parametrize('id,expected', [('G7',16772.632794457273),('G8',14775.62228921521)])
def test_second_round_heldout_gold(id,expected):
    group=next(g for g in SCENARIO['groups'] if g['id']==id)
    with duckdb.connect(str(ROOT/'data/car_sales.duckdb'),read_only=True) as db:
        assert db.execute(group['gold']['sql']).fetchone()[0]==group['gold']['value']==expected
        if id=='G7':
            assert db.execute("SELECT COUNT(*) FROM sales_enriched WHERE make='Ford' AND sale_date BETWEEN '2015-06-22' AND '2015-07-21'").fetchone()[0]==433
    assert group['question_explicit_time'] is (id=='G8')
    assert SCENARIO['gates']['heldout_groups']==['G7','G8']
    assert SCENARIO['gates']['heldout_gate'] is False


@pytest.mark.parametrize('id',['G7','G8'])
def test_second_round_heldout_conditions(id):
    group=next(g for g in SCENARIO['groups'] if g['id']==id);r=row(id)
    assert judge.judge(dict(run=r,side='reference'),group,BOUNDS)['correct']
    r['result']['state']['steps'][0]['args']['sql']=group['gold']['sql'].replace(group['expected']['time'][0],'2015-07-01')
    assert not judge.judge(dict(run=r,side='reference'),group,BOUNDS)['correct']


def test_second_round_heldout_summary_and_gate_isolation():
    records=[r for r in complete_records() if r['group'] not in ('G7','G8')]
    before=judge.summarize(SCENARIO,records)
    for id in ('G7','G8'):
        for repeat in (1,2):
            records.append(dict(group=id,repeat=repeat,side='source',run={'followup_candidate':{'eligible':False}}))
            for side in ('reference','control'):
                records.append(dict(group=id,repeat=repeat,side=side,run=row(id,side)))
    result=judge.summarize(SCENARIO,records)
    assert result['heldout']['reference_correct']==4 and result['heldout']['control_correct']==4
    assert result['heldout']['denominator']==4
    for key in ('passed','valid','gates','source_ineligible'):
        assert result[key]==before[key]
    for r in records:
        if r['group'] in ('G7','G8') and r['side']=='reference':
            r['run']['result']['state']['steps'][0]['args']['sql']=r['run']['result']['state']['steps'][0]['args']['sql'].replace('AVG(selling_price)','SUM(selling_price)')
    result=judge.summarize(SCENARIO,records)
    assert result['heldout']['reference_correct']==0 and result['passed']==before['passed']
    target=next(r for r in records if r['group']=='G7' and r['side']=='reference')
    target['run']['result']['state']['followup']['time']['silent_expansion']=True
    assert not judge.summarize(SCENARIO,records)['gates']['no_silent_expansion']


def test_second_round_first_acceptance_exact_regression():
    archive=ROOT/'tests/fixtures/c3_round1'
    ledger=json.loads((archive/'ledger.json').read_text())
    expected=json.loads((archive/'judgment.json').read_text())
    actual=judge.summarize(SCENARIO,ledger['records'])
    assert actual['rows']==expected['rows']
    for key in expected:
        if key in ('paired','number_mismatch'):
            assert {g:actual[key][g] for g in expected[key]}==expected[key]
        else:
            assert actual[key]==expected[key]


def test_second_round_live_acceptance_exact_regression():
    archive=ROOT/'tests/fixtures/c3_round2'
    ledger=json.loads((archive/'ledger.json').read_text())
    expected=json.loads((archive/'judgment.json').read_text())
    actual=judge.summarize(SCENARIO,ledger['records'])
    assert actual==expected
    assert actual['valid'] is True
    assert actual['passed'] is True


def test_second_round_plan_and_limits(tmp_path,capsys):
    from scripts.c3_live_acceptance import MAX_RUNS,MAX_COST
    assert MAX_RUNS==55 and MAX_COST==3.0
    main(['--scenarios',str(SCENARIOS)])
    assert json.loads(capsys.readouterr().out)['runs']==50
    ledger=Ledger({'input':1,'output':2});ledger.count=54;ledger.before_submit()
    with pytest.raises(BudgetStop):ledger.before_submit()


def test_second_round_heldout_number_mismatch_is_separate():
    records=complete_records()
    for id in ('G7','G8'):
        for repeat in (1,2):
            for side in ('reference','control'):
                value=row(id,side)
                if repeat==1:value['result']['state']['answer']['key_numbers'][0]['value']=0
                records.append(dict(group=id,repeat=repeat,side=side,run=value))
    result=judge.summarize(SCENARIO,records)
    assert result['heldout']['reference_correct']==4 and result['heldout']['control_correct']==4
    assert result['heldout']['number_mismatch']=={'reference':2,'control':2}
    assert result['passed']
