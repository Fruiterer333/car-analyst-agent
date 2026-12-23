"""五个工具的业务实现；统一入口由 Harness 包装。"""
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import uuid

import duckdb
import pandas as pd

from dataset import DatasetProfile, resolve_profile
from semantic.load import load_columns, load_semantic
from semantic.time_ranges import resolve_time_range
from tools.errors import ToolError, success
from tools.harness import check_sql
from tools.result_store import as_frame, preview

# Harness 级防护，不是安全沙箱：代码仍有当前用户文件权限，可绕过 Python 补丁。
PYTHON_BOOTSTRAP = r'''
import contextlib, io, json, socket, ssl, traceback
from pathlib import Path
import pandas as pd
import numpy as np

# ssl 必须在 socket.socket 被替换前加载；PyArrow 在 Linux 上会延迟导入它。
def blocked(*args, **kwargs):
    raise RuntimeError('Harness 禁止网络连接')
socket.socket = blocked
socket.create_connection = blocked
socket.getaddrinfo = blocked

class LimitedOutput(io.TextIOBase):
    def __init__(self):
        self.text = ''
        self.truncated = False
    def write(self, text):
        remaining = max(0, 10000 - len(self.text))
        self.text += text[:remaining]
        self.truncated |= len(text) > remaining
        return len(text)

config = json.loads(Path('input.json').read_text())
inputs = {ref: pd.read_parquet(path) for ref, path in config['inputs'].items()}
namespace = {'pd': pd, 'np': np, 'pandas': pd, 'numpy': np, 'inputs': inputs}
namespace.update({'df_' + ref: frame for ref, frame in inputs.items()})
output = LimitedOutput()
response = {}
try:
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        # 用独立文件名编译，traceback 才不会把启动代码的源码行当成用户代码。
        exec(compile(config['code'], '<agent_code>', 'exec'), namespace)
    if 'result' in namespace:
        value = namespace['result']
        if isinstance(value, pd.Series):
            # Series 先转成 DataFrame：索引变成列，无名的值列叫 value。
            value = value.rename(value.name if value.name is not None else 'value').reset_index()
        if isinstance(value, pd.DataFrame):
            value.to_parquet('result.parquet', index=False)
            response['format'] = 'parquet'
        else:
            # pandas JSON 转换兼容 numpy 标量、日期和缺失值。
            Path('result.json').write_text(pd.Series([value]).to_json(date_format='iso'))
            response['format'] = 'json'
except BaseException:
    response['error'] = '\n'.join(traceback.format_exc().splitlines()[-8:])
marker = '\n[stdout 已截断]'
response['stdout'] = output.text[:10000-len(marker)] + marker if output.truncated else output.text
Path('output.json').write_text(json.dumps(response, ensure_ascii=False))
'''


CONNECTION_SETTINGS = {'enable_external_access': 'false', 'autoinstall_known_extensions': 'false',
                       'autoload_known_extensions': 'false', 'lock_configuration': 'true'}

MAX_STORED_ROWS = 100_000   # run_sql 最多保存的行数，超出时 storage_capped = true


def score(query, term):
    if query == term:
        return 1.0
    if query in term or term in query:
        return 0.8
    a = {query[i:i+2] for i in range(len(query)-1)}
    b = {term[i:i+2] for i in range(len(term)-1)}
    return len(a & b) / len(a | b) if a | b else 0.0


