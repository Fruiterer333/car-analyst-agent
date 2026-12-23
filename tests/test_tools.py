"""使用临时数据库、最小语义文件验证工具与真实 MCP stdio 协议。"""
import hashlib
import json
from pathlib import Path
import sys
import time

import duckdb
import pandas as pd
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data.build_db import DIM_SCHEMAS, SALES_SCHEMA, VIEW_SQL
from tools.client import ToolClient
from tools.result_store import ResultStore
from tools.schemas import TOOLS


@pytest.fixture
def config(tmp_path):
    db = tmp_path / 'test.duckdb'
    with duckdb.connect(str(db)) as con:
        for name, schema in DIM_SCHEMAS.items():
            con.execute(f'CREATE TABLE {name} ({schema})')
        con.execute(f'CREATE TABLE sales ({SALES_SCHEMA})')
        con.execute("INSERT INTO meta VALUES ('data_min_date','2015-01-01'),('data_max_date','2015-07-21'),('sparse_periods','[]')")
        con.execute("INSERT INTO sales (sale_id, selling_price, mmr, car_age, sale_date) SELECT i+1, i*100, 1000, i%15, DATE '2015-01-01' FROM range(30) t(i)")
        con.execute(VIEW_SQL)
    semantic = tmp_path / 'metrics.yaml'
    semantic.write_text(yaml.safe_dump({
        'metrics': [dict(name='avg_deal_price', label='平均成交价', synonyms=['均价'], sql='AVG(selling_price)', unit='USD', default_time_range='all', notes='测试指标')],
        'dimensions': [dict(name='car_age', label='车龄', synonyms=[], column='car_age', notes='测试维度')],
        'time_ranges': [dict(name='all', label='全部数据', definition='全部'), dict(name='last_quarter', label='上个季度', definition='最近完整季度')],
    }, allow_unicode=True), encoding='utf-8')
    # describe_schema 读取与 metrics.yaml 同目录的 columns.yaml（契约 3.5），使用仓库中的正式文件。
    (tmp_path / 'columns.yaml').write_bytes((ROOT / 'semantic/columns.yaml').read_bytes())
    return dict(db_path=str(db), session_id='unit', semantic_path=str(semantic), runs_dir=str(tmp_path / 'runs'), sql_timeout_s=1, python_timeout_s=3)


@pytest.fixture
def client(config):
    with ToolClient(**config) as instance:
        yield instance


def assert_error(result, kind):
    assert result['ok'] is False
    assert result['error']['type'] == kind
    assert result['error']['retryable'] == (kind not in ('forbidden', 'internal'))


def test_lookup_and_schema(client):
    assert client.call('metrics_lookup', {'query': '均价'})['matches'][0]['name'] == 'avg_deal_price'
    result = client.call('metrics_lookup', {'query': '上个季度'})
    assert result['matches'][0]['start'] == '2015-04-01'
    assert result['matches'][0]['end'] == '2015-06-30'
    assert result['data_context']['sparse_periods'] == []
    assert len(client.call('metrics_lookup', {'query': '*', 'top_k': 1})['matches']) == 4
    columns = client.call('describe_schema', {})['columns']
    assert {'selling_price', 'premium_ratio', 'car_age_bucket'} <= {x['name'] for x in columns}
    assert next(x['description'] for x in columns if x['name'] == 'car_age').startswith('车龄（年）')


def test_sql_results(client):
    result = client.call('run_sql', {'sql': 'SELECT * FROM sales_enriched', 'max_rows': 3})
    assert result['ok'], result
    assert result['row_count'] == 30 and len(result['preview']) == 3 and result['truncated']
    assert result['preview'][0]['sale_date'] == '2015-01-01'
    assert len(client.store.read(result['result_ref'])) == 30
    result = client.call('run_sql', {'sql': 'SELECT * FROM range(300)', 'max_rows': 1000})
    assert len(result['preview']) == 200
    assert client.call('run_sql', {'sql': "-- comment\nWITH t AS (SELECT ';--' AS x) SELECT * FROM t;"})['ok']


@pytest.mark.parametrize('sql', ['DELETE FROM sales', 'DROP TABLE sales', "ATTACH 'x' AS x", "COPY sales TO 'x'", 'SELECT 1; DROP TABLE sales', 'SELECT 1; SELECT 2', '/*hello*/ UPDATE sales SET year=0'])
def test_forbidden_sql_unchanged(client, config, sql):
    before = hashlib.sha256(Path(config['db_path']).read_bytes()).hexdigest()
    assert_error(client.call('run_sql', {'sql': sql}), 'forbidden')
    assert hashlib.sha256(Path(config['db_path']).read_bytes()).hexdigest() == before


