"""同步 ToolCaller 接口；MCP 会话在独立线程中维护生命周期。"""
import asyncio
from concurrent.futures import Future
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sys
import threading
import traceback
from typing import Callable, Literal, Optional

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client

from dataset import DatasetProfile, V1_PROFILE, resolve_tool_profile
from tools.errors import failure
from tools.harness import Harness
from tools.impl import Tools
from tools.result_store import ResultStore
from tools.schemas import ALL_TOOLS, TOOLS, TOOLS_V2, function_schemas, function_schemas_v2

ToolCaller = Callable[[str, dict], dict]
PENDING_PROFILE = ContextVar('tool_dataset_profile', default=V1_PROFILE)


class ToolClient:
    profile = V1_PROFILE

    @classmethod
    def for_profile(cls, profile: DatasetProfile, **kwargs):
        selected = resolve_tool_profile(profile)
        kwargs.setdefault('semantic_path', str(selected.semantic_path))
        token = PENDING_PROFILE.set(selected)
        try:
            return cls(**kwargs)
        finally:
            PENDING_PROFILE.reset(token)

    def __init__(self, db_path: str, session_id: str, backend: Literal['inprocess', 'mcp'] = 'inprocess', *,
                 semantic_path: str = 'semantic/metrics.yaml', runs_dir: str = 'runs', sql_timeout_s: float = 10.0,
                 python_timeout_s: float = 30.0, allowed_tools: Optional[list[str]] = None):
        if backend not in ('inprocess', 'mcp'):
            raise ValueError('backend 必须为 inprocess 或 mcp')
        if sql_timeout_s <= 0 or python_timeout_s <= 0:
            raise ValueError('超时必须大于 0')
        self.profile = PENDING_PROFILE.get()
        self.tools = TOOLS if self.profile.name == 'v1' else TOOLS_V2
        self.allowed = set(self.tools if allowed_tools is None else allowed_tools)
        self.backend = backend
        self.closed = False
        self.store = ResultStore(session_id, runs_dir)
        self.harness = Harness(self.store, tools=self.tools)
        self.timeout = max(sql_timeout_s, python_timeout_s) + 30
        if backend == 'inprocess':
            if self.profile.name == 'v1':
                self.implementation = Tools(db_path, semantic_path, self.store, sql_timeout_s, python_timeout_s,
                                            profile=self.profile)
            else:
                from tools.impl_v2 import ToolsV2
                self.implementation = ToolsV2(db_path, semantic_path, self.store, sql_timeout_s, python_timeout_s,
                                              profile=self.profile)
        else:
            environment = get_default_environment()
            if 'DATASET_GUARD' in os.environ:
                environment['DATASET_GUARD'] = os.environ['DATASET_GUARD']
            self.parameters = StdioServerParameters(command=sys.executable, args=[
                '-m', 'tools.server', '--db', str(Path(db_path).resolve()), '--session', session_id,
                '--semantic', str(Path(semantic_path).resolve()), '--runs-dir', str(Path(runs_dir).resolve()),
                '--sql-timeout', str(sql_timeout_s), '--python-timeout', str(python_timeout_s),
                '--dataset', self.profile.name],
                cwd=str(Path(__file__).resolve().parents[1]), env=environment)
            self.ready = Future()
            self.thread = threading.Thread(target=self._thread_main, daemon=True)
            self.thread.start()
            self.ready.result(timeout=30)

    def _thread_main(self):
        try:
            asyncio.run(self._session_loop())
        except Exception as exc:
            if not self.ready.done():
                self.ready.set_exception(exc)

    async def _session_loop(self):
        self.loop = asyncio.get_running_loop()
        self.queue = asyncio.Queue()
        # 同一任务进入/退出 SDK 的上下文，避免跨任务关闭 AnyIO cancel scope。
        async with stdio_client(self.parameters) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                self.ready.set_result(True)
                while True:
                    name, args, future = await self.queue.get()
                    if name is None:
                        future.set_result(None)
                        break
                    try:
                        if name == '__list_tools__':
                            result = await session.list_tools()
                        else:
                            response = await session.call_tool(name, args, read_timeout_seconds=self.timeout)
                            result = response.structured_content or json.loads(response.content[0].text)
                        future.set_result(result)
                    except Exception as exc:
                        future.set_exception(exc)

    def _request(self, name, args):
        future = Future()
        self.loop.call_soon_threadsafe(self.queue.put_nowait, (name, args, future))
        return future.result(timeout=self.timeout + 5)

    def call(self, name: str, args: dict) -> dict:
        if self.closed:
            result = failure('internal', 'ToolClient 已关闭')
            self.harness.log(name, args, result, 0)
            return result
        if self.backend == 'inprocess' or name not in self.tools or name not in self.allowed:
            return self.harness.call(getattr(self, 'implementation', None), name, args, self.allowed)
        try:
            return self._request(name, args)
        except Exception:
            result = failure('internal', 'MCP 通信失败')
            self.harness.log(name, args, result, 0, traceback.format_exc())
            return result

    def tool_schemas(self) -> list[dict]:
        return (function_schemas if self.profile.name == 'v1' else function_schemas_v2)(self.allowed)

    def close(self) -> None:
        if not self.closed and self.backend == 'mcp':
            try:
                self._request(None, {})
            finally:
                self.thread.join(timeout=10)
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