class Tools:
    def __init__(self, db_path, semantic_path, store, sql_timeout_s=10, python_timeout_s=30, *,
                 profile: DatasetProfile | None = None):
        self.profile = resolve_profile(profile)
        self.db_path = str(Path(db_path).resolve())
        self.semantic = load_semantic(semantic_path)
        # 列说明与 metrics.yaml 放在同一目录（契约 3.5：semantic/columns.yaml）。
        self.columns = load_columns(Path(semantic_path).parent / 'columns.yaml')
        self.store = store
        self.sql_timeout_s = sql_timeout_s
        self.python_timeout_s = python_timeout_s
        self.max_stored_rows = MAX_STORED_ROWS

    def connect(self):
        # 只读之外再关掉文件/网络访问和扩展自动加载，并锁定配置，查询里无法再改回来。
        # 设置在建连时通过 config 传入：同进程同一数据库文件共享一个 DuckDB 实例，
        # 连接后再执行 SET 会与其他线程已锁定的配置冲突（T06 P2-5）。
        return duckdb.connect(self.db_path, read_only=True, config=CONNECTION_SETTINGS)

    def metrics_lookup(self, query: str, top_k: int = 5):
        with self.connect() as con:
            meta = dict(con.execute('SELECT key, value FROM meta').fetchall())
        context = {key: meta[key] for key in ['data_min_date', 'data_max_date']}
        context['sparse_periods'] = json.loads(meta['sparse_periods'])
        matches = []
        for kind, entries in [('metric', self.semantic.metrics), ('dimension', self.semantic.dimensions), ('time_range', self.semantic.time_ranges)]:
            for entry in entries:
                definition = entry.model_dump()
                terms = [entry.name, entry.label, *definition.get('synonyms', [])]
                value = 1.0 if query == '*' else max((score(query, term) for term in terms if term and query), default=0)
                if value <= 0.2:
                    continue
                item = dict(kind=kind, name=entry.name, label=entry.label, score=value, definition=definition)
                if kind == 'time_range':
                    start, end = resolve_time_range(entry.name, meta)
                    item.update(start=start.isoformat(), end=end.isoformat())
                matches.append(item)
        matches.sort(key=lambda item: (-item['score'], item['name']))
        return success(matches=matches if query == '*' else matches[:top_k], data_context=context)

    def describe_schema(self):
        # 契约 4.1（v1.14）：说明和取值来自 columns.yaml，hidden 列不返回；与语义层开关无关。
        with self.connect() as con:
            columns = con.execute('DESCRIBE sales_enriched').fetchall()
        result = []
        for name, column_type, *_ in columns:
            doc = self.columns.get(name)
            if doc and doc.hidden:
                continue
            result.append(dict(name=name, type=column_type, description=doc.description if doc else '',
                               values=doc.values if doc else None))
        return success(view='sales_enriched', columns=result)

    def run_sql(self, sql: str, max_rows: int = 50):
        sql = check_sql(sql)
        max_rows = min(max_rows, 200)
        with self.connect() as con:
            expired = threading.Event()
            def interrupt():
                expired.set()
                con.interrupt()
            timer = threading.Timer(self.sql_timeout_s, interrupt)
            timer.start()
            try:
                frame, capped = self._fetch_capped(con.execute(sql))
            except duckdb.Error as exc:
                if expired.is_set():
                    raise ToolError('timeout', 'SQL 执行超时') from exc
                raise ToolError('syntax_error', str(exc)) from exc
            finally:
                timer.cancel()
                timer.join()
            if expired.is_set():
                raise ToolError('timeout', 'SQL 执行超时')
        ref = self.store.save(frame)
        fields = dict(result_ref=ref, columns=frame.columns.tolist(), row_count=len(frame),
                      preview=preview(frame, max_rows), truncated=len(frame) > max_rows, storage_capped=capped)
        if capped:
            # 契约 4.1（v1.8）：超出上限时在 message 中提示先聚合。
            fields['message'] = (f'结果超过 {self.max_stored_rows} 行，只保存了前 {self.max_stored_rows} 行；'
                                 '请先在 SQL 中聚合或筛选，再取数。')
        return success(**fields)

    def _fetch_capped(self, cursor):
        """分批读取结果，最多保存 max_stored_rows 行；超出时返回 capped=True，剩余行不再读取。"""
        chunks, total = [], 0
        while total <= self.max_stored_rows:
            # fetch_df_chunk 每批约 2 万行，列类型与 fetchdf 相同（日期仍是 datetime64）。
            chunk = cursor.fetch_df_chunk(10)
            if chunk.empty:
                if not chunks:
                    chunks.append(chunk)   # 空结果也保留列名和类型
                break
            chunks.append(chunk)
            total += len(chunk)
        frame = pd.concat(chunks, ignore_index=True)
        return frame.head(self.max_stored_rows), total > self.max_stored_rows

    def run_python(self, code: str, inputs: list[str] = []):
        frames = {ref: as_frame(self.store.read(ref)) for ref in inputs}
        with tempfile.TemporaryDirectory(prefix='car-tools-') as directory:
            root = Path(directory)
            paths = {}
            for ref, frame in frames.items():
                path = root / f'{ref}.parquet'
                frame.to_parquet(path, index=False)
                paths[ref] = str(path)
            (root / 'input.json').write_text(json.dumps({'code': code, 'inputs': paths}), encoding='utf-8')
            with tempfile.TemporaryFile() as stderr:
                try:
                    process = subprocess.run([sys.executable, '-I', '-c', PYTHON_BOOTSTRAP], cwd=root,
                                             stdout=subprocess.DEVNULL, stderr=stderr,
                                             timeout=self.python_timeout_s, check=False)
                except subprocess.TimeoutExpired as exc:
                    raise ToolError('timeout', 'Python 执行超时，子进程已终止') from exc
                if process.returncode or not (root / 'output.json').exists():
                    # 文件承接 stderr，避免 PIPE 无限占用内存；先脱敏再截取末尾。
                    secrets = [value for name, value in os.environ.items() if value and
                               re.search(r'KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL', name, re.I)]
                    stderr.seek(0, 2)
                    size = stderr.tell()
                    stderr.seek(max(0, size - 8192 - max(map(len, secrets), default=0)))
                    detail = stderr.read().decode('utf-8', errors='replace')
                    for secret in sorted(secrets, key=len, reverse=True):
                        detail = detail.replace(secret, '[REDACTED]')
                    detail = re.sub(r'(?i)(Bearer\s+)[^\s]+', r'\1[REDACTED]', detail)
                    detail = detail[-2000:].strip() or 'stderr 为空'
                    raise ToolError('internal', f'Python 子进程未正常生成结果（退出码 {process.returncode}）：\n{detail}')
            response = json.loads((root / 'output.json').read_text())
            if 'error' in response:
                raise ToolError('syntax_error', response['error'])
            ref, result_preview = None, []
            if 'format' in response:
                value = pd.read_parquet(root / 'result.parquet') if response['format'] == 'parquet' else json.loads((root / 'result.json').read_text())['0']
                ref = self.store.save(value)
                result_preview = preview(value)
            return success(stdout=response['stdout'], result_ref=ref, result_preview=result_preview)

    def make_chart(self, result_ref: str, chart_spec: dict):
        import matplotlib
        matplotlib.use('Agg')
        from matplotlib import pyplot as plt, font_manager
        frame = as_frame(self.store.read(result_ref))
        for column in [chart_spec['x'], chart_spec['y'], chart_spec['series']]:
            if column is not None and column not in frame.columns:
                raise ToolError('not_found', f'列不存在: {column}')
        fonts = {font.name for font in font_manager.fontManager.ttflist}
        font = next((name for name in ['Noto Sans CJK SC', 'Source Han Sans SC', 'PingFang SC', 'Microsoft YaHei', 'SimHei'] if name in fonts), None)
        options = {'axes.unicode_minus': False}
        if font:
            options['font.family'] = font
        path = self.store.charts / f'{uuid.uuid4().hex}.png'
        with plt.rc_context(options):
            fig, ax = plt.subplots()
            try:
                groups = frame.groupby(chart_spec['series'], dropna=False) if chart_spec['series'] else [(None, frame)]
                for label, group in groups:
                    getattr(ax, {'bar': 'bar', 'line': 'plot', 'scatter': 'scatter'}[chart_spec['type']])(
                        group[chart_spec['x']], group[chart_spec['y']], label=str(label) if label is not None else None)
                ax.set(title=chart_spec['title'], xlabel=chart_spec['x'], ylabel=chart_spec['y'])
                if chart_spec['series']:
                    ax.legend()
                fig.tight_layout()
                fig.savefig(path)
            finally:
                plt.close(fig)
        fields = {'chart_path': str(path)}
        if not font:
            fields['warning'] = '未找到指定中文字体，中文可能显示为方框。'
        return success(**fields)
