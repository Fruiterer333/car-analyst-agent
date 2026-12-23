"""计时、只读检查、统一错误处理和逐次调用日志。"""
from datetime import datetime, timezone
import json
import re
import threading
import time
import traceback

from tools.errors import ToolError, failure
from tools.result_store import json_safe
from tools.schemas import TOOLS, validate, validate_v2


BANNED_KEYWORDS = r'\b(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|ATTACH|COPY|EXPORT|INSTALL|LOAD|PRAGMA|SET)\b'


def check_sql(sql):
    # 逐段识别字符串（'' 为转义）、双引号标识符和注释。
    # 关键词检查和语句切分只看「代码部分」，字符串和标识符里的 ; 或关键词不算数。
    tokens = re.findall(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|--[^\n]*|/\*[\s\S]*?\*/|[^'\"/-]+|.", sql)
    statements = []      # 原文切分出的语句，交给 DuckDB 执行
    code_parts = []      # 每条语句去掉注释、字面量后的代码，用于检查
    current, code = '', ''
    for token in tokens:
        if token.startswith(('--', '/*')):
            current += ' '
            code += ' '
        elif token.startswith(("'", '"')) and len(token) > 1:
            current += token
            code += ' ? '
        else:
            chunks = token.split(';')
            current += chunks[0]
            code += chunks[0]
            for chunk in chunks[1:]:
                if current.strip():
                    statements.append(current.strip())
                    code_parts.append(code.strip())
                current, code = chunk, chunk
    if current.strip():
        statements.append(current.strip())
        code_parts.append(code.strip())
    found = sorted({word.upper() for part in code_parts for word in re.findall(BANNED_KEYWORDS, part, re.I)})
    if found:
        raise ToolError('forbidden', f"包含禁止的关键词：{', '.join(found)}；只允许一条 SELECT/WITH 只读语句")
    if len(statements) != 1:
        raise ToolError('forbidden', '只允许一条语句，检测到多条语句或空语句')
    if not re.match(r'^(SELECT|WITH)\b', code_parts[0], re.I):
        raise ToolError('forbidden', '只允许以 SELECT 或 WITH 开头的只读查询')
    return statements[0]


class Harness:
    def __init__(self, store, *, tools=None):
        self.store = store
        self.tools = TOOLS if tools is None else tools
        self.validate = validate if tools is None or tools is TOOLS else validate_v2
        self.lock = threading.Lock()

    def log(self, name, args, result, elapsed, error_detail=None):
        # error_detail 只写日志，记录内部异常的类型和 traceback，不返回给 agent。
        record = {'ts': datetime.now(timezone.utc).isoformat(), 'tool': name, 'args': args,
                  'ok': result['ok'], 'error_type': result['error']['type'] if result['error'] else None,
                  'elapsed_s': elapsed, 'result_ref': result.get('result_ref'), 'error_detail': error_detail}
        with self.lock, (self.store.directory / 'tool_calls.jsonl').open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(json_safe(record), ensure_ascii=False, allow_nan=False) + '\n')

    def call(self, implementation, name, args, allowed=None):
        started = time.perf_counter()
        detail = None
        try:
            if name not in self.tools:
                raise ToolError('not_found', f'未知工具: {name}')
            if allowed is not None and name not in allowed:
                raise ToolError('forbidden', f'工具未获允许: {name}')
            self.validate(args, self.tools[name]['input_schema'])
            result = getattr(implementation, name)(**args)
        except ToolError as exc:
            result = failure(exc.kind, str(exc))
        except Exception:
            result = failure('internal', '工具执行发生内部错误')
            detail = traceback.format_exc()
        elapsed = time.perf_counter() - started
        if result['ok'] and name in ('run_sql', 'run_python'):
            result['elapsed_s'] = elapsed
        self.log(name, args, result, elapsed, detail)
        return result
