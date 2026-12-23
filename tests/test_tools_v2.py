"""车辆拍卖领域八表工具与传输的一致性。"""

from pathlib import Path
import time

import duckdb
import pytest

from dataset.v2_layer import load_layer
from tools.client import ToolClient, PENDING_PROFILE
from tools.schemas import ALL_TOOLS, ALL_TOOLS_V2
from tools.impl import CONNECTION_SETTINGS
from test_tools import config as small_v1_config
from v2_small_db import small_v2, golden_v2

ROOT = Path(__file__).resolve().parents[1]


def client(database, directory, backend='inprocess', profile='v2'):
    return ToolClient.for_profile(profile, db_path=str(database), session_id='tools', backend=backend,
                                  runs_dir=str(directory))


@pytest.mark.parametrize('backend', ['inprocess', 'mcp'])
def test_profile_really_selects_multitable_tools(small_v2, tmp_path, backend):
    with client(small_v2, tmp_path, backend) as tools:
        assert [item['function']['name'] for item in tools.tool_schemas()] == ALL_TOOLS_V2
        if backend == 'mcp':
            assert [item.name for item in tools._request('__list_tools__', {}).tools] == ALL_TOOLS_V2
        schema = tools.call('describe_schema', {})
        assert schema['ok'] and len(schema['tables']) == 8 and 'view' not in schema
        lookup = tools.call('metrics_lookup', {'query': 'deal_count'})
        assert lookup['matches'][0]['base_table'] == 'deals'
        assert lookup['matches'][0]['filters'] == ["d.status = 'completed'"]


@pytest.mark.parametrize('backend', ['inprocess', 'mcp'])
def test_default_still_has_original_tools(tmp_path, backend):
    settings = small_v1_config.__wrapped__(tmp_path)
    with ToolClient(**settings, backend=backend) as tools:
        assert [item['function']['name'] for item in tools.tool_schemas()] == ALL_TOOLS
        if backend == 'mcp':
            assert [item.name for item in tools._request('__list_tools__', {}).tools] == ALL_TOOLS
        assert tools.call('describe_schema', {})['view'] == 'sales_enriched'
        assert 'base_table' not in tools.call('metrics_lookup', {'query': 'avg_deal_price'})['matches'][0]


@pytest.mark.parametrize('name,args', [
    ('describe_schema', {}), ('metrics_lookup', {'query': '*'}),
    ('metrics_lookup', {'query': '均价', 'top_k': 1}),
    ('compile_metric_sql', {'metric': 'deal_count', 'dimension': 'make'}),
    ('compile_metric_sql', {'metric': 'inspection_count', 'dimension': 'deal_type'}),
    ('compile_metric_sql', {'metric': 'deal_count', 'filters': {'deal_month': '2015-03-02'}}),
    ('run_sql', {'sql': 'SELECT COUNT(*) AS count FROM deals'}),
])
def test_transports_agree(small_v2, tmp_path, monkeypatch, name, args):
    monkeypatch.setattr(time, 'perf_counter', lambda: 0.0)
    with client(small_v2, tmp_path / 'local') as local, client(small_v2, tmp_path / 'remote', 'mcp') as remote:
        a, b = local.call(name, args), remote.call(name, args)
        for result in (a, b):
            if 'result_ref' in result:
                result['result_ref'] = '<reference>'
        if name == 'run_sql':
            b['elapsed_s'] = 0.0
        assert a == b


@pytest.mark.parametrize('dimension', ['region', 'car_age_bucket', 'deal_type'])
def test_unreachable_details_survive_harness(small_v2, tmp_path, dimension):
    with client(small_v2, tmp_path) as tools:
        result = tools.call('compile_metric_sql', {'metric': 'inspection_count', 'dimension': dimension})
        assert not result['ok'] and result['error']['type'] == 'invalid_input'
        assert result['unreachable']['dimension'] == dimension
        assert result['unreachable']['reachable_dimensions'] and result['unreachable']['alternative_metrics']


@pytest.mark.parametrize('table', ['vehicles', 'inspections', 'auction_lots', 'deals', 'makes', 'sellers', 'regions', 'body_types', 'meta'])
def test_business_table_allowlist(small_v2, tmp_path, table):
    with client(small_v2, tmp_path) as tools:
        assert tools.call('run_sql', {'sql': f'SELECT COUNT(*) FROM {table}'})['ok']


@pytest.mark.parametrize('sql', ['DELETE FROM deals', 'SELECT 1; SELECT 2'])
@pytest.mark.parametrize('mode', ['block', 'warn', 'off'])
def test_other_tables_and_writes_rejected(small_v2, tmp_path, monkeypatch, sql, mode):
    monkeypatch.setenv('DATASET_GUARD', mode)
    with client(small_v2, tmp_path) as tools:
        result = tools.call('run_sql', {'sql': sql})
        assert not result['ok'] and result['error']['type'] == 'forbidden'


@pytest.mark.parametrize('mode', [None, 'block', 'warn', 'off'])
@pytest.mark.parametrize('sql', ['SELECT * FROM sales', 'SELECT * FROM sales_enriched',
                                'SELECT * FROM absent', 'SELECT * FROM meta, deals', 'SELECT * FROM range(3)'])
