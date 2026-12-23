"""构造与真实 v1 相同类型和约束的小库；无需原始数据即可跑单元测试。"""

from datetime import date, timedelta
import json
from pathlib import Path
import sys

import duckdb
import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data.v2.config import load_params, load_rules
from data.v2.database import TABLE_KEYS
from data.v2.deals import fees
from data.v2.foundation import table_hash


# 与真实库 DESCRIBE 独立对照；不调用 v1 构建器，也不修改已有夹具。
SOURCE_DDL = {
    "sales": """sale_id INTEGER PRIMARY KEY, vin VARCHAR, year INTEGER, car_age INTEGER,
        make VARCHAR, model VARCHAR, trim VARCHAR, body_raw VARCHAR, body_type VARCHAR,
        transmission VARCHAR, state VARCHAR, condition DOUBLE, condition_raw DOUBLE,
        odometer DOUBLE, color VARCHAR, interior VARCHAR, seller_id INTEGER, mmr DOUBLE,
        selling_price DOUBLE, sale_date DATE""",
    "makes": "make VARCHAR PRIMARY KEY, make_cn VARCHAR, make_tier VARCHAR, origin VARCHAR",
    "sellers": "seller_id INTEGER PRIMARY KEY, seller_name VARCHAR, seller_key VARCHAR, seller_type VARCHAR, deal_count INTEGER",
    "regions": "state VARCHAR PRIMARY KEY, state_cn VARCHAR, region VARCHAR, region_cn VARCHAR, country VARCHAR",
    "body_types": "body_type VARCHAR PRIMARY KEY, body_type_cn VARCHAR",
    "meta": "key VARCHAR PRIMARY KEY, value VARCHAR",
}
SPARSE_PERIODS = [
    {"start": "2014-01-01", "end": "2014-12-14"},
    {"start": "2015-03-16", "end": "2015-05-17"},
    {"start": "2015-06-22", "end": "2015-07-21"},
]


def make_v1(path):
    rows = []
    for index in range(420):
        sale_id = index + 1
        sold = date(2014, 12, 15) + timedelta(days=index % 180)
        vin = f"{sale_id:017d}"
        if index < 5:
            vin = "00000000000000001"
            sold = date(2015, 1, 1) + timedelta(days=[0, 0, 3, 20, 80][index])
        elif index == 5:
            sold = date(2014, 1, 1)
        elif index == 6:
            sold = date(2015, 7, 21)
        elif index == 7:
            sold = date(2015, 7, 19)
        grade = float(10 + index % 41)
        miles = float(5000 + index * 300)
        make, body = "brand_a", "Sedan"
        if index == 8:
            grade, miles, make, body = None, None, None, None
        price = 1.0 if index == 9 else float(5000 + index * 25)
        mmr = 0.0 if index == 10 else float(6000 + index * 25)
        # 同 VIN 非空众数冲突以及一次真实里程回退。
        model = "model_a" if index != 1 else "model_b"
        trim = "base" if index not in (0, 2) else "alternate"
        if index == 1:
            miles = 4000.0
        rows.append(
            (
                sale_id,
                vin,
                2010,
                sold.year - 2010,
                make,
                model,
                trim,
                body,
                body,
                "automatic",
                "ca" if index % 2 else "fl",
                grade,
                grade,
                miles,
                "white",
                "black",
                index % 6 + 1,
                mmr,
                price,
                sold,
            )
        )
    # 仅追加边界行，原有 420 行保持不变。并列赢家故意不是字典序最小值。
    additions = [
        (421, "00000000000000421", 0, "z_first"),
        (422, "00000000000000421", 10, "a_later"),
        (423, "00000000000000421", 20, "a_later"),
        (424, "00000000000000421", 30, "z_first"),
        (425, "00000000000000425", 0, "base"),
        (426, "00000000000000425", 7, "base"),
        (427, "00000000000000427", 0, "base"),
        (428, "00000000000000427", 8, "base"),
        (429, "00000000000000429", 60, "base"),
        (430, "00000000000000429", 0, "base"),
    ]
    for sale_id, vin, offset, trim in additions:
        sold = date(2015, 2, 1) + timedelta(days=offset)
        rows.append(
            (
                sale_id,
                vin,
                2010,
                sold.year - 2010,
                "brand_a",
                "model_a",
                trim,
                "Sedan",
                "Sedan",
                "automatic",
                "ca",
                35.0,
                35.0,
                50000.0 + offset,
                "white",
                "black",
                1,
                10000.0,
                9500.0,
                sold,
            )
        )
    with duckdb.connect(str(path), config={"threads": 1}) as conn:
        for name in sorted(SOURCE_DDL):
            conn.execute(f"CREATE TABLE {name} ({SOURCE_DDL[name]})")
        conn.executemany(
            "INSERT INTO sales VALUES (" + ",".join(["?"] * 20) + ")", rows
        )
        conn.execute(
            "INSERT INTO makes VALUES ('brand_a', '品牌甲', 'mass', 'domestic')"
        )
        conn.execute("INSERT INTO body_types VALUES ('Sedan', '轿车')")
        conn.execute(
            "INSERT INTO regions VALUES ('ca', '加州', 'west', '西部', 'us'), ('fl', '佛州', 'south', '南部', 'us')"
        )
        types = ["dealer", "finance", "fleet", "manufacturer", "other", "rental"]
        conn.executemany(
            "INSERT INTO sellers VALUES (?, ?, ?, ?, ?)",
            [
                (i + 1, f"seller_{i}", f"seller_{i}", kind, 70)
                for i, kind in enumerate(types)
            ],
        )
        meta = {
            "data_min_date": "2014-01-01",
            "data_max_date": "2015-07-21",
            "row_count": str(len(rows)),
            "source_file": "constructed.csv",
            "sparse_periods": json.dumps(SPARSE_PERIODS),
        }
        conn.executemany("INSERT INTO meta VALUES (?, ?)", sorted(meta.items()))
    path.chmod(0o444)
    return path


