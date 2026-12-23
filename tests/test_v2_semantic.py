"""车辆拍卖领域生产语义装配的执行与一致性检查。"""

import copy
import json
from pathlib import Path
import sys

import duckdb
import numpy as np
import pandas as pd
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data.v2.generate import generate
from data.v2.foundation import file_hash
from v2_support import real_v1, make_v1

METRICS = (
    "deal_count",
    "avg_hammer_price",
    "median_hammer_price",
    "avg_buyer_total",
    "fee_revenue",
    "avg_mmr",
    "premium_rate",
    "lot_count",
    "sell_through_rate",
    "no_sale_rate",
    "avg_runs_to_sell",
    "cancel_rate",
    "post_sale_share",
    "inspection_count",
    "avg_condition",
    "avg_odometer",
)
DIMENSIONS = (
    "make",
    "model",
    "make_tier",
    "origin",
    "body_type",
    "transmission",
    "state",
    "region",
    "seller_type",
    "car_age_bucket",
    "deal_type",
    "lot_status",
    "grade_band",
    "auction_month",
    "deal_month",
)
BUSINESS_TABLES = {
    "vehicles",
    "inspections",
    "auction_lots",
    "deals",
    "makes",
    "sellers",
    "regions",
    "body_types",
}


def read_yaml():
    directory = ROOT / "semantic_v2"
    return tuple(
        yaml.safe_load((directory / name).read_text(encoding="utf-8"))
        for name in ["dataset.yaml", "metrics.yaml", "columns.yaml"]
    )


from dataset.v2_assembler import Assembler



def test_structure_and_minimum_definitions():
    dataset, layer, columns = read_yaml()
    assembly = Assembler(dataset, layer, columns)
    assert set(assembly.metrics) == set(METRICS)
    assert set(assembly.dimensions) == set(DIMENSIONS)
    completed = {
        "deal_count",
        "avg_hammer_price",
        "median_hammer_price",
        "avg_buyer_total",
        "fee_revenue",
        "avg_mmr",
        "premium_rate",
        "avg_runs_to_sell",
        "post_sale_share",
    }
    for name in completed:
        metric = assembly.metrics[name]
        assert metric["base_table"] == "deals"
        assert metric["filters"] == ["d.status = 'completed'"]
        assert metric["time_field"] == "deal_date"
    assert assembly.metrics["cancel_rate"]["filters"] == []
    assert assembly.metrics["cancel_rate"]["base_table"] == "deals"
    assert assembly.metrics["cancel_rate"]["time_field"] == "deal_date"
    assert assembly.metrics["lot_count"]["filters"] == ["l.status <> 'withdrawn'"]
    for name in ["sell_through_rate", "no_sale_rate"]:
        assert assembly.metrics[name]["filters"] == [
            "l.status IN ('sold','post_sale','no_sale')"
        ]
    assert (
        assembly.metrics["inspection_count"]["sql"]
        == "COUNT(DISTINCT LOWER(i.vin) || '|' || CAST(i.inspected_at AS VARCHAR))"
    )
    assert set(assembly.relationships) == {
        "deal_lot",
        "lot_vehicle",
        "lot_inspection",
        "inspection_vehicle",
        "lot_seller",
        "lot_region",
        "vehicle_make",
        "vehicle_body",
    }
    assert dataset["gold_time_column"] == "d.deal_date"


@pytest.mark.parametrize(
    "failure",
    [
        "duplicate_metric",
        "duplicate_alias",
        "duplicate_synonym",
        "unknown_base",
        "unknown_time",
        "unknown_range",
        "unknown_relationship",
        "reverse_relationship",
        "bad_endpoint",
        "bad_column",
        "omitted_metric_path",
        "bad_dimension_table",
        "disconnected_dimension_path",
        "empty_description",
    ],
)
def test_invalid_structure_is_rejected(failure):
    dataset, layer, columns = copy.deepcopy(read_yaml())
    if failure == "duplicate_metric":
        layer["metrics"].append(copy.deepcopy(layer["metrics"][0]))
    elif failure == "duplicate_alias":
        layer["tables"][1]["alias"] = layer["tables"][0]["alias"]
    elif failure == "duplicate_synonym":
        layer["time_fields"][0]["synonyms"].append(layer["metrics"][0]["synonyms"][0])
    elif failure == "unknown_base":
        layer["metrics"][0]["base_table"] = "unknown"
    elif failure == "unknown_time":
        layer["metrics"][0]["time_field"] = "unknown"
    elif failure == "unknown_range":
        layer["metrics"][0]["default_time_range"] = "unknown"
    elif failure == "unknown_relationship":
        layer["metrics"][0]["join_path"] = ["unknown"]
    elif failure == "reverse_relationship":
        layer["relationships"][0]["cardinality"] = "one_to_many"
    elif failure == "bad_endpoint":
        layer["relationships"][0]["right"] = "unknown.id"
    elif failure == "bad_column":
        layer["metrics"][0]["sql"] = "AVG(d.missing_column)"
    elif failure == "omitted_metric_path":
        next(x for x in layer["metrics"] if x["name"] == "avg_mmr")["join_path"] = []
    elif failure == "bad_dimension_table":
        layer["dimensions"][0]["table"] = "unknown"
    elif failure == "disconnected_dimension_path":
        layer["dimensions"][0]["join_path"] = ["vehicle_make", "lot_region"]
    elif failure == "empty_description":
        columns["tables"][0]["columns"][0]["description"] = ""
    with pytest.raises(ValueError):
        Assembler(dataset, layer, columns)