def test_sql_error_and_timeout(client):
    result = client.call('run_sql', {'sql': 'SELECT nonexisting FROM sales'})
    assert_error(result, 'syntax_error')
    assert 'nonexisting' in result['error']['message']
    start = time.monotonic()
    result = client.call('run_sql', {'sql': 'SELECT SUM(a.i*b.i) FROM range(100000000) a(i), range(100000000) b(i)'})
    assert_error(result, 'timeout')
    assert time.monotonic() - start < 3
    assert client.call('run_sql', {'sql': 'SELECT 1'})['ok']


def chart_args(ref):
    return {'result_ref': ref, 'chart_spec': dict(type='bar', x='car_age', y='mean', title='平均成交价', series=None)}


def test_python_chart_chain(client):
    ref = client.call('run_sql', {'sql': 'SELECT car_age, selling_price FROM sales'})['result_ref']
    result = client.call('run_python', {'code': f"assert df_{ref}.equals(inputs['{ref}'])\nresult = df_{ref}.groupby('car_age').selling_price.mean().reset_index(name='mean')", 'inputs': [ref]})
    assert result['ok'], result
    value = client.store.read(result['result_ref'])
    assert value['mean'].iloc[0] == 750
    chart = client.call('make_chart', chart_args(result['result_ref']))
    assert chart['ok'], chart
    assert Path(chart['chart_path']).read_bytes().startswith(b'\x89PNG')
    args = chart_args(result['result_ref']); del args['chart_spec']['x']
    assert_error(client.call('make_chart', args), 'invalid_input')
    args = chart_args(result['result_ref']); args['chart_spec']['x'] = 'absent'
    assert_error(client.call('make_chart', args), 'not_found')


@pytest.mark.parametrize('expression,expected', [('np.int64(7)', 7), ("{'answer': 42}", {'answer': 42})])
def test_python_scalar_dict(client, expression, expected):
    result = client.call('run_python', {'code': 'result = ' + expression})
    assert result['ok'], result
    assert client.store.read(result['result_ref']) == expected


def test_python_timeout_network_error_stdout(client):
    assert_error(client.call('run_python', {'code': 'while True: pass'}), 'timeout')
    result = client.call('run_python', {'code': "import socket\nsocket.create_connection(('example.com',80))"})
    assert_error(result, 'syntax_error')
    assert 'RuntimeError' in result['error']['message']
    result = client.call('run_python', {'code': "print('a' * 11000)"})
    assert result['ok'], result
    assert len(result['stdout']) <= 10000 and '截断' in result['stdout']
    assert_error(client.call('run_python', {'code': 'result = 1/0'}), 'syntax_error')


def test_not_found_validation_logs(client):
    calls = [('run_python', {'code': '', 'inputs': ['r_00000000']}), ('make_chart', chart_args('r_00000000')), ('unknown', {})]
    log = client.store.directory / 'tool_calls.jsonl'
    for index, (name, args) in enumerate(calls, 1):
        assert_error(client.call(name, args), 'not_found')
        lines = log.read_text().splitlines()
        assert len(lines) == index
        assert set(json.loads(lines[-1])) == {'ts', 'tool', 'args', 'ok', 'error_type', 'elapsed_s', 'result_ref', 'error_detail'}
    assert_error(client.call('run_sql', {'sql': 'SELECT 1', 'max_rows': -1}), 'invalid_input')


def test_internal_failure_is_logged(client, monkeypatch):
    def broken():
        raise RuntimeError('private internals')
    monkeypatch.setattr(client.implementation, 'describe_schema', broken)
    result = client.call('describe_schema', {})
    assert_error(result, 'internal')
    assert 'private' not in result['error']['message']
    # 异常类型和 traceback 只写进日志的 error_detail。
    record = json.loads((client.store.directory / 'tool_calls.jsonl').read_text().splitlines()[-1])
    assert 'RuntimeError: private internals' in record['error_detail'] and 'Traceback' in record['error_detail']


