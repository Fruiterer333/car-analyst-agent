"""可替换的 LLM 接口；FakeLLM 不进行网络请求。"""
from copy import deepcopy
import json
import os
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field
import yaml


# 工具调用参数无法解析时，LLMReply 中用这个键保存模型给出的原始参数文本。
INVALID_ARGUMENTS = '__invalid_arguments__'


class Usage(BaseModel):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_hit_tokens: int = Field(default=0, ge=0)


class LLMReply(BaseModel):
    content: str
    tool_calls: list[dict]


class LLMClient(Protocol):
    def complete_json(self, system: str, user: str, schema: type[BaseModel]) -> tuple[BaseModel, Usage]: ...
    def chat_with_tools(self, messages: list[dict], tools: list[dict]) -> tuple[LLMReply, Usage]: ...


class LLMOutputError(ValueError):
    """模型回复无法使用；usage 是这次调用已经产生（已计费）的 token 用量，供预算记账。"""

    def __init__(self, message, usage):
        super().__init__(message)
        self.usage = usage


def _close_json(text):
    """补齐被截断的 JSON：关闭未结束的字符串和括号。只补结尾，不改动已有内容。"""
    stack, in_string, escaped = [], False, False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in '{[':
            stack.append('}' if char == '{' else ']')
        elif char in '}]' and stack:
            stack.pop()
    return text + ('"' if in_string else '') + ''.join(reversed(stack))


def _repair_structured(raw, schema):
    """联调发现 qwen-plus 偶尔漏掉参数 JSON 最外层的 }：补齐后仍须通过同一个 schema 的校验。"""
    for call in raw.invalid_tool_calls:
        if call.get('name') != schema.__name__ or not isinstance(call.get('args'), str):
            continue
        try:
            return schema.model_validate(json.loads(_close_json(call['args'])))
        except ValueError:
            continue
    return None


def _usage(message):
    metadata = message.usage_metadata or {}
    raw = (message.response_metadata or {}).get('token_usage', {})
    cached = metadata.get('input_token_details', {}).get('cache_read')
    if cached is None:
        cached = raw.get('prompt_cache_hit_tokens', (raw.get('prompt_tokens_details') or {}).get('cached_tokens', 0))
    return Usage(input_tokens=metadata.get('input_tokens', 0), output_tokens=metadata.get('output_tokens', 0),
                 cache_hit_tokens=cached or 0)


# 注册表路径相对仓库根目录解析，不依赖当前工作目录。
DEFAULT_REGISTRY = Path(__file__).resolve().parents[1] / 'config' / 'models.yaml'


class OpenAICompatLLM:
    def __init__(self, model: str, registry_path=DEFAULT_REGISTRY, *, timeout_s: float = 60.0, max_retries: int = 1):
        registry = yaml.safe_load(Path(registry_path).read_text(encoding='utf-8')) or {}
        if model not in registry.get('models', {}):
            raise ValueError(f'模型未注册: {model}')
        self.model_config = registry['models'][model]
        env_name = self.model_config['api_key_env']
        key = os.environ.get(env_name)
        if not key:
            raise ValueError(f'缺少 API key 环境变量: {env_name}')
        for field in ['base_url', 'model_id']:
            value = self.model_config[field]
            if not value or str(value).startswith('<'):
                raise ValueError(f'模型 {model} 的 {field} 尚为占位值')
        self.client_kwargs = dict(model=self.model_config['model_id'], base_url=self.model_config['base_url'],
                                  api_key=key, temperature=0, max_retries=max_retries)
        if self.model_config.get('extra_body'):
            # 厂商专有的请求参数（如关闭思考模式），原样放进每次请求的 JSON 正文。
            self.client_kwargs['extra_body'] = self.model_config['extra_body']
        self.timeout_s = timeout_s

    def set_timeout(self, seconds: float):
        """由 agent 在每次调用前设置：min(llm_timeout_s, 剩余时间预算)。"""
        self.timeout_s = seconds

    def _chat(self):
        # 每次调用按当前超时新建客户端；同步请求无法从外部打断，只能靠请求自身的超时。
        from langchain_openai import ChatOpenAI
        from evals.judge_audit import current_audit
        audit = current_audit.get()
        if audit is not None and audit.attempt:
            class AuditedChat(ChatOpenAI):
                def _create_chat_result(self, response, generation_info=None):
                    data = response if isinstance(response, dict) else response.model_dump(mode='json')
                    for choice in data.get('choices') or []:
                        audit.write(event='raw_response_message', choice_index=choice.get('index'),
                                    raw_message=choice.get('message'))
                    return super()._create_chat_result(response, generation_info)
            return AuditedChat(**self.client_kwargs, timeout=self.timeout_s)
        return ChatOpenAI(**self.client_kwargs, timeout=self.timeout_s)

    def complete_json(self, system: str, user: str, schema: type[BaseModel]):
        response = self._chat().with_structured_output(schema, method='function_calling', include_raw=True).invoke(
            [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}])
        from evals.judge_audit import record_raw
        record_raw(response['raw'])
        usage = _usage(response['raw'])
        if response.get('parsing_error'):
            raise LLMOutputError(f"结构化输出解析失败: {response['parsing_error']}", usage)
        parsed = response.get('parsed')
        if parsed is None:
            parsed = _repair_structured(response['raw'], schema)
        if parsed is None:
            # 模型只回了文本，或函数参数不是合法 JSON（且无法补齐）时，parsed 为空且没有 parsing_error。
            raise LLMOutputError(f'结构化输出缺失：模型没有按 {schema.__name__} 返回函数调用（可能只回复了文本或参数不是合法 JSON）', usage)
        return schema.model_validate(parsed), usage

    def chat_with_tools(self, messages: list[dict], tools: list[dict]):
        client = self._chat()
        runnable = client.bind_tools(tools) if tools else client
        response = runnable.invoke(messages)
        calls = [{'id': call['id'], 'name': call['name'], 'args': call['args']} for call in response.tool_calls]
        # 参数不是合法 JSON 的调用会被 LangChain 放进 invalid_tool_calls；不能丢弃，
        # 否则会被当成「不再调用工具」直接写草稿。原文交给执行节点，作为错误反馈给模型。
        calls += [{'id': call.get('id'), 'name': call.get('name') or '', 'args': {INVALID_ARGUMENTS: call.get('args')}}
                  for call in response.invalid_tool_calls]
        return LLMReply(content=response.content, tool_calls=calls), _usage(response)


class FakeLLM:
    """脚本格式 [(方法名, 回复字典或模型, Usage), ...]，顺序不符立即报错。"""
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def _next(self, method, arguments, schema):
        self.calls.append({'method': method, **deepcopy(arguments)})
        if not self.script:
            raise RuntimeError('FakeLLM 超过预设调用次数')
        expected, value, usage = self.script.pop(0)
        if expected != method:
            raise RuntimeError(f'FakeLLM 预期 {expected}，实际 {method}')
        return schema.model_validate(value), Usage.model_validate(usage)

    def complete_json(self, system, user, schema):
        from evals.judge_audit import record_raw
        if self.script:
            record_raw(self.script[0][1])
        return self._next('complete_json', dict(system=system, user=user, schema=schema), schema)

    def chat_with_tools(self, messages, tools):
        return self._next('chat_with_tools', dict(messages=messages, tools=tools), LLMReply)
