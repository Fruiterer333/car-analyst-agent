"""车辆和上拍规则的独立断言，包含真实库集成验收。"""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data.v2 import lots as module
from data.v2.config import Params, load_params
from v2_support import make_v1, small_v1, real_v1
from data.v2.foundation import read_source, table_hash, file_hash, random_streams
from data.v2.lots import ATTRIBUTES, LOT_COLUMNS, build_lots, real_vehicles, write_audit
from data.v2.lots import no_sale_probabilities


def test_partial_missing_grade_uses_input_median():
    params = load_params()
    sales = pd.DataFrame(
        {
            "condition": [10.0, 20.0, np.nan],
            "mmr": [100.0] * 3,
            "selling_price": [100.0] * 3,
            "seller_id": [1] * 3,
        }
    )
    before = sales.copy(deep=True)
    sellers = pd.DataFrame({"seller_id": [1], "seller_type": ["other"]})
    probability, _, report = no_sale_probabilities(sales, sellers, params)
    assert report["condition_grade_median"] == 1.5
    assert report["condition_grade_probability_fallback"] == 1.5
    assert report["condition_missing_rows"] == 1
    assert probability[2] == params.no_sale_base + params.no_sale_grade_slope * (
        3 - 1.5
    )
    pd.testing.assert_frame_equal(sales, before)


def test_all_missing_grade_uses_reference():
    params = load_params()
    sales = pd.DataFrame(
        {
            "condition": [np.nan, np.nan],
            "mmr": [100.0] * 2,
            "selling_price": [100.0] * 2,
            "seller_id": [1] * 2,
        }
    )
    before = sales.copy(deep=True)
    sellers = pd.DataFrame({"seller_id": [1], "seller_type": ["other"]})
    probability, _, report = no_sale_probabilities(sales, sellers, params)
    assert report["condition_grade_median"] is None
    assert report["condition_grade_probability_fallback"] == 3.0
    assert report["condition_missing_rows"] == 2
    np.testing.assert_array_equal(probability, [params.no_sale_base] * 2)
    pd.testing.assert_frame_equal(sales, before)


