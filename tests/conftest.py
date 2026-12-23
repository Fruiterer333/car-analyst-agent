"""离线测试默认关闭 Langfuse，专门的追踪测试可自行设置测试环境变量。"""
import pytest


@pytest.fixture(autouse=True)
def disable_langfuse(monkeypatch):
    for name in ('LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY', 'LANGFUSE_HOST', 'LANGFUSE_BASE_URL'):
        monkeypatch.delenv(name, raising=False)
