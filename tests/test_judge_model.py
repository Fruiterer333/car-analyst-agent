"""Verify the selected Judge registry through the real adapter, without network."""
import json
import httpx
from agent.llm import OpenAICompatLLM
from evals.judge import JudgeReply


def test_qwen4_registry_sends_non_thinking_structured_request(monkeypatch):
    monkeypatch.setenv('DASHSCOPE_API_KEY', 'offline-test-key')
    llm = OpenAICompatLLM('qwen4', max_retries=0)
    requests = []
    reply = dict(criteria=[], missing_mentions=[], violations=[], mention_evidence=[], global_violations=[])

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            'id': 'offline', 'object': 'chat.completion', 'created': 0, 'model': 'qwen4-max',
            'choices': [{'index': 0, 'finish_reason': 'tool_calls', 'message': {
                'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'c1', 'type': 'function',
                    'function': {'name': 'JudgeReply', 'arguments': json.dumps(reply)}}]}}],
            'usage': {'prompt_tokens': 5, 'completion_tokens': 5, 'total_tokens': 10}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        llm.client_kwargs['http_client'] = client
        parsed, usage = llm.complete_json('system', 'public answer', JudgeReply)
    assert parsed.model_dump() == reply and usage.output_tokens == 5
    assert requests[0]['model'] == 'qwen4-max'
    assert requests[0]['reasoning_effort'] == 'none'
    assert requests[0]['temperature'] == 0
    assert 'thinking_budget' not in requests[0] and 'enable_thinking' not in requests[0]