def check_result(tables, result, *, quantities=True):
    """用输入重新建立日期边界、桥接和属性期望，不信任生成器审计统计。"""
    p = load_params()
    s = (
        tables["sales"]
        .sort_values(["vin", "sale_date", "sale_id"])
        .reset_index(drop=True)
    )
    l, v, audit = result.auction_lots, result.vehicles, result.provenance
    joined = l.merge(audit, on="lot_id", validate="one_to_one")
    completed = joined.loc[joined.status.isin(["sold", "post_sale"])].sort_values(
        "sale_id"
    )
    original = s.sort_values("sale_id")
    assert completed.sale_id.tolist() == original.sale_id.tolist()
    for left, right in [
        ("vin", "vin"),
        ("auction_date", "sale_date"),
        ("seller_id", "seller_id"),
        ("state", "state"),
        ("mmr", "mmr"),
    ]:
        pd.testing.assert_series_equal(
            completed[left].reset_index(drop=True),
            original[right].reset_index(drop=True),
            check_names=False,
            check_dtype=False,
        )
    assert list(l.columns) == list(LOT_COLUMNS)
    assert l.inspection_id.isna().all()
    assert l.lot_id.tolist() == list(range(1, len(l) + 1))
    assert v.vin.is_unique and v.vin.notna().all()
    assert v.vin.tolist() == sorted(v.vin.tolist())
    assert (
        joined.sort_values(
            ["auction_date", "vin", "run_number", "source_sequence"]
        ).lot_id.tolist()
        == l.lot_id.tolist()
    )
    t = pd.Timestamp(tables["meta"].set_index("key").loc["data_max_date", "value"])
    first = pd.Timestamp(tables["meta"].set_index("key").loc["data_min_date", "value"])
    assert l.auction_date.between(first, t).all()
    assert (
        l.loc[l.status.eq("post_sale"), "auction_date"]
        .le(t - pd.Timedelta(days=p.post_sale_window_days))
        .all()
    )
    duplicate_ids = s.loc[s.duplicated(["vin", "sale_date"], keep=False), "sale_id"]
    assert (
        completed.loc[completed.sale_id.isin(duplicate_ids), "run_number"].eq(1).all()
    )
    same_day = completed.loc[completed.sale_id.isin(duplicate_ids)].sort_values(
        "lot_id"
    )
    assert (
        same_day.sale_id.tolist()
        == same_day.sort_values(["auction_date", "vin", "sale_id"]).sale_id.tolist()
    )
    expected = s[["sale_id", "sale_date"]].copy()
    expected["expected_boundary"] = s.groupby("vin", sort=True).sale_date.shift()
    history = joined.loc[~joined.synthetic].merge(
        expected, on="sale_id", validate="many_to_one"
    )
    pd.testing.assert_series_equal(
        history.boundary,
        history.expected_boundary,
        check_names=False,
        check_dtype=False,
    )
    pre = history.loc[~history.status.isin(["sold", "post_sale"])]
    violations = (
        ~(pre.auction_date < pre.sale_date)
        | (pre.expected_boundary.notna() & (pre.auction_date <= pre.expected_boundary))
    ).sum()
    assert violations == 0
    calendar = pd.MultiIndex.from_frame(s[["state", "sale_date"]].drop_duplicates())
    assert pd.MultiIndex.from_frame(l[["state", "auction_date"]]).isin(calendar).all()
    ordered = history.sort_values(["sale_id", "auction_date", "lot_id"])
    expected_runs = ordered.groupby("sale_id", sort=True).cumcount() + 1
    np.testing.assert_array_equal(ordered.run_number, expected_runs)
    lengths = history.groupby("sale_id", sort=True).size()
    np.testing.assert_array_equal(completed.run_number, completed.sale_id.map(lengths))
    assert l.bid_count.ge(0).all() and pd.api.types.is_integer_dtype(l.bid_count)
    has_bid = l.high_bid.notna()
    assert (l.loc[has_bid, "start_price"] <= l.loc[has_bid, "high_bid"]).all()
    sold = l.loc[l.status.eq("sold")]
    assert (
        sold.reserve_price.dropna() <= sold.loc[sold.reserve_price.notna(), "high_bid"]
    ).all()
    sold_bridge = completed.loc[completed.status.eq("sold")]
    np.testing.assert_array_equal(
        sold_bridge.high_bid,
        sold_bridge.sale_id.map(original.set_index("sale_id").selling_price),
    )
    for status in ["post_sale", "no_sale", "pending"]:
        subset = l.loc[l.status.eq(status) & l.high_bid.notna()]
        assert (subset.high_bid < subset.reserve_price).all()
    assert (
        l.loc[
            l.status.eq("withdrawn"),
            ["mmr", "reserve_price", "start_price", "high_bid"],
        ]
        .isna()
        .all()
        .all()
    )
    assert l.loc[l.status.eq("withdrawn"), "bid_count"].eq(0).all()
    assert (
        l.loc[l.status.eq("pending"), ["reserve_price", "high_bid", "bid_count"]]
        .notna()
        .all()
        .all()
    )
    assert set(l.status) <= {"sold", "post_sale", "no_sale", "withdrawn", "pending"}
    synthetic = result.synthetic_vins.vin
    assert not synthetic.isin(s.vin).any()
    assert synthetic.is_unique
    assert synthetic.str.fullmatch("[0-9a-hj-npr-z]{17}").all()
    # 独立 VIN 校验：按标准分组映射，不使用生成器的映射或函数。
    mapping = {str(i): i for i in range(10)}
    for letters in ["abcdefgh", "jklmn", "pr", "stuvwxyz"]:
        start = {"abcdefgh": 1, "jklmn": 1, "pr": 7, "stuvwxyz": 2}[letters]
        for offset, letter in enumerate(letters):
            mapping[letter] = 9 if letter == "r" else start + offset
    for vin in synthetic:
        value = (
            sum(
                mapping[c] * w
                for c, w in zip(
                    vin, [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]
                )
            )
            % 11
        )
        assert vin[8] == ("x" if value == 10 else str(value))
    unsold = joined.loc[joined.synthetic].sort_values(["vin", "auction_date"])
    assert unsold.status.isin(["no_sale", "withdrawn", "pending"]).all()
    assert unsold.sale_id.isna().all()
    gaps = unsold.groupby("vin", sort=True).auction_date.diff().dt.days.dropna()
    assert gaps.ge(p.unsold_min_gap_days).all()
    assert unsold.groupby("vin").size().between(*p.unsold_lot_count_range).all()
    assert unsold.groupby("vin").run_number.min().eq(1).all()
    assert abs(len(synthetic) / len(v) - p.final_unsold_vehicle_ratio) <= 1 / len(v)
    assert len(v) - len(synthetic) == s.vin.nunique()
    for frame, column, parent, key in [
        (l, "vin", v, "vin"),
        (l, "seller_id", tables["sellers"], "seller_id"),
        (l, "state", tables["regions"], "state"),
        (v, "make", tables["makes"], "make"),
        (v, "body_type", tables["body_types"], "body_type"),
    ]:
        assert frame[column].dropna().isin(parent[key]).all()
    pd.testing.assert_series_equal(
        v.set_index("vin").first_seen_date,
        l.groupby("vin", sort=True).auction_date.min(),
        check_names=False,
        check_dtype=False,
    )
    if quantities:
        post_share = completed.status.eq("post_sale").mean()
        assert (
            p.trust_intervals.post_sale_share[0]
            <= post_share
            <= p.trust_intervals.post_sale_share[1]
        )
        assert (
            p.trust_intervals.avg_runs_to_sell[0]
            <= completed.run_number.mean()
            <= p.trust_intervals.avg_runs_to_sell[1]
        )
        pre_per_vehicle = len(pre.loc[pre.status.eq("no_sale")]) / s.vin.nunique()
        assert 0.25 <= pre_per_vehicle <= 0.5
        assert abs(sold.reserve_price.isna().mean() / p.no_reserve_share - 1) < 0.1
    return {
        "boundary_violations": int(violations),
        "avg_runs_to_sell": float(completed.run_number.mean()),
        "pre_no_sale_per_real_vehicle": float(
            len(pre.loc[pre.status.eq("no_sale")]) / s.vin.nunique()
        ),
        "post_sale_share": float(completed.status.eq("post_sale").mean()),
        "no_reserve_sold_share": float(sold.reserve_price.isna().mean()),
    }