@pytest.mark.parametrize('backend', ['inprocess', 'mcp'])
def test_allowlist_schemas_and_close(config, backend):
    with ToolClient(**config, backend=backend, allowed_tools=['describe_schema']) as client:
        assert [x['function']['name'] for x in client.tool_schemas()] == ['describe_schema']
        assert_error(client.call('metrics_lookup', {'query': '*'}), 'forbidden')
        assert_error(client.call('missing', {}), 'not_found')
        assert client.call('describe_schema', {})['ok']
    client.close()
    assert_error(client.call('describe_schema', {}), 'internal')


def test_mcp_list_and_backend_parity(config):
    with ToolClient(**config) as local, ToolClient(**{**config, 'session_id': 'mcp'}, backend='mcp') as remote:
        listed = remote._request('__list_tools__', {})
        assert {t.name for t in listed.tools} == set(TOOLS)
        for tool in listed.tools:
            assert tool.input_schema == TOOLS[tool.name]['input_schema']
        for name, args in [('describe_schema', {}), ('metrics_lookup', {'query': '*'}), ('run_sql', {'sql': 'SELECT nonexisting FROM sales'})]:
            assert local.call(name, args) == remote.call(name, args)
        result = remote.call('run_sql', {'sql': 'SELECT 42 AS value'})
        assert result['preview'] == [{'value': 42}]
        assert ResultStore('mcp', config['runs_dir']).read(result['result_ref']).iloc[0, 0] == 42
        assert len((remote.store.directory / 'tool_calls.jsonl').read_text().splitlines()) == 4


# ---- 审查补充的回归测试 ----

@pytest.mark.parametrize('backend', ['inprocess', 'mcp'])
def test_sql_preview_values_are_json_serializable(config, backend):
    # 契约 4.1：preview 的值都可 JSON 序列化。LIST、INTERVAL、UUID、BLOB 曾导致 internal 或 MCP 通信失败。
    sql = ("SELECT list(sale_id ORDER BY sale_id)[1:3] AS ids, INTERVAL 1 DAY AS one_day, "
           "'00000000-0000-0000-0000-000000000001'::UUID AS u, 'x'::BLOB AS b, DATE '2015-01-02' AS day FROM sales")
    with ToolClient(**config, backend=backend) as client:
        result = client.call('run_sql', {'sql': sql})
        assert result['ok'], result
        json.dumps(result, allow_nan=False)
        row = result['preview'][0]
        assert row['ids'] == [1, 2, 3]
        assert row['day'] == '2015-01-02'
        assert isinstance(row['one_day'], str) and isinstance(row['u'], str) and isinstance(row['b'], str)
        # 失败的 MCP 传输不应在日志里留下一成功一失败两条记录。
        assert len((client.store.directory / 'tool_calls.jsonl').read_text().splitlines()) == 1


@pytest.mark.parametrize('sql', ['select 1 as a', '  SeLeCt 1 AS a', 'with t as (select 1 a) select * from t',
                                 '/* c */ SELECT 1 AS a', 'SELECT 1 AS a -- ; DROP TABLE sales', 'SELECT 1 AS a;;'])
def test_sql_case_comments_and_trailing_semicolons_allowed(client, sql):
    result = client.call('run_sql', {'sql': sql})
    assert result['ok'], result
    assert result['row_count'] == 1


@pytest.mark.parametrize('sql', ['WITH t AS (SELECT 1) DELETE FROM sales', 'set threads=1', 'select 1; -- x\ndrop table sales'])
def test_sql_hidden_write_forbidden(client, sql):
    assert_error(client.call('run_sql', {'sql': sql}), 'forbidden')


def test_python_traceback_points_to_user_code(client):
    # 用户代码和启动代码曾共用文件名 <string>，traceback 显示的是启动代码的源码行。
    result = client.call('run_python', {'code': "x = 1\nraise ValueError('bad value')"})
    assert_error(result, 'syntax_error')
    message = result['error']['message']
    assert 'ValueError: bad value' in message and 'line 2' in message
    assert 'from pathlib import Path' not in message and 'import contextlib' not in message


def test_python_timeout_removes_temp_dir(client, tmp_path):
    marker = tmp_path / 'cwd.txt'
    code = f"import os\nopen({str(marker)!r}, 'w').write(os.getcwd())\nwhile True: pass"
    start = time.monotonic()
    assert_error(client.call('run_python', {'code': code}), 'timeout')
    assert time.monotonic() - start < 6
    assert not Path(marker.read_text()).exists()


