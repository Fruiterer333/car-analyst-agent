"""车辆拍卖领域生产装配器的查询和时间验证。"""

import json
from datetime import date, datetime

import duckdb
import pytest

from dataset.v2_layer import load_layer
from dataset.v2_time import bounds
from test_v2_semantic import small_semantic_db
from v2_small_db import golden_v2


@pytest.fixture
def assembly(small_semantic_db):
    _, database, _ = small_semantic_db
    with duckdb.connect(str(database), read_only=True, config={"threads": 1}) as conn:
        meta = dict(conn.execute("SELECT * FROM meta ORDER BY key").fetchall())
        assembler = load_layer().assembler(meta, connection=conn)
    return assembler, database


def test_compile_matrix_matches_original_sql(assembly):
    assembler, _ = assembly
    for name, metric in assembler.metrics.items():
        for dim_name in [None, *assembler.dimensions]:
            dim = assembler.dimensions.get(dim_name)
            if dim is not None and assembler.dimension_edges(metric["base_table"], dim) is None:
                continue
            for time_range in assembler.ranges:
                result = assembler.compile_query(name, dim_name, time_range)
                assert result["sql"] == assembler.sql(metric, assembler.meta, dim, time_range)
                assert result["unreachable"] is None


@pytest.mark.parametrize("dimension", ["region", "car_age_bucket", "deal_type", "deal_month"])
def test_unreachable_is_structured(assembly, dimension):
    assembler, _ = assembly
    result = assembler.compile_query("inspection_count", dimension)
    assert result["sql"] is None
    assert result["unreachable"]["dimension"] == dimension
    assert "无法到达" in result["unreachable"]["reason"]


@pytest.mark.parametrize("value", ["o'brien", "x'); DROP TABLE deals; --", ["a", "b'c"], None, [None, "a"], [None]])
def test_filter_values_are_literals(assembly, value):
    assembler, database = assembly
    result = assembler.compile_query("deal_count", filters={"model": value})
    assert result["explain"]["joins"] == ["deal_lot", "lot_vehicle"]
    with duckdb.connect(str(database), read_only=True, config={"threads": 1}) as conn:
        conn.execute(result["sql"]).fetchall()
        assert conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0] > 0


@pytest.mark.parametrize("value", [2015, True, ["a", 2015], [True], 1.5])
def test_string_filter_rejects_wrong_type(assembly, value):
    assembler, _ = assembly
    with pytest.raises(ValueError, match="维度 model 期望类型 字符串") as error:
        assembler.compile_query("deal_count", filters={"model": value})
    assert repr(value[-1] if isinstance(value, list) else value) in str(error.value)


@pytest.mark.parametrize("value,expected", [
    (None, "NULL"), (True, "TRUE"), (False, "FALSE"), (2015, "2015"), (1.5, "1.5"),
    ("o'brien", "'o''brien'"), ("'; DROP TABLE deals; --", "'''; DROP TABLE deals; --'"),
])
def test_sql_literal_encoding(assembly, value, expected):
    assembler, _ = assembly
    assert assembler.literal(value) == expected


@pytest.mark.parametrize("column,valid,invalid", [
    ("i.odometer", [0, 1.5, None], [True, "123"]),
    ("i.has_structural_damage", [True, False, None], [1, "true"]),
])
def test_numeric_and_boolean_types_from_database(assembly, column, valid, invalid):
    assembler, database = assembly
    assembler.dimensions["typed"] = dict(name="typed", column=column, table="inspections", join_path=[])
    with duckdb.connect(str(database), read_only=True, config={"threads": 1}) as conn:
        assembler.bind_dimension_types(conn)
        for value in [*valid, valid]:
            result = assembler.compile_query("inspection_count", filters={"typed": value})
            conn.execute(result["sql"]).fetchall()
    for value in [*invalid, invalid]:
        with pytest.raises(ValueError, match="维度 typed 期望类型"):
            assembler.compile_query("inspection_count", filters={"typed": value})


def test_filter_requires_reliable_database_type(assembly):
    assembler, _ = assembly
    assembler.dimension_types.clear()
    with pytest.raises(ValueError, match="维度 model 缺少可靠列类型"):
        assembler.compile_query("deal_count", filters={"model": "a"})
    assert "IS NULL" in assembler.compile_query("deal_count", filters={"model": None})["sql"]