@pytest.fixture
def small_v1(tmp_path):
    return make_v1(tmp_path / "v1.duckdb")


@pytest.fixture
def real_v1():
    path = ROOT / "data/car_sales.duckdb"
    if not path.is_file():
        pytest.skip("真实 v1 库不存在")
    return path


def assert_proportion(item, *, real):
    probability, sample_count = item["expected_probability"], item["total"]
    if not sample_count:
        return
    if real:
        assert item["relative_error"] < 0.1
    elif sample_count >= 50:
        # 小样本抽样波动：仅构造库使用下式，真实库已严格达标。
        # n<50 只报告、不作比例断言；固定种子不为测试改动。
        tolerance = max(
            0.1 * probability,
            3 * np.sqrt(probability * (1 - probability) / sample_count),
        )
        assert abs(item["actual"] - probability) <= tolerance


def _read_verified_database(source_path, output, report):
    with duckdb.connect(
        str(source_path), read_only=True, config={"threads": 1}
    ) as source:
        sales = source.execute(
            "SELECT * FROM sales ORDER BY vin,sale_date,sale_id"
        ).fetchdf()
        source_meta = dict(source.execute("SELECT * FROM meta ORDER BY key").fetchall())
    with duckdb.connect(str(output), read_only=True, config={"threads": 1}) as conn:
        names = conn.execute("SHOW TABLES").fetchall()
        assert names == [(name,) for name in sorted([*TABLE_KEYS, "meta"])]
        frames = {
            name: conn.execute(f"SELECT * FROM {name} ORDER BY {key}").fetchdf()
            for name, key in sorted(TABLE_KEYS.items())
        }
        meta = dict(conn.execute("SELECT * FROM meta ORDER BY key").fetchall())
        for name, key in TABLE_KEYS.items():
            assert frames[name][key].is_unique and frames[name][key].notna().all()
            assert table_hash(frames[name], key) == report["table_hashes"][name]
        constraints = conn.execute(
            "SELECT constraint_type,constraint_column_names FROM duckdb_constraints() WHERE table_name='deals'"
        ).fetchall()
        assert ("UNIQUE", ["lot_id"]) in constraints
    return sales, source_meta, frames, meta


