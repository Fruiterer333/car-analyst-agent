"""固定无引用调用全文；golden 仅可在原始基线上录制。"""
import json
import os
from pathlib import Path
import subprocess

import pytest

from test_agent import FakeTools, chat, complete, normal_script, plan, run

GOLDEN = Path(__file__).parent / 'fixtures' / 'c3_no_reference.json'
CASES = ['normal', 'supplement', 'no_clarify', 'no_semantic', 'no_check',
         'clarification', 'budget', 'error']


def capture(case):
    options = {}
    tools = FakeTools()
    script = normal_script()
    if case == 'supplement':
        options['clarification_answer'] = '最近30天，仅SUV'
        script = normal_script(clarify=False)
    elif case == 'no_clarify':
        options['clarify'] = False
        script = normal_script(clarify=False)
    elif case == 'no_semantic':
        options['semantic_layer'] = False
    elif case == 'no_check':
        options['self_check'] = False
    elif case == 'clarification':
        script = [complete(dict(needs_clarification=True, request=dict(
            ambiguity_type='time_range', question='最近指多久？', options=['30天', '90天'])))]
    elif case == 'budget':
        options.update(clarify=False, max_llm_calls=1)
        script = [plan()]
    elif case == 'error':
        options['clarify'] = False
        tools = FakeTools(failures=3)
        script = [plan()] + [chat('run_sql')] * 3
    result, llm, tools = run(script, tools, **options)
    assert 'followup' not in result.state and 'followup_context' not in result.state
    calls = [{k: (v.__name__ if k == 'schema' else v) for k, v in call.items()}
             for call in llm.calls]
    # 保留所有请求字段与字符；只将 Python schema 类型名序列化。
    return json.dumps(dict(llm=calls, tools=tools.calls, state_keys=sorted(result.state)),
                      ensure_ascii=False, indent=2).encode('utf-8')


@pytest.mark.parametrize('case', CASES)
def test_no_reference_bytes(case):
    actual = capture(case)
    if os.environ.get('C3_RECORD_GOLDEN') == '1':
        assert subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip() == \
            'adbd888aefd01c63e0087cd4405b058cc95c2658'
        assert not subprocess.check_output(['git', 'diff', 'HEAD', '--', 'agent', 'server'])
        saved = json.loads(GOLDEN.read_text()) if GOLDEN.exists() else {}
        saved[case] = actual.decode('utf-8')
        GOLDEN.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + '\n')
    assert actual == json.loads(GOLDEN.read_text())[case].encode('utf-8')