def check_column_coverage(assembly, conn):
    actual = dict(
        conn.execute(
            "SELECT table_name, list(column_name ORDER BY ordinal_position) FROM information_schema.columns GROUP BY table_name ORDER BY table_name"
        ).fetchall()
    )
    assert set(actual) == set(assembly.columns)
    for name, columns in actual.items():
        assert columns == list(
            assembly.columns[name]
        ), f"{name}: column documentation mismatch"
    allowed = set(assembly.tables)
    assert allowed == set(actual) - {"meta"}


def run_matrix(assembly, conn):
    meta = dict(conn.execute("SELECT * FROM meta ORDER BY key").fetchall())
    result = {
        "scalar_metrics": {},
        "unreachable": [],
        "base_dimension_counts": {},
        "grouped_metric_count": 0,
        "time_range_queries": 0,
    }
    bases = sorted({metric["base_table"] for metric in assembly.metrics.values()})
    for base in bases:
        baseline = conn.execute(f"SELECT COUNT(*) FROM {base}").fetchone()[0]
        for name, dim in assembly.dimensions.items():
            edges = assembly.dimension_edges(base, dim)
            if edges is None:
                result["unreachable"].append(f"{base} × {name}")
                print(f"不可达：{base} × {name}")
                continue
            count = conn.execute(
                "SELECT COUNT(*) FROM " + assembly.from_sql(base, edges)
            ).fetchone()[0]
            assert count == baseline, f"fanout or row loss: {base} × {name}"
            result["base_dimension_counts"][f"{base} × {name}"] = count
    for name, metric in assembly.metrics.items():
        value = conn.execute(assembly.sql(metric, meta)).fetchone()[0]
        assert value is not None and np.isfinite(
            value
        ), f"empty/non-finite metric {name}"
        result["scalar_metrics"][name] = value
        baseline = conn.execute(assembly.sql(metric, meta, count=True)).fetchone()[0]
        for range_name in assembly.ranges:
            conn.execute(assembly.sql(metric, meta, time_range=range_name)).fetchall()
            result["time_range_queries"] += 1
        for dim_name, dim in assembly.dimensions.items():
            if assembly.dimension_edges(metric["base_table"], dim) is None:
                continue  # 每个不可达 base/维度组合已明确打印并记入清单。
            rows = conn.execute(assembly.sql(metric, meta, dimension=dim)).fetchall()
            assert rows, f"no grouped result {name} × {dim_name}"
            assert (
                sum(row[2] for row in rows) == baseline
            ), f"grouped rows lost/fanned out {name} × {dim_name}"
            result["grouped_metric_count"] += 1
    return result