def test_result_ref_is_session_scoped(config):
    with ToolClient(**config) as first, ToolClient(**{**config, 'session_id': 'other'}) as second:
        ref = first.call('run_sql', {'sql': 'SELECT 1 AS a'})['result_ref']
        assert_error(second.call('run_python', {'code': 'print(1)', 'inputs': [ref]}), 'not_found')
        assert_error(second.call('make_chart', chart_args(ref)), 'not_found')


def test_mcp_close_stops_server_and_cli_matches_contract(config):
    import subprocess
    session = 'close_check'
    with ToolClient(**{**config, 'session_id': session}, backend='mcp') as client:
        assert client.call('describe_schema', {})['ok']
    time.sleep(1)
    alive = subprocess.run(['pgrep', '-f', f'tools.server.*--session {session}'], capture_output=True, text=True).stdout.split()
    assert alive == []
    # 契约 v1.7 4.4：命令行参数名与构造参数一一对应。
    help_text = subprocess.run([sys.executable, '-m', 'tools.server', '--help'], cwd=ROOT, capture_output=True, text=True).stdout
    for option in ['--db', '--session', '--semantic', '--runs-dir', '--sql-timeout', '--python-timeout']:
        assert option in help_text


def test_v17_toolclient_interface(config):
    # 契约 v1.7 4.4：ALL_TOOLS、构造参数及默认值、call 的 not_found/forbidden、tool_schemas 格式、close。
    import inspect
    from tools.client import ALL_TOOLS
    assert ALL_TOOLS == ['metrics_lookup', 'describe_schema', 'run_sql', 'run_python', 'make_chart']
    params = inspect.signature(ToolClient.__init__).parameters
    assert list(params)[1:4] == ['db_path', 'session_id', 'backend'] and params['backend'].default == 'inprocess'
    defaults = {name: p.default for name, p in params.items() if p.kind is inspect.Parameter.KEYWORD_ONLY}
    assert defaults == {'semantic_path': 'semantic/metrics.yaml', 'runs_dir': 'runs', 'sql_timeout_s': 10.0,
                        'python_timeout_s': 30.0, 'allowed_tools': None}
    with ToolClient(**config) as client:
        schemas = client.tool_schemas()
        assert [s['function']['name'] for s in schemas] == ALL_TOOLS
        for item in schemas:
            assert item['type'] == 'function'
            assert set(item['function']) == {'name', 'description', 'parameters'}
            assert item['function']['parameters'] == TOOLS[item['function']['name']]['input_schema']
            assert {'type', 'properties', 'required'} <= set(item['function']['parameters'])
    assert client.close() is None  # 重复关闭不报错
    with ToolClient(**config, allowed_tools=['run_sql']) as client:
        assert_error(client.call('not_a_tool', {}), 'not_found')
        assert_error(client.call('describe_schema', {}), 'forbidden')


def test_backend_parity_full_chain(config):
    # 两种后端对同一调用返回相同结果，耗时、随机 ref 和图片文件名除外。
    def normalize(result):
        result = json.loads(json.dumps(result))
        result.pop('elapsed_s', None)
        if result.get('result_ref'):
            result['result_ref'] = 'REF'
        if result.get('chart_path'):
            result['chart_path'] = Path(result['chart_path']).suffix
        return result
    outputs = []
    for backend in ['inprocess', 'mcp']:
        with ToolClient(**{**config, 'session_id': 'parity_' + backend}, backend=backend) as client:
            sql = client.call('run_sql', {'sql': 'SELECT car_age, AVG(selling_price) AS mean FROM sales_enriched GROUP BY 1 ORDER BY 1', 'max_rows': 5})
            python = client.call('run_python', {'code': f"result = df_{sql['result_ref']}.head(3)\nprint(len(result))", 'inputs': [sql['result_ref']]})
            chart = client.call('make_chart', chart_args(python['result_ref']))
            outputs.append([normalize(r) for r in [client.call('metrics_lookup', {'query': '上个季度'}), client.call('describe_schema', {}), sql, python, chart,
                                                   client.call('run_sql', {'sql': 'DROP TABLE sales'}), client.call('run_python', {'code': 'result = 1/0'})]])
    assert outputs[0] == outputs[1]
    assert all(r['ok'] for r in outputs[0][:5])


# ---- T03 补丁（D4/D5/D6/D8、error_detail）----