def _verify_source_bridge(sales, frames):
    lots, inspections, deals = [
        frames[name] for name in ["auction_lots", "inspections", "deals"]
    ]
    readings = inspections.odometer.dropna()
    np.testing.assert_array_equal(readings, np.floor(readings))
    pd.testing.assert_series_equal(
        inspections.inspected_at, inspections.inspected_at.dt.floor("s")
    )
    source_sales = sales.set_index("sale_id")
    bridge = deals.merge(
        lots, on="lot_id", validate="one_to_one", suffixes=("_deal", "_lot")
    ).sort_values("deal_id")
    assert bridge.deal_id.tolist() == sorted(source_sales.index.tolist())
    for column, original in [
        ("hammer_price", "selling_price"),
        ("vin", "vin"),
        ("auction_date", "sale_date"),
        ("seller_id", "seller_id"),
        ("state", "state"),
        ("mmr", "mmr"),
    ]:
        pd.testing.assert_series_equal(
            bridge[column].reset_index(drop=True),
            bridge.deal_id.map(source_sales[original]).reset_index(drop=True),
            check_names=False,
            check_dtype=False,
        )
    observed = bridge.merge(
        inspections,
        on="inspection_id",
        how="left",
        validate="many_to_one",
        suffixes=("", "_inspection"),
    )
    present = observed.inspection_id.notna()
    np.testing.assert_allclose(
        observed.loc[present, "odometer"],
        observed.loc[present, "deal_id"].map(source_sales.odometer),
        equal_nan=True,
        atol=1e-9,
        rtol=0,
    )
    condition = np.where(
        observed.grade_scale.eq("50pt"),
        observed.condition_grade,
        observed.condition_grade * 10,
    )
    np.testing.assert_allclose(
        condition[present],
        observed.loc[present, "deal_id"].map(source_sales["condition"]),
        equal_nan=True,
        atol=1e-9,
        rtol=0,
    )
    assert observed.loc[present, "inspection_id"].is_unique
    return bridge


def _verify_time_and_status(bridge, frames, source_meta):
    inspections, deals = frames["inspections"], frames["deals"]
    maximum_date = pd.Timestamp(source_meta["data_max_date"])
    assert (
        bridge.deal_date.ge(bridge.auction_date).all()
        and bridge.deal_date.le(maximum_date).all()
    )
    days = (bridge.deal_date - bridge.auction_date).dt.days
    assert days.loc[bridge.deal_type.eq("hammer")].eq(0).all()
    assert days.loc[bridge.deal_type.eq("post_sale")].isin([1, 2, 3]).all()
    cancelled = deals.status.eq("cancelled")
    assert (deals.cancel_date.notna() == cancelled).all()
    assert (
        deals.loc[cancelled, "cancel_date"].gt(deals.loc[cancelled, "deal_date"]).all()
    )
    assert deals.loc[cancelled, "cancel_date"].le(maximum_date).all()
    assert (bridge.deal_type.eq("hammer") == bridge.status_lot.eq("sold")).all()
    assert set(deals.status) <= {"completed", "cancelled"}
    assert set(inspections.grade_scale) <= {"5pt", "50pt"}
    assert (
        inspections.grade_scale.eq("50pt") == inspections.report_version.eq("legacy")
    ).all()


def _verify_money_and_foreign_keys(frames):
    lots, inspections, deals, vehicles = [
        frames[name] for name in ["auction_lots", "inspections", "deals", "vehicles"]
    ]
    np.testing.assert_allclose(
        deals.buyer_total, deals.hammer_price + deals.buyer_fee, atol=1e-9, rtol=0
    )
    buyer, seller = fees(deals.hammer_price, load_params(), load_rules())
    np.testing.assert_array_equal(deals.buyer_fee, buyer)
    np.testing.assert_array_equal(deals.seller_fee, seller)
    assert deals[["buyer_fee", "seller_fee"]].ge(0).all().all()
    assert deals.buyer_id.between(1, load_params().buyer_pool_size).all()
    for frame, column, parent, key in [
        (deals, "lot_id", lots, "lot_id"),
        (lots, "vin", vehicles, "vin"),
        (lots, "inspection_id", inspections, "inspection_id"),
        (lots, "seller_id", frames["sellers"], "seller_id"),
        (lots, "state", frames["regions"], "state"),
        (vehicles, "make", frames["makes"], "make"),
        (vehicles, "body_type", frames["body_types"], "body_type"),
    ]:
        assert frame[column].dropna().isin(parent[key]).all()
    assert inspections.vin.str.lower().isin(vehicles.vin).all()
    used = lots.loc[lots.inspection_id.notna()].merge(
        inspections, on="inspection_id", validate="many_to_one", suffixes=("", "_i")
    )
    assert used.inspected_at.dt.normalize().le(used.auction_date).all()