# 如果后续增加构造库注入比例断言，仅使用构造库统计容差：
# max(0.1*p, 3*sqrt(p*(1-p)/n))；n<50 仅报告，不断言。
# 原因是小样本抽样波动，真实库已按相对误差<10%验收。
# 本阶段验证的是指标口径与直接统计的一致性，不检验随机注入比例。
def semantic_regressions(assembly, conn, report, *, real):
    meta = dict(conn.execute("SELECT * FROM meta ORDER BY key").fetchall())

    def query(name):
        return conn.execute(assembly.sql(assembly.metrics[name], meta)).fetchone()[0]

    deals = conn.execute("SELECT * FROM deals ORDER BY deal_id").fetchdf()
    expected = deals.loc[deals.status.eq("completed")]
    count = conn.execute(
        "SELECT COUNT(*) FROM deals WHERE status='completed'"
    ).fetchone()[0]
    assert query("deal_count") == count
    np.testing.assert_allclose(
        query("avg_hammer_price"), expected.hammer_price.mean(), rtol=1e-12, atol=1e-9
    )
    np.testing.assert_allclose(
        query("median_hammer_price"), expected.hammer_price.median(), rtol=0, atol=0
    )
    np.testing.assert_allclose(
        query("avg_buyer_total"), expected.buyer_total.mean(), rtol=1e-12, atol=1e-9
    )
    np.testing.assert_allclose(
        query("fee_revenue"),
        (expected.buyer_fee + expected.seller_fee).sum(),
        rtol=1e-12,
        atol=1e-9,
    )
    lots = conn.execute("SELECT * FROM auction_lots ORDER BY lot_id").fetchdf()
    denominator = lots.status.isin(["sold", "post_sale", "no_sale"]).sum()
    numerator = lots.status.isin(["sold", "post_sale"]).sum()
    np.testing.assert_allclose(
        query("sell_through_rate"), numerator / denominator, rtol=0, atol=1e-12
    )
    assert query("lot_count") == lots.status.ne("withdrawn").sum()
    np.testing.assert_allclose(
        query("no_sale_rate"),
        lots.status.eq("no_sale").sum() / denominator,
        rtol=0,
        atol=1e-12,
    )
    np.testing.assert_allclose(
        query("cancel_rate"), deals.status.eq("cancelled").mean(), rtol=0, atol=1e-12
    )
    np.testing.assert_allclose(
        query("post_sale_share"),
        expected.deal_type.eq("post_sale").mean(),
        rtol=0,
        atol=1e-12,
    )
    mmr = expected.merge(
        lots[["lot_id", "mmr", "run_number"]], on="lot_id", validate="one_to_one"
    )
    np.testing.assert_allclose(query("avg_mmr"), mmr.mmr.mean(), rtol=1e-12, atol=1e-9)
    np.testing.assert_allclose(
        query("avg_runs_to_sell"), mmr.run_number.mean(), rtol=0, atol=1e-12
    )
    ratio = mmr.hammer_price / mmr.mmr.replace(0, np.nan)
    np.testing.assert_allclose(
        query("premium_rate"), ratio.mean() - 1, rtol=1e-12, atol=1e-9
    )
    inspections = conn.execute(
        "SELECT * FROM inspections ORDER BY inspection_id"
    ).fetchdf()
    grade = inspections.condition_grade.where(
        inspections.grade_scale.ne("50pt"), inspections.condition_grade / 10
    )
    np.testing.assert_allclose(query("avg_condition"), grade.mean(), rtol=0, atol=1e-9)
    np.testing.assert_allclose(
        query("avg_odometer"), inspections.odometer.mean(), rtol=1e-12, atol=1e-9
    )
    distinct = inspections.assign(vin=inspections.vin.str.lower()).drop_duplicates(
        ["vin", "inspected_at"]
    )
    assert query("inspection_count") == len(distinct) < len(inspections)
    difference = len(inspections) - len(distinct)
    assert difference == report["inspection_report"]["duplicate_uploads"]
    if real:
        assert difference == 3661
    return {
        "deal_count": count,
        "avg_hammer_price": query("avg_hammer_price"),
        "sell_through_numerator": int(numerator),
        "sell_through_denominator": int(denominator),
        "sell_through_rate": query("sell_through_rate"),
        "excluded_withdrawn": int(lots.status.eq("withdrawn").sum()),
        "excluded_pending": int(lots.status.eq("pending").sum()),
        "inspection_raw_rows": len(inspections),
        "inspection_count": len(distinct),
        "duplicate_difference": difference,
        "avg_condition": query("avg_condition"),
        "avg_odometer": query("avg_odometer"),
        "cancel_rate": query("cancel_rate"),
    }


@pytest.fixture(scope="module")
def small_semantic_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("semantic-small")
    source = make_v1(path / "v1.duckdb")
    output = path / "v2.duckdb"
    report = generate(source, output)
    return source, output, report


def test_small_sql_execution_and_no_fanout(small_semantic_db):
    _, output, report = small_semantic_db
    assembly = Assembler(*read_yaml())
    with duckdb.connect(str(output), read_only=True, config={"threads": 1}) as conn:
        check_column_coverage(assembly, conn)
        matrix = run_matrix(assembly, conn)
        semantic_regressions(assembly, conn, report, real=False)
    assert matrix["grouped_metric_count"] == 210
    assert len(matrix["base_dimension_counts"]) == 35
    assert len(matrix["unreachable"]) == 10