@pytest.mark.parametrize('sql', ["SELECT COUNT(*) AS n FROM sales_enriched WHERE seller_name = 'car drop'",
                                 "SELECT 'a;b' AS x", "SELECT 'it''s; DELETE' AS x", 'SELECT 1 AS "set"'])
def test_sql_literals_and_quoted_identifiers_skip_checks(client, sql):
    result = client.call('run_sql', {'sql': sql})
    assert result['ok'], result
    assert result['row_count'] == 1


def test_forbidden_message_names_keyword(client):
    result = client.call('run_sql', {'sql': 'SELECT 1; DROP TABLE sales'})
    assert_error(result, 'forbidden')
    assert 'DROP' in result['error']['message']


@pytest.mark.parametrize('sql', ["SELECT length(content) AS n FROM read_text('{path}')",
                                 "SELECT count(*) AS n FROM glob('{dir}/*')",
                                 "SELECT count(*) AS n FROM read_csv('{path}')"])
def test_sql_cannot_access_local_files(client, config, tmp_path, sql):
    path = tmp_path / 'secret.csv'
    path.write_text('a,b\n1,2\n', encoding='utf-8')
    result = client.call('run_sql', {'sql': sql.format(path=path, dir=tmp_path)})
    assert result['ok'] is False
    assert 'disabled' in result['error']['message'] or 'Permission' in result['error']['message']


def test_sql_storage_cap(client):
    client.implementation.max_stored_rows = 50
    capped = client.call('run_sql', {'sql': 'SELECT * FROM range(30000)', 'max_rows': 3})
    assert capped['ok'] and capped['storage_capped'] is True
    assert capped['row_count'] == 50 and len(client.store.read(capped['result_ref'])) == 50
    assert '聚合' in capped['message']
    exact = client.call('run_sql', {'sql': 'SELECT * FROM range(50)'})
    assert exact['storage_capped'] is False and exact['row_count'] == 50 and 'message' not in exact
    empty = client.call('run_sql', {'sql': 'SELECT car_age FROM sales WHERE 1 = 0'})
    assert empty['ok'] and empty['row_count'] == 0 and empty['columns'] == ['car_age'] and empty['storage_capped'] is False


def test_sql_keeps_datetime_types_for_python(client):
    ref = client.call('run_sql', {'sql': 'SELECT sale_date FROM sales_enriched'})['result_ref']
    result = client.call('run_python', {'code': f"print(df_{ref}.sale_date.dt.month.iloc[0])", 'inputs': [ref]})
    assert result['ok'] and result['stdout'].strip() == '1', result


@pytest.mark.parametrize('expression,columns', [
    ("df.groupby('car_age').selling_price.mean()", ['car_age', 'selling_price']),
    ("pd.Series([1, 2])", ['index', 'value']),
])
def test_python_series_result_becomes_dataframe(client, expression, columns):
    ref = client.call('run_sql', {'sql': 'SELECT car_age, selling_price FROM sales'})['result_ref']
    result = client.call('run_python', {'code': f"df = df_{ref}\nresult = {expression}", 'inputs': [ref]})
    assert result['ok'], result
    stored = client.store.read(result['result_ref'])
    assert isinstance(stored, pd.DataFrame) and stored.columns.tolist() == columns


def test_tool_descriptions_cover_what_when_caveats():
    import re
    for name, spec in TOOLS.items():
        sentences = [s for s in re.split(r'[。；]', spec['description']) if s.strip()]
        assert 3 <= len(sentences) <= 5, (name, sentences)
    assert '原样使用' in TOOLS['metrics_lookup']['description'] and 'data_context' in TOOLS['metrics_lookup']['description']
    assert 'result_ref' in TOOLS['run_sql']['description'] and 'df_<ref>' in TOOLS['run_python']['description']



# ---- 契约 v1.14：列说明 semantic/columns.yaml ----

def test_columns_yaml_covers_every_view_column(config):
    # 防止以后给 sales_enriched 加列时漏写说明：视图的每一列都要有条目且 description 非空。
    from semantic.load import load_columns
    docs = load_columns(ROOT / 'semantic/columns.yaml')
    with duckdb.connect(config['db_path'], read_only=True) as con:
        view_columns = [row[0] for row in con.execute('DESCRIBE sales_enriched').fetchall()]
    assert set(view_columns) == set(docs)
    assert all(docs[name].description.strip() for name in view_columns)
    assert {name for name, doc in docs.items() if doc.hidden} == {'condition_raw', 'body_raw', 'seller_id'}
    for name in ['body_type', 'make_tier', 'origin', 'seller_type', 'region', 'transmission', 'car_age_bucket', 'country']:
        assert docs[name].values, name
    assert '10–50' in docs['condition'].description and '越高越好' in docs['condition'].description