@pytest.mark.parametrize("options", [
    {"metric": "missing"}, {"dimension": "missing"}, {"time_range": "missing"},
    {"filters": {"missing": "a"}}, {"filters": "SQL"}, {"filters": {"make": []}},
    {"filters": {"make": {"sql": "1=1"}}}, {"filters": {"make": float("inf")}},
    {"start": "2015-01-01"}, {"start": "2015-02-01", "end": "2015-01-01"},
    {"start": "invalid", "end": "2015-01-01"},
])
def test_compile_invalid_arguments(assembly, options):
    assembler, _ = assembly
    with pytest.raises(ValueError):
        assembler.compile_query(**{"metric": "deal_count", **options})


def test_filter_unreachable_is_structured(assembly):
    assembler, _ = assembly
    result = assembler.compile_query("inspection_count", filters={"seller_type": "dealer"})
    assert result["sql"] is None and result["unreachable"]["dimension"] == "seller_type"


def test_explicit_dates_and_explain(assembly):
    assembler, _ = assembly
    result = assembler.compile_query("deal_count", start="2015-01-01", end="2015-06-30")
    assert "DATE '2015-01-01' AND DATE '2015-06-30'" in result["sql"]
    assert result["explain"]["base_table"] == "deals"
    assert result["explain"]["time_field"] == "deal_date"
    assert result["explain"]["time_column"] == "d.deal_date"


@pytest.mark.parametrize("time_field,minimum", [("deal_date", "2014-01-01"),
                                               ("auction_date", "2013-12-31"),
                                               ("inspected_at", "2013-12-22")])
def test_all_uses_metric_time_minimum(time_field, minimum):
    meta = {"data_max_date": "2015-07-21", "time_fields": json.dumps({time_field: {"min": minimum}})}
    start, end = bounds("all", meta, time_field)
    assert str(start.date()) == minimum and str(end.date()) == "2015-07-21"


@pytest.mark.parametrize("anchor,expected", [("2015-06-30", ("2015-04-01", "2015-06-30")),
                                            ("2015-07-01", ("2015-04-01", "2015-06-30"))])
def test_last_complete_quarter(anchor, expected):
    actual = bounds("last_quarter", {"data_max_date": anchor}, "deal_date")
    assert tuple(str(value.date()) for value in actual) == expected


@pytest.mark.parametrize('value', ['2015-03-01', date(2015, 3, 1),
                                 ['2015-03-01', '2015-04-01'], [None, '2015-03-01'], None])
def test_date_filters(assembly, value):
    assembler, database = assembly
    compiled = assembler.compile_query('deal_count', filters={'deal_month': value})
    if value is not None:
        assert "DATE '2015-03-01'" in compiled['sql']
    with duckdb.connect(str(database), read_only=True, config={'threads': 1}) as conn:
        conn.execute(compiled['sql']).fetchall()


@pytest.mark.parametrize('value', [datetime(2015, 3, 1), '2015/03/01', '20150301',
                                 '2015-W10-1', '2015-02-30', '２０１５-０３-０１', '', 1, 1.5, True, {}, b'2015-03-01',
                                 ' 2015-03-01', '2015-03-01 ', "2015-03-01'", '2015-03-01;',
                                 '2015-03-01--', '2015-03-01/*x*/', '2015-03-01\\', '2015-03-01\x00',
                                 '2015-03-01' * 1000, ['2015-03-01', True]])
def test_date_filter_rejects_invalid_values(assembly, value):
    assembler, _ = assembly
    with pytest.raises(ValueError, match='维度 deal_month 期望类型 date'):
        assembler.compile_query('deal_count', filters={'deal_month': value})


def test_golden_date_filter_matches_direct_query(golden_v2):
    with duckdb.connect(str(golden_v2), read_only=True, config={'threads': 1}) as conn:
        meta = dict(conn.execute('SELECT * FROM meta').fetchall())
        assembler = load_layer().assembler(meta, connection=conn)
        compiled = assembler.compile_query('deal_count', filters={'deal_month': '2015-03-01'})
        assert conn.execute(compiled['sql']).fetchone() == conn.execute(
            "SELECT COUNT(*) FROM deals d WHERE d.status = 'completed' AND "
            "CAST(DATE_TRUNC('month', d.deal_date) AS DATE) = DATE '2015-03-01'").fetchone()
