"""范围收缩后只保留关闭推理请求兼容测试；不包含开推理实现。"""
import importlib.util
import json
from pathlib import Path
import subprocess
import httpx
import pytest
from agent.llm import OpenAICompatLLM
from agent.context import assistant_message
from agent.models import Plan
ROOT=Path(__file__).resolve().parents[1]


def response(message):
    return httpx.Response(200,json={'id':'x','object':'chat.completion','created':0,'model':'deepseek-flash',
        'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant',**message}}],
        'usage':{'prompt_tokens':11,'completion_tokens':17,'total_tokens':28,'prompt_cache_hit_tokens':4,
                 'completion_tokens_details':{'reasoning_tokens':10}}})


def call(name,args):
    return {'id':'c1','type':'function','function':{'name':name,'arguments':json.dumps(args)}}


@pytest.mark.parametrize('model',['deepseek','deepseek-v4-pro','qwen','qwen4'])
def test_non_thinking_request_bytes_match_frozen_base(model,tmp_path,monkeypatch):
    # Load original code from the actual approved commit; not a second copy of new logic.
    old=tmp_path/'base_llm.py';old.write_bytes(subprocess.check_output(['git','show','689b051:agent/llm.py'],cwd=ROOT))
    spec=importlib.util.spec_from_file_location('frozen_llm',old);base=importlib.util.module_from_spec(spec);spec.loader.exec_module(base)
    monkeypatch.setenv('DEEPSEEK_API_KEY','test');monkeypatch.setenv('DASHSCOPE_API_KEY','test')
    oldctx=tmp_path/'base_context.py';oldctx.write_bytes(subprocess.check_output(['git','show','689b051:agent/context.py'],cwd=ROOT))
    cspec=importlib.util.spec_from_file_location('frozen_context',oldctx);ctx=importlib.util.module_from_spec(cspec);cspec.loader.exec_module(ctx)
    captures=[]
    for cls in [base.OpenAICompatLLM,OpenAICompatLLM]:
        captured=[]
        replies=[{'content':None,'tool_calls':[call('Plan',{'tasks':['查询'],'lookup_terms':['销量']})]},
                 {'content':'ok','tool_calls':[call('run_sql',{'sql':'SELECT 1'})]}, {'content':'done'}]
        def handler(req):
            captured.append(req.content);return response(replies.pop(0))
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            llm=cls(model,ROOT/'config/models.yaml',max_retries=0);llm.client_kwargs['http_client']=client
            llm.complete_json('原系统','原问题',Plan)
            messages=[{'role':'user','content':'原问题'}];tools=[{'type':'function','function':{'name':'run_sql','parameters':{'type':'object','properties':{'sql':{'type':'string'}}}}}]
            reply,_=llm.chat_with_tools(messages,tools)
            msg=ctx.assistant_message(reply) if cls is base.OpenAICompatLLM else assistant_message(reply)
            llm.chat_with_tools([*messages,msg,{'role':'tool','tool_call_id':'c1','content':'1'}],tools)
        captures.append(captured)
    assert captures[0]==captures[1]