def test_describe_schema_hides_provenance_and_returns_values(client):
    columns = {c['name']: c for c in client.call('describe_schema', {})['columns']}
    assert not {'condition_raw', 'body_raw', 'seller_id'} & set(columns)
    assert columns['body_type']['values']['Sedan'] == '轿车' and columns['body_type']['description']
    assert columns['selling_price']['values'] is None and columns['selling_price']['description']
    with duckdb.connect(client.implementation.db_path, read_only=True) as con:
        assert con.execute('SELECT COUNT(condition_raw) FROM sales_enriched').fetchone() is not None   # SQL 仍可查询隐藏列


def test_describe_schema_same_without_semantic_layer(config):
    # 列说明不受语义层开关控制：去掉 metrics_lookup 的客户端返回相同的 schema。
    with ToolClient(**config) as full, ToolClient(**{**config, 'session_id': 'nosem'},
                                                   allowed_tools=['describe_schema', 'run_sql', 'run_python', 'make_chart']) as no_semantic:
        assert full.call('describe_schema', {}) == no_semantic.call('describe_schema', {})


def test_concurrent_inprocess_run_sql_without_lock(config, tmp_path):
    # 契约 T06 P2-5：同进程多线程不加任何锁，8 个线程共 40 次 run_sql 全部成功，且外部文件访问仍被拦截。
    from concurrent.futures import ThreadPoolExecutor
    secret = tmp_path / 'secret.txt'
    secret.write_text('secret', encoding='utf-8')
    clients = [ToolClient(**{**config, 'session_id': f'thread{i}'}) for i in range(8)]
    try:
        def work(index):
            return clients[index % 8].call('run_sql', {'sql': f'SELECT COUNT(*) + {index} AS n FROM sales_enriched'})
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(work, range(40)))
        assert [r['ok'] for r in results] == [True] * 40, [r.get('error') for r in results if not r['ok']]
        assert [r['preview'][0]['n'] for r in results] == [30 + i for i in range(40)]
        blocked = clients[0].call('run_sql', {'sql': f"SELECT content FROM read_text('{secret}')"})
        assert blocked['ok'] is False
        assert 'disabled' in blocked['error']['message'] or 'Permission' in blocked['error']['message']
        changed = clients[0].call('run_sql', {'sql': 'SELECT current_setting(\'enable_external_access\') AS v'})
        assert changed['ok'] and changed['preview'][0]['v'] is False
    finally:
        for client in clients:
            client.close()


@pytest.mark.parametrize('exit_code', [0, 7])
def test_python_child_exit_has_bounded_redacted_reason(client, monkeypatch, exit_code):
    # 模拟启动/原生扩展崩溃：没有 output.json，不能误报为分析代码语法错误。
    monkeypatch.setenv('TEST_API_KEY', 'test-secret-value')
    result = client.call('run_python', {'code':
        "import os\nos.write(2, b'x' * 5000 + "
        "b'\\nRuntimeError: dependency unavailable test-secret-value Bearer hidden-token\\n')\n"
        f"os._exit({exit_code})"})
    assert_error(result, 'internal')
    message = result['error']['message']
    assert f'退出码 {exit_code}' in message
    assert 'RuntimeError: dependency unavailable' in message
    assert 'test-secret-value' not in message and 'hidden-token' not in message
    assert '[REDACTED]' in message and len(message) < 2100


def test_python_input_table_ssl_and_network_guard(client):
    # 与 Docker 同一路径：Parquet 延迟导入 SSL 后，输入表与禁网都应正常。
    ref = client.call('run_sql', {'sql': 'SELECT 1 AS value UNION ALL SELECT 2'})['result_ref']
    result = client.call('run_python', {'inputs': [ref], 'code':
        "import ssl, socket\n"
        "try:\n    socket.create_connection(('example.com', 80))\n"
        "except RuntimeError:\n    pass\n"
        "else:\n    raise AssertionError('network guard missing')\n"
        f"result = inputs['{ref}'].value.sum()"})
    assert result['ok'], result
    assert client.store.read(result['result_ref']) == 3