def check_attributes(tables, result):
    s = tables["sales"].sort_values("sale_id")
    expected = s.drop_duplicates("vin").set_index("vin")[list(ATTRIBUTES)].copy()
    repeated = s.loc[s.vin.duplicated(keep=False)]
    conflicts = set()
    replacements = []
    for vin, group in repeated.groupby("vin", sort=True):
        row = {"vin": vin}
        for column in ATTRIBUTES:
            values = group[column].dropna()
            if values.nunique() > 1:
                conflicts.add(vin)
            if values.empty:
                row[column] = None
            else:
                counts = values.value_counts()
                # 原 group 按 sale_id 排好，取最高频值第一次出现的位置。
                row[column] = values.loc[
                    values.isin(counts.index[counts == counts.max()])
                ].iloc[0]
        replacements.append(row)
    if replacements:
        corrected = pd.DataFrame(replacements).set_index("vin")
        expected = pd.concat(
            [expected.loc[~expected.index.isin(corrected.index)], corrected]
        )
    actual = result.vehicles.set_index("vin").loc[expected.index, list(ATTRIBUTES)]
    pd.testing.assert_frame_equal(actual, expected, check_dtype=False)
    assert len(conflicts) == result.report["attribute_conflict_vins"]


@pytest.fixture(scope="module")
def small_result(tmp_path_factory):
    path = make_v1(tmp_path_factory.mktemp("lots-small") / "v1.duckdb")
    tables, _ = read_source(path)
    return tables, build_lots(tables)


def test_small_acceptance(small_result):
    tables, result = small_result
    check_result(tables, result)
    check_attributes(tables, result)
    assert (
        result.vehicles.set_index("vin").loc["00000000000000421", "trim"] == "z_first"
    )


def test_reversed_sale_id_boundary_and_same_day(small_result):
    tables, _ = small_result
    params = Params.model_validate(
        {**load_params().model_dump(), "no_sale_base": 1.0, "no_sale_cap": 1.0}
    )
    result = build_lots(tables, params)
    audit = result.auction_lots.merge(result.provenance, on="lot_id")
    pair = audit.loc[audit.vin.eq("00000000000000429")]
    completed = pair.loc[pair.status.isin(["sold", "post_sale"])].sort_values(
        "auction_date"
    )
    assert completed.sale_id.tolist() == [430, 429]
    assert completed.iloc[0].boundary is pd.NaT or pd.isna(completed.iloc[0].boundary)
    assert completed.iloc[1].boundary == completed.iloc[0].auction_date
    chain = pair.loc[pair.status.isin(["no_sale", "withdrawn"])]
    assert len(chain.loc[chain.sale_id.eq(429)]) > 0
    check_result(tables, result, quantities=False)


