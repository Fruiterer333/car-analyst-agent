# 工具与 Harness

安装 `python -m pip install -r requirements.txt`。使用 `tools.client.ToolClient`，
通过 `with ToolClient(db_path, session_id, backend="inprocess") as client` 管理生命周期；
`backend="mcp"` 使用官方 MCP SDK 启动 stdio 子进程。
可选关键字参数：`semantic_path`、`runs_dir`、`sql_timeout_s`、`python_timeout_s`、`allowed_tools`。
`tool_schemas()` 返回允许工具的 OpenAI function calling 格式定义。

服务端启动：`python -m tools.server --db data/car_sales.duckdb --session demo`。
其他参数为 `--semantic`、`--runs-dir`、`--sql-timeout`、`--python-timeout`。
允许列表只由客户端检查；服务端始终注册五个工具。

安全边界：run_python 使用独立 `python -I` 子进程、临时目录、超时和 socket 补丁。
这是 Harness 级防护，**不是安全沙箱**，不能安全执行任意不可信代码。
代码仍具有当前用户的文件权限，也可能通过本地扩展或子进程绕过网络补丁；
没有 OS 级文件、网络、内存或进程树隔离。仅在可信代码与受控环境下使用。
SQL 使用只读连接和关键词检查（字符串和双引号标识符里的内容不参与检查），连接打开后关闭
`enable_external_access` 和扩展自动安装/加载并锁定配置，SQL 无法读取本地文件或访问网络；
每次查询最多保存 100,000 行，超出时返回 `storage_capped: true`。
内部异常只返回 `internal`，异常类型和 traceback 写在 `tool_calls.jsonl` 的 `error_detail` 字段。
结果和日志保存在 `runs/<session_id>/`，不提交 Git。