def test_legacy_grade_null_group_and_age_boundaries():
    assembly = Assembler(*read_yaml())
    with duckdb.connect(config={"threads": 1}) as conn:
        conn.execute(
            "CREATE TABLE inspections (inspection_id INTEGER, vin VARCHAR, inspected_at TIMESTAMP, condition_grade DOUBLE, grade_scale VARCHAR)"
        )
        conn.execute(
            "INSERT INTO inspections VALUES (1,'abc','2015-01-01',40,'50pt'),(2,'def','2015-01-01',NULL,'5pt')"
        )
        metric = assembly.metrics["avg_condition"]
        assert (
            conn.execute("SELECT " + metric["sql"] + " FROM inspections i").fetchone()[
                0
            ]
            == 4.0
        )
        assert conn.execute(
            "SELECT "
            + assembly.dimensions["grade_band"]["column"]
            + " FROM inspections i ORDER BY inspection_id"
        ).fetchall() == [(">=3.5",), ("无检测",)]
        conn.execute("CREATE TABLE vehicles (vin VARCHAR, year INTEGER)")
        conn.execute("CREATE TABLE auction_lots (vin VARCHAR, auction_date DATE)")
        ages = [0, 3, 4, 6, 7, 10, 11]
        conn.executemany(
            "INSERT INTO vehicles VALUES (?,?)",
            [(str(age), 2015 - age) for age in ages],
        )
        conn.executemany(
            "INSERT INTO auction_lots VALUES (?,?)",
            [(str(age), "2015-01-01") for age in ages],
        )
        result = conn.execute(
            "SELECT "
            + assembly.dimensions["car_age_bucket"]["column"]
            + " FROM auction_lots l JOIN vehicles v ON l.vin=v.vin ORDER BY 2015-v.year"
        ).fetchall()
        assert result == [
            (x,) for x in ["0-3", "0-3", "4-6", "4-6", "7-10", "7-10", "11+"]
        ]


def test_time_bounds_and_dimension_reachability():
    assembly = Assembler(*read_yaml())
    meta = {
        "data_max_date": "2015-07-21",
        "time_fields": json.dumps({"inspected_at": {"min": "2013-12-22"}}),
    }
    assert assembly.bounds("all", meta, "inspected_at") == (
        pd.Timestamp("2013-12-22"),
        pd.Timestamp("2015-07-21"),
    )
    assert assembly.bounds("last_90_days", meta, "inspected_at")[0] == pd.Timestamp(
        "2015-04-23"
    )
    assert assembly.bounds("last_quarter", meta, "inspected_at") == (
        pd.Timestamp("2015-04-01"),
        pd.Timestamp("2015-06-30"),
    )
    assert (
        assembly.dimension_edges("inspections", assembly.dimensions["region"]) is None
    )
    assert (
        assembly.dimension_edges("inspections", assembly.dimensions["car_age_bucket"])
        is None
    )
    assert assembly.dimension_edges("inspections", assembly.dimensions["make"]) == [
        "inspection_vehicle"
    ]
    assert assembly.dimension_edges("deals", assembly.dimensions["make_tier"]) == [
        "deal_lot",
        "lot_vehicle",
        "vehicle_make",
    ]


@pytest.mark.integration
def test_real_semantic_execution_regressions_and_no_fanout(real_v1, tmp_path):
    before = file_hash(real_v1)
    output = tmp_path / "v2.duckdb"
    report = generate(real_v1, output)
    assembly = Assembler(*read_yaml())
    with duckdb.connect(str(output), read_only=True, config={"threads": 1}) as conn:
        check_column_coverage(assembly, conn)
        matrix = run_matrix(assembly, conn)
        matrix["regressions"] = semantic_regressions(assembly, conn, report, real=True)
    assert len(matrix["unreachable"]) == 10
    assert len(matrix["base_dimension_counts"]) == 35
    assert matrix["grouped_metric_count"] == 210 and matrix["time_range_queries"] == 80
    assert file_hash(real_v1) == before
    matrix["v1_sha256_before"] = before
    matrix["v1_sha256_after"] = file_hash(real_v1)
    # 将机器可读验收结果打印到测试日志，不向主仓库或非临时数据目录写入。
    print("SEMANTIC_RESULT " + json.dumps(matrix, ensure_ascii=False, sort_keys=True))
