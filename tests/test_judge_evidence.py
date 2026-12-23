from types import SimpleNamespace
import pytest
from agent.llm import FakeLLM, Usage
from evals.judge import judge, quote_present
from evals.schema import Task, RubricScore


def fixture(quote='不能保证未来价格', mentioned=True, global_violations=None, criteria_quote='历史参考'):
    task=Task(task_id='L3-X',category='L3',question='如何使用参考值？',gold=dict(type='rubric',
        criteria=[dict(id='c1',description='有依据',weight=1)],must_mention=['不保证未来价格'],must_not=[]),verified=True,
        group_id=None,expect_clarify=False,constraints=[],tags=[],source='manual',notes='')
    result=SimpleNamespace(state={'answer':{'conclusion':'历史参考：不能保证未来价格。', 'caveats':[], 'evidence':[]}})
    reply=dict(criteria=[dict(id='c1',score=2,reason='有证据',quotes=[criteria_quote])],
        missing_mentions=[],violations=[],mention_evidence=[dict(item='不保证未来价格',mentioned=mentioned,quotes=[quote] if quote is not None else [])],
        global_violations=global_violations or [])
    llm=FakeLLM([('complete_json',reply,Usage(input_tokens=1,output_tokens=1))])
    return task,result,llm


@pytest.mark.parametrize('quote',['市场一定会涨',None,'。。。','不能保证……未来价格'])
def test_missing_or_invented_quote_fails_mention(quote):
    t,r,llm=fixture(quote)
    score=judge(t,r,llm,'test')
    assert not score.passed and score.missing_mentions==['不保证未来价格']
    assert score.citation_failures and score.score==1


def test_normalization_is_not_numeric_or_negation_rewriting():
    assert quote_present('历史 参考，不能保证未来价格',['历史参考：不能保证未来价格。'])
    assert not quote_present('价格上涨',['价格下跌'])
    assert not quote_present('1.5%',['15%'])
    assert not quote_present('收益-5',['收益5'])
    assert not quote_present('前后',['前','后'])
    assert not quote_present('   ',['hello'])


@pytest.mark.parametrize('joined,separated', [
    ('第12名', '第1、2名'),
    ('1020', '10:20'),
    ('第12名', '第1（ 、 ）2名'),
    ('1020', '10 \n 20'),
])
def test_removed_characters_do_not_join_numbers(joined, separated):
    assert not quote_present(joined, [separated])
    assert not quote_present(separated, [joined])
    assert quote_present(separated, [separated])


def test_numeric_boundaries_preserve_existing_layout_tolerance():
    assert quote_present('第 12 名', ['第12名'])
    assert quote_present('值为１２，２００。', ['值为12,200'])
    assert quote_present('值为0.98。', ['值为0.98'])


@pytest.mark.parametrize('check', ['numeric_consistency', 'unsupported_facts'])
def test_global_violation_is_audit_only_without_changing_score(check):
    t,r,llm=fixture(global_violations=[dict(check=check,reason='待人工核查',quotes=['历史参考'])])
    score=judge(t,r,llm,'test')
    assert score.score==1 and score.score_ok and score.passed and not score.global_ok
    assert score.global_violations[0].check == check


def test_criteria_quote_failures_are_audit_only():
    t,r,llm=fixture(criteria_quote='不存在的引文')
    score=judge(t,r,llm,'test')
    assert score.passed and score.score==1
    assert score.citation_failures[0].scope=='criteria'
    assert score.criterion_evidence[0].verified is False


def test_false_mention_does_not_pass_even_with_real_quote():
    t,r,llm=fixture(mentioned=False)
    assert not judge(t,r,llm,'test').passed


def test_old_rubric_record_reads_without_rewriting_historical_pass():
    data=dict(score=1,passed=True,judge_model='old',criteria=[dict(id='c1',score=2,reason='old')],
        score_ok=True,must_mention_ok=True,missing_mentions=[],must_not_ok=True,violations=[])
    loaded=RubricScore.model_validate(data)
    assert loaded.passed and loaded.global_ok is None and loaded.citation_failures is None
    assert list(loaded.model_dump())[:9]==list(data)


def test_missing_mention_item_fails_closed_and_question_is_not_quote_source():
    t,r,llm=fixture(quote='如何使用参考值？')
    score=judge(t,r,llm,'test')
    assert not score.passed
    t,r,llm=fixture();llm.script[0][1]['mention_evidence']=[]
    score=judge(t,r,llm,'test')
    assert not score.passed and score.citation_failures[0].reason=='missing_quote'


def test_public_key_number_name_is_valid_quote_source():
    t,r,llm=fixture(quote='不能保证未来价格')
    r.state['answer']['conclusion']='历史参考'
    r.state['answer']['key_numbers']=[dict(name='不能保证未来价格',value=1,unit='count')]
    assert judge(t,r,llm,'test').passed


def test_audit_flags_do_not_override_original_pass_gates():
    t,r,llm=fixture(quote='不存在', global_violations=[dict(check='unsupported_facts',reason='疑似',quotes=[])])
    score=judge(t,r,llm,'test')
    assert not score.passed and not score.must_mention_ok and not score.global_ok
    t,r,llm=fixture();llm.script[0][1]['criteria'][0]['score']=0
    assert not judge(t,r,llm,'test').passed
    t,r,llm=fixture();t.gold.must_not=['禁止断言'];llm.script[0][1]['violations']=['禁止断言']
    assert not judge(t,r,llm,'test').passed