def _verify_uploads_and_scales(frames, audits):
    lots, inspections = frames["auction_lots"], frames["inspections"]
    pairs = pd.read_csv(audits / "duplicate_inspections.csv")
    indexed = inspections.set_index("inspection_id")
    original_uploads = indexed.loc[pairs.original_inspection_id].reset_index(drop=True)
    duplicate_uploads = indexed.loc[pairs.duplicate_inspection_id].reset_index(
        drop=True
    )
    pd.testing.assert_frame_equal(original_uploads, duplicate_uploads)
    assert not pairs.duplicate_inspection_id.isin(lots.inspection_id.dropna()).any()
    originals = pd.read_csv(
        audits / "original_inspections.csv", parse_dates=["first_auction"]
    )
    legacy = originals.merge(inspections, on="inspection_id").loc[
        lambda row: row.report_version.eq("legacy")
    ]
    assert legacy.first_auction.lt(pd.Timestamp(load_params().legacy_cutoff)).all()
    assert legacy.vin.eq(legacy.vin.str.upper()).all()
    return originals


def _verify_metadata_and_proportions(sales, source_meta, frames, meta, report, *, real):
    deals = frames["deals"]
    cancelled = deals.status.eq("cancelled")
    for key in ["data_min_date", "data_max_date", "sparse_periods", "source_file"]:
        assert meta[key] == source_meta[key]
    assert meta["dataset"] == "v2" and int(meta["v1_row_count"]) == len(sales)
    assert meta["generator_version"] == "2.0.0"
    times = json.loads(meta["time_fields"])
    for field, name in [
        ("auction_date", "auction_lots"),
        ("deal_date", "deals"),
        ("inspected_at", "inspections"),
    ]:
        assert pd.Timestamp(times[field]["min"]) == frames[name][field].min()
        assert pd.Timestamp(times[field]["max"]) == frames[name][field].max()
        assert times[field]["sparse_periods"] == (
            [] if field == "inspected_at" else json.loads(source_meta["sparse_periods"])
        )
    for key, item in report["inspection_report"]["proportions"].items():
        assert_proportion(item, real=real)
    expected = report["deal_report"]["cancel_expected_count"] / len(deals)
    assert_proportion(
        {
            "expected_probability": expected,
            "total": len(deals),
            "actual": cancelled.mean(),
            "relative_error": abs(cancelled.mean() / expected - 1),
        },
        real=real,
    )
    if real:
        assert 0.01 <= cancelled.mean() <= 0.025
        assert report["dirty_data"]["E11"] == 2547
        assert report["inspection_report"]["v1_original_adjacent_regressions"] == 183
        assert report["inspection_report"]["v1_nonnull_regressions"] == 184


