"""可选的 Langfuse 追踪（契约 5.4）：密钥和主机地址都设置时才接入，否则什么都不做。"""
from contextlib import contextmanager
from functools import lru_cache
import os

# 契约 5.4（v1.12）：两个密钥都要有，主机地址 LANGFUSE_BASE_URL 或 LANGFUSE_HOST 有一个即可。
# 两个都设置时 langfuse SDK 5.x 自己会优先使用 LANGFUSE_BASE_URL。
KEY_ENV = ('LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY')
HOST_ENV = ('LANGFUSE_BASE_URL', 'LANGFUSE_HOST')


# SDK 默认导出超时 5 秒。联调时到 Langfuse 云端的网络偶尔握手就超过 5 秒，
# 超时的整批 span 会被丢弃（trace 缺少 clarify/plan 等节点），因此默认放宽到 30 秒。
EXPORT_TIMEOUT_S = 30


def enabled():
    return all(os.environ.get(name) for name in KEY_ENV) and any(os.environ.get(name) for name in HOST_ENV)


def client_options():
    """创建 Langfuse 客户端的参数；设置了 LANGFUSE_TIMEOUT 时以它为准。"""
    return {'timeout': int(os.environ.get('LANGFUSE_TIMEOUT') or EXPORT_TIMEOUT_S)}


@lru_cache(maxsize=1)
def _client():
    # 进程内只创建一次；CallbackHandler 通过 get_client() 取到的就是这个实例。
    from langfuse import Langfuse
    return Langfuse(**client_options())


class Trace:
    """一次 run_agent 的追踪句柄；未接入时 trace_id 为 None，callbacks 为空。"""

    def __init__(self, trace_id=None, callbacks=None, root=None, propagate=None):
        self.trace_id = trace_id
        self.callbacks = callbacks or []
        self.root = root
        self.propagate = propagate

    def finish(self, status, answer):
        if self.root is None:
            return
        # status 运行结束才知道：在根观测仍处于活动状态时补写为 trace 属性。
        with self.propagate(metadata={'status': status}):
            self.root.update(output={'status': status, 'answer': answer})


@contextmanager
def trace_run(question, config, session_id):
    if not enabled():
        yield Trace()
        return
    from langfuse import propagate_attributes
    from langfuse.langchain import CallbackHandler
    client = _client()
    # trace 属性的取值用短字符串，问题过长时截断。
    metadata = {'question': question[:200], 'model': config.model, 'session_id': session_id,
                'semantic_layer': str(config.semantic_layer), 'clarify': str(config.clarify),
                'self_check': str(config.self_check)}
    try:
        with client.start_as_current_observation(name='run_agent', as_type='agent', input={'question': question}) as root:
            with propagate_attributes(session_id=session_id, metadata=metadata, trace_name='run_agent'):
                yield Trace(client.get_current_trace_id(), [CallbackHandler()], root, propagate_attributes)
    finally:
        client.flush()
