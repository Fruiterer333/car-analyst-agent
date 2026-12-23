"""官方 MCP SDK 的 stdio 服务，stdout 只用于协议消息。"""
import argparse
import asyncio
import json

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from dataset import resolve_tool_profile
from tools.harness import Harness
from tools.impl import Tools
from tools.result_store import ResultStore
from tools.schemas import TOOLS, TOOLS_V2


async def serve(args):
    profile = resolve_tool_profile(getattr(args, 'dataset', 'v1'))
    store = ResultStore(args.session, args.runs_dir)
    if profile.name == 'v2':
        from tools.impl_v2 import ToolsV2
        implementation_class, tools = ToolsV2, TOOLS_V2
    else:
        implementation_class, tools = Tools, TOOLS
    implementation = implementation_class(args.db, args.semantic_path, store, args.sql_timeout_s, args.python_timeout_s,
                           profile=profile)
    harness = Harness(store, tools=tools)

    async def list_tools(context, params):
        return types.ListToolsResult(tools=[types.Tool(name=name, description=spec['description'], inputSchema=spec['input_schema']) for name, spec in tools.items()])

    async def call_tool(context, params):
        result = await asyncio.to_thread(harness.call, implementation, params.name, params.arguments or {})
        return types.CallToolResult(content=[types.TextContent(type='text', text=json.dumps(result, ensure_ascii=False))], structuredContent=result, isError=not result['ok'])

    server = Server('car-analyst-tools', on_list_tools=list_tools, on_call_tool=call_tool)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True)
    parser.add_argument('--session', required=True)
    parser.add_argument('--dataset', default='v1')
    parser.add_argument('--semantic', '--semantic-path', dest='semantic_path')
    parser.add_argument('--runs-dir', default='runs')
    parser.add_argument('--sql-timeout', '--sql-timeout-s', dest='sql_timeout_s', type=float, default=10)
    parser.add_argument('--python-timeout', '--python-timeout-s', dest='python_timeout_s', type=float, default=30)
    # 允许列表只由客户端检查，服务端按数据集注册工具。
    args = parser.parse_args()
    try:
        profile = resolve_tool_profile(args.dataset)
        if profile.name == 'v2':
            from dataset.v2 import require_database
            require_database(args.db)
        if args.semantic_path is None:
            args.semantic_path = str(profile.semantic_path)
    except ValueError as exc:
        parser.error(str(exc))
    if args.sql_timeout_s <= 0 or args.python_timeout_s <= 0:
        parser.error('超时必须大于 0')
    asyncio.run(serve(args))


if __name__ == '__main__':
    main()