def _verify_mileage_and_inspection_order(sales, frames, report, audits, originals):
    lots, inspections = frames["auction_lots"], frames["inspections"]
    source_sales = sales.set_index("sale_id")
    # 独立从非空 v1 读数和使用检测的上拍重建回退映射，不信任生成器 origin 标签。
    known = sales.loc[sales.odometer.notna()].copy()
    known["prior_id"] = known.groupby("vin").sale_id.shift()
    known["prior_reading"] = known.groupby("vin").odometer.shift()
    reversals = known.loc[known.odometer.lt(known.prior_reading)].set_index("sale_id")
    audit = pd.read_csv(audits / "lot_provenance.csv")
    timeline = lots.merge(audit, on="lot_id").merge(
        inspections[["inspection_id", "odometer"]], on="inspection_id", how="left"
    )
    order = sales[["vin", "sale_id"]].copy()
    order["position"] = order.groupby("vin").cumcount()
    positions = order.set_index("sale_id").position
    timeline["position"] = timeline.source_sale_id.map(positions)
    timeline = timeline.sort_values(["vin", "auction_date", "position", "lot_id"])
    timeline["auction_order"] = timeline.groupby("vin", sort=True).cumcount()
    timeline["previous_auction"] = timeline.groupby(
        "vin", sort=True
    ).auction_date.shift()
    first_reports = timeline.loc[timeline.inspection_id.notna()].drop_duplicates(
        "inspection_id"
    )
    first_reports = first_reports.merge(
        inspections[["inspection_id", "inspected_at"]],
        on="inspection_id",
        validate="one_to_one",
    )
    assert (
        first_reports.inspected_at.dt.normalize().le(first_reports.auction_date).all()
    )
    lower = first_reports.previous_auction.notna()
    assert (
        first_reports.loc[lower, "inspected_at"]
        .dt.normalize()
        .ge(first_reports.loc[lower, "previous_auction"])
        .all()
    )
    assert not first_reports.duplicated(["vin", "inspected_at"]).any()
    prior_time = first_reports.groupby("vin", sort=True).inspected_at.shift()
    assert (
        first_reports.loc[prior_time.notna(), "inspected_at"]
        .gt(prior_time.dropna())
        .all()
    )
    valid = timeline.loc[timeline.odometer.notna()].copy()
    valid["prior_reading"] = valid.groupby("vin").odometer.shift()
    valid["prior_lot"] = valid.groupby("vin").lot_id.shift()
    valid["prior_position"] = valid.groupby("vin").position.shift()
    decreasing = valid.loc[valid.odometer.lt(valid.prior_reading)]
    events = json.loads((audits / "inspection_mileage_events.json").read_text(encoding="utf-8"))
    assert {
        (int(row.prior_lot), int(row.lot_id)) for row in decreasing.itertuples()
    } == {(event["previous_lot_id"], event["lot_id"]) for event in events}
    assert not decreasing.synthetic.any()
    lookup = decreasing.set_index("lot_id")
    for event in events:
        row = lookup.loc[event["lot_id"]]
        assert event["v1_regression_sale_ids"]
        for sale_id in event["v1_regression_sale_ids"]:
            regression = reversals.loc[sale_id]
            assert regression.vin == row.vin
            assert row.prior_position <= positions.loc[sale_id] <= row.position
            assert row.prior_reading <= regression.prior_reading
            assert row.odometer >= regression.odometer
    assert report["inspection_report"]["generated_inspection_regressions"] == 0
    assert report["inspection_report"]["injected_odometer_regressions"] == 0
    # 独立报告去重后按完整检测时间排序，下降事件必须与上拍顺序完全相同。
    chronological = (
        first_reports.loc[first_reports.odometer.notna()]
        .sort_values(["vin", "inspected_at", "auction_order"], kind="stable")
        .copy()
    )
    chronological["prior_reading"] = chronological.groupby(
        "vin", sort=True
    ).odometer.shift()
    chronological["prior_lot"] = chronological.groupby("vin", sort=True).lot_id.shift()
    time_decreases = chronological.loc[
        chronological.odometer.lt(chronological.prior_reading)
    ]
    assert {
        (int(row.prior_lot), int(row.lot_id)) for row in time_decreases.itertuples()
    } == {(event["previous_lot_id"], event["lot_id"]) for event in events}
    originals_with_times = originals.merge(
        inspections[["inspection_id", "inspected_at"]],
        on="inspection_id",
        validate="one_to_one",
    )
    dates_changed = originals_with_times.date_clamped.sum()
    seconds_changed = originals_with_times.seconds_adjusted.sum()
    assert dates_changed == report["inspection_report"]["inspection_dates_clamped"]
    assert seconds_changed == report["inspection_report"]["inspection_times_adjusted"]
    # 合成车锚点仅在有检测时检查，不强行补报告。
    synthetic = timeline.loc[timeline.synthetic & timeline.status.ne("withdrawn")]
    anchors = synthetic.sort_values(["vin", "auction_date"]).groupby("vin").tail(1)
    anchors = anchors.loc[anchors.inspection_id.notna()]
    np.testing.assert_allclose(
        anchors.odometer,
        anchors.source_sale_id.map(source_sales.odometer),
        equal_nan=True,
        rtol=0,
        atol=0,
    )
    assert (
        not valid.loc[valid.synthetic, "odometer"]
        .lt(valid.loc[valid.synthetic, "prior_reading"])
        .any()
    )
    grades = inspections.condition_grade.where(
        inspections.grade_scale.eq("5pt"), inspections.condition_grade / 10
    )
    assert grades.dropna().between(1, 5).all()
    return len(events)


def verify_database(source_path, output, report, audits, *, real):
    """独立校验真实桥接、业务约束、上传表示、元数据及两种里程时序。"""
    sales, source_meta, frames, meta = _read_verified_database(
        source_path, output, report
    )
    bridge = _verify_source_bridge(sales, frames)
    _verify_time_and_status(bridge, frames, source_meta)
    _verify_money_and_foreign_keys(frames)
    originals = _verify_uploads_and_scales(frames, audits)
    _verify_metadata_and_proportions(
        sales, source_meta, frames, meta, report, real=real
    )
    return _verify_mileage_and_inspection_order(
        sales, frames, report, audits, originals
    )