def test_seed_and_input_order_determinism(small_result):
    tables, result = small_result
    again = build_lots(tables)
    assert again.report["table_hashes"] == result.report["table_hashes"]
    shuffled = {
        name: frame.iloc[::-1].reset_index(drop=True) for name, frame in tables.items()
    }
    assert build_lots(shuffled).report["table_hashes"] == result.report["table_hashes"]
    changed = build_lots(tables, load_params(seed=20261204))
    assert (
        changed.report["table_hashes"]["vehicles"]
        != result.report["table_hashes"]["vehicles"]
    )
    assert (
        changed.report["table_hashes"]["auction_lots"]
        != result.report["table_hashes"]["auction_lots"]
    )
    check_result(tables, changed, quantities=False)


def test_only_in_memory_business_tables_and_audit(small_result, tmp_path):
    _, result = small_result
    write_audit(result, tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "lots_build_report.json",
        "synthetic_vins.csv",
    ]
    assert (
        json.loads((tmp_path / "lots_build_report.json").read_text(encoding="utf-8")) == result.report
    )
    assert pd.read_csv(tmp_path / "synthetic_vins.csv").vin.tolist() == sorted(
        result.synthetic_vins.vin.tolist()
    )


@pytest.mark.integration
def test_real_full_acceptance_and_repeatability(real_v1, tmp_path):
    before = file_hash(real_v1)
    tables, _ = read_source(real_v1)
    result = build_lots(tables)
    result.report["acceptance"] = check_result(tables, result)
    check_attributes(tables, result)
    assert result.report["attribute_conflict_vins"] == 2547
    assert result.report["condition_missing_rows"] == 11794
    assert result.report["condition_grade_median"] == 3.6
    assert result.report["sale_id_date_reversals"] == 87
    assert result.report["real_vehicles"] == 550284
    assert result.report["v1_rows"] == 558799
    write_audit(result, tmp_path)
    # 两次独立进程，跨 PYTHONHASHSEED 构建全量内存结果；外部网络记录插件（如已启用）可选。
    hashes = []
    for hash_seed in (0, 1):
        script = (
            ("import netrec\n" if importlib.util.find_spec("netrec") else "")
            + """
import json, sys
from data.v2.foundation import read_source
from data.v2.lots import build_lots
source, _ = read_source(sys.argv[1])
print(json.dumps(build_lots(source).report))
"""
        )
        run = subprocess.run(
            [sys.executable, "-c", script, str(real_v1)],
            cwd=ROOT,
            env=dict(os.environ, PYTHONHASHSEED=str(hash_seed)),
            text=True,
            capture_output=True,
            check=True,
        )
        report = json.loads(run.stdout.splitlines()[0])
        hashes.append(report["table_hashes"])
        if importlib.util.find_spec("netrec"):
            assert "[netrec] total blocked connects=0" in run.stdout
    assert hashes[0] == hashes[1] == result.report["table_hashes"]
    changed = build_lots(tables, load_params(seed=20261204))
    check_result(tables, changed, quantities=False)
    assert all(
        changed.report["table_hashes"][name] != result.report["table_hashes"][name]
        for name in ["vehicles", "auction_lots"]
    )
    assert file_hash(real_v1) == before
    print(json.dumps(result.report, ensure_ascii=False))


def test_pending_and_short_gaps(small_result):
    tables, _ = small_result
    # 扩大观察窗口仅用于覆盖 pending 分支，不改变默认参数或验收区间。
    params = Params.model_validate(
        {
            **load_params().model_dump(),
            "pending_window_days": 1000,
            "no_sale_base": 1.0,
            "no_sale_cap": 1.0,
        }
    )
    result = build_lots(tables, params)
    check_result(tables, result, quantities=False)
    joined = result.auction_lots.merge(result.provenance, on="lot_id")
    assert (
        joined.loc[joined.synthetic & ~joined.status.eq("withdrawn"), "status"]
        .eq("pending")
        .all()
    )
    assert joined.status.eq("pending").any()
    # 7 天间隔无法容纳“至少提前 7 天且晚于 boundary”的上拍。
    assert (
        joined.loc[joined.sale_id.eq(426), "status"].isin(["sold", "post_sale"]).all()
    )
    # 8 天间隔只可能在 boundary 后第 1 天；不强求随机流一定选中该日。
    eight = joined.loc[
        joined.sale_id.eq(428) & joined.status.isin(["no_sale", "withdrawn"])
    ]
    assert (eight.auction_date == eight.boundary + pd.Timedelta(days=1)).all()


def test_random_stream_consumption_isolated(small_result, monkeypatch):
    tables, expected = small_result

    def consumed(seed):
        streams = random_streams(seed)
        streams["inspections"].random(1000)
        return streams

    monkeypatch.setattr(module, "random_streams", consumed)
    assert build_lots(tables).report["table_hashes"] == expected.report["table_hashes"]
