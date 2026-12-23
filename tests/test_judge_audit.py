"""车辆拍卖领域评分回复审计与确定性重试。"""
from copy import deepcopy
import json

import httpx
import pytest

from agent.llm import FakeLLM, OpenAICompatLLM, Usage
from evals.graders import grade
from evals.judge_audit import audit_scope, current_audit
from test_evals import rubric_task, result, judge_llm


def records(directory):
    return [json.loads(line) for line in (directory / 'judge_audit/run-test.jsonl').read_text(encoding='utf-8').splitlines()]


@pytest.mark.parametrize('kind', ['criterion', 'mention', 'schema'])
def test_failure_feedback_and_original_reply(tmp_path, kind):
    good = judge_llm().script[0][1]
    bad = deepcopy(good)
    if kind == 'criterion':
        bad['criteria'][0]['id'] = 'unknown-criterion'
    elif kind == 'mention':
        bad['missing_mentions'] = ['unknown-mention']
    else:
        bad['criteria'][0]['score'] = 99
    llm = FakeLLM([('complete_json', item, Usage(input_tokens=3, output_tokens=2)) for item in (bad, good)])
    with audit_scope(tmp_path, 'question-a', 3, 'run-test'):
        scored = grade(rubric_task(), result(), llm, 'test')
    assert scored.correct is True
    rows = records(tmp_path)
    assert [r['raw_reply'] for r in rows if r.get('event') == 'raw_reply'] == [bad, good]
    failure = next(r for r in rows if r.get('event') == 'validation_failed')
    assert failure['error']
    feedback = json.loads(llm.calls[1]['user'])['retry_feedback']
    assert feedback == dict(error=failure['error'], allowed_criterion_ids=['c1', 'c2'],
                            allowed_must_mention=['答案'], allowed_must_not=['保证获利'])
    assert 'retry_feedback' not in json.loads(llm.calls[0]['user'])
    assert all(r['task_id'] == 'question-a' and r['repeat'] == 3 for r in rows)
    assert [r['attempt'] for r in rows if r.get('event') == 'raw_reply'] == [1, 2]
    assert current_audit.get() is None


def test_default_retries_keep_identical_input_and_output(tmp_path):
    good = judge_llm().script[0][1]
    bad = deepcopy(good)
    bad['criteria'][0]['id'] = 'unknown'
    llm = FakeLLM([('complete_json', item, Usage(input_tokens=1, output_tokens=1)) for item in (bad, good)])
    scored = grade(rubric_task(), result(), llm, 'test')
    expected = grade(rubric_task(), result(), judge_llm(), 'test')
    assert scored.model_dump_json() == expected.model_dump_json()
    assert llm.calls[0]['user'] == llm.calls[1]['user']
    assert not (tmp_path / 'judge_audit').exists()


def test_exhaustion_keeps_full_error_and_all_replies(tmp_path):
    bad = judge_llm().script[0][1]
    bad['criteria'][0]['reason'] = {'invalid': 'z' * 900}
    llm = FakeLLM([('complete_json', bad, Usage(input_tokens=1, output_tokens=1)) for _ in range(3)])
    with audit_scope(tmp_path, 'question', 1, 'run-test'):
        scored = grade(rubric_task(), result(), llm, 'test')
    rows = records(tmp_path)
    assert scored.correct is None
    assert len([r for r in rows if r.get('event') == 'raw_reply']) == 3
    failures = [r for r in rows if r.get('event') == 'validation_failed']
    assert len(failures) == 3
    assert json.loads(llm.calls[2]['user'])['retry_feedback']['error'] == failures[1]['error']


@pytest.mark.parametrize('raw_arguments', [
    '{invalid JSON',
    ' { "criteria" : [], "missing_mentions": ["\\u7b54\\u6848"], "violations": [],\n'
    ' "mention_evidence": [], "global_violations": [] } ',
])
def test_real_adapter_records_unparseable_reply_without_network(tmp_path, monkeypatch, raw_arguments):
    monkeypatch.setenv('DASHSCOPE_API_KEY', 'offline-test-key')
    llm = OpenAICompatLLM('qwen4', max_retries=0)
    requests = []
    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            'id': 'offline', 'object': 'chat.completion', 'created': 0, 'model': 'offline',
            'choices': [{'index': 0, 'finish_reason': 'tool_calls', 'message': {
                'role': 'assistant', 'content': '原始回复', 'tool_calls': [{'id': 'call', 'type': 'function',
                    'function': {'name': 'JudgeReply', 'arguments': raw_arguments}}]}}],
            'usage': {'prompt_tokens': 5, 'completion_tokens': 5, 'total_tokens': 10}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        llm.client_kwargs['http_client'] = client
        with audit_scope(tmp_path, 'question', 2, 'run-test'):
            scored = grade(rubric_task(), result(), llm, 'qwen4')
    assert scored.correct is None and len(requests) == 3
    rows = records(tmp_path)
    replies = [r['raw_reply'] for r in rows if r.get('event') == 'raw_reply']
    assert len(replies) == 3
    assert all(r['content'] == '原始回复' for r in replies)
    messages = [r['raw_message'] for r in rows if r.get('event') == 'raw_response_message']
    assert len(messages) == 3
    assert all(r['tool_calls'][0]['function']['arguments'].encode('utf-8') == raw_arguments.encode('utf-8') for r in messages)
    if raw_arguments == '{invalid JSON':
        assert all(r['invalid_tool_calls'][0]['args'] == raw_arguments for r in replies)
    assert len([r for r in rows if r.get('event') == 'validation_failed']) == 3
    assert 'offline-test-key' not in (tmp_path / 'judge_audit/run-test.jsonl').read_text(encoding='utf-8')