def test_table_guard_modes(small_v2, tmp_path, monkeypatch, mode, sql):
    monkeypatch.delenv('DATASET_GUARD', raising=False)
    if mode is not None:
        monkeypatch.setenv('DATASET_GUARD', mode)
    with client(small_v2, tmp_path) as tools:
        result = tools.call('run_sql', {'sql': sql})
    if mode in (None, 'block'):
        assert not result['ok'] and result['error']['type'] == 'invalid_input'
        assert 'R1' in result['error']['message']
    elif sql in ('SELECT * FROM meta, deals', 'SELECT * FROM range(3)'):
        assert result['ok']
        assert bool(result.get('guard_warnings')) == (mode == 'warn')
        if mode == 'warn':
            assert any(item['rule'] == 'R1' for item in result['guard_warnings'])
    else:
        assert not result['ok'] and result['error']['type'] == 'syntax_error'
        assert 'guard_warnings' not in result


@pytest.mark.parametrize('mode', ['block', 'warn', 'off'])
@pytest.mark.parametrize('backend', ['inprocess', 'mcp'])
def test_guard_join_and_syntax_modes(small_v2, tmp_path, monkeypatch, mode, backend):
    monkeypatch.setenv('DATASET_GUARD', mode)
    with client(small_v2, tmp_path, backend) as tools:
        result = tools.call('run_sql', {'sql': 'SELECT l.lot_id FROM auction_lots l JOIN inspections i ON l.vin=i.vin'})
        if mode == 'block':
            assert not result['ok'] and result['error']['type'] == 'invalid_input'
            assert result['error']['message'].startswith('R3') and 'R2' in result['error']['message']
        else:
            assert result['ok']
            assert bool(result.get('guard_warnings')) == (mode == 'warn')
            if mode == 'warn':
                assert all(set(item) == {'rule', 'message'} for item in result['guard_warnings'])
        syntax = tools.call('run_sql', {'sql': 'SELECT FROM'})
        assert syntax['error']['type'] == 'syntax_error'


@pytest.mark.parametrize('backend', ['inprocess', 'mcp'])
def test_guard_warnings_do_not_block(small_v2, tmp_path, backend):
    with client(small_v2, tmp_path, backend) as tools:
        result = tools.call('run_sql', {'sql': 'SELECT SUM(hammer_price) FROM deals'})
        assert result['ok'] and result['guard_warnings'][0]['rule'] == 'R5'


def test_profile_context_restored(small_v2, tmp_path):
    settings = small_v1_config.__wrapped__(tmp_path)
    for profile in ('v1', 'v2', 'v1'):
        with (client(small_v2, tmp_path / 'multi') if profile == 'v2' else ToolClient(**settings)) as tools:
            schema = tools.call('describe_schema', {})
            assert ('tables' in schema) == (profile == 'v2')
        assert PENDING_PROFILE.get().name == 'v1'


def test_missing_database_explains_generation(tmp_path):
    with pytest.raises(ValueError, match='v2 库缺失') as error:
        client(tmp_path / 'absent.duckdb', tmp_path)
    assert 'python -m data.v2.generate' in str(error.value)


def test_month_warning(small_v2, tmp_path):
    with client(small_v2, tmp_path) as tools:
        result = tools.call('compile_metric_sql', {'metric': 'deal_count', 'filters': {'deal_month': '2015-03-02'}})
        assert result['ok'] and '非月首日期' in result['warnings'][0]
        assert tools.call('run_sql', {'sql': result['sql']})['preview'][0]['value'] == 0


def test_golden_compilation_execution_and_no_fanout(golden_v2, tmp_path):
    from test_v2_semantic import run_matrix
    with client(golden_v2, tmp_path) as tools, duckdb.connect(str(golden_v2), read_only=True, config=CONNECTION_SETTINGS) as conn:
        assembly = tools.implementation.assembly
        for metric, definition in assembly.metrics.items():
            for dimension in [None, *assembly.dimensions]:
                compiled = tools.call('compile_metric_sql', {'metric': metric, **({'dimension': dimension} if dimension else {})})
                if dimension and assembly.dimension_edges(definition['base_table'], assembly.dimensions[dimension]) is None:
                    assert not compiled['ok']
                    continue
                assert compiled['sql'] == assembly.compile_query(metric, dimension)['sql']
                assert conn.execute(compiled['sql']).fetchall()
        result = run_matrix(assembly, conn)
        assert result['grouped_metric_count'] == 210


def test_python_and_chart_unchanged(small_v2, tmp_path):
    with client(small_v2, tmp_path) as tools:
        result = tools.call('run_python', {'code': 'result = 42'})
        assert result['ok'] and result['result_preview'] == [{'value': 42}]
        data = tools.call('run_sql', {'sql': 'SELECT buyer_id, hammer_price FROM deals'})
        chart = tools.call('make_chart', dict(result_ref=data['result_ref'], chart_spec=dict(
            type='bar', x='buyer_id', y='hammer_price', title='成交价', series=None)))
        assert chart['ok'] and Path(chart['chart_path']).is_file()
