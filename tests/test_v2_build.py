"""检测与整库构建验收。"""

from decimal import Decimal, ROUND_HALF_UP
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data.v2.config import Params, load_params, load_rules
from data.v2.foundation import read_source
from data.v2.deals import build_deals, fees
from data.v2.generate import generate
from data.v2.inspections import (
    bounded_odometer,
    build_inspections,
    ordered_inspection_times,
)
from data.v2.lots import build_lots
from v2_support import assert_proportion, real_v1, small_v1, verify_database


@pytest.fixture
def close_mileage_round():
    return {
        "previous": 9000.0,
        "source": 10000.0,
        "days": [10, 9, 0],
        "rates": [30.0, 60.0, 30.0],
    }


@pytest.fixture
def synthetic_mileage_round():
    return {"source": 10000.0, "days": [10, 9, 0], "rates": [30.0, 60.0, 30.0]}


def test_real_generated_mileage_is_nondecreasing(close_mileage_round):
    case = close_mileage_round
    previous = case["previous"]
    values = []
    for days, rate in zip(case["days"], case["rates"]):
        previous = bounded_odometer(
            case["source"], case["previous"], previous, days, rate
        )
        values.append(previous)
    assert values == [9700.0, 9700.0, 10000.0]
    assert np.diff(values).min() >= 0
    # 前后真实读数极接近，倒推不得低于前值。
    assert bounded_odometer(10000, 9999, 9999, 10, 60) == 9999


def test_synthetic_generated_mileage_is_nondecreasing(synthetic_mileage_round):
    case = synthetic_mileage_round
    previous = np.nan
    values = []
    for days, rate in zip(case["days"], case["rates"]):
        previous = bounded_odometer(
            case["source"], np.nan, previous, days, rate, synthetic=True
        )
        values.append(previous)
    assert values == [9700.0, 9700.0, 10000.0]
    assert np.diff(values).min() >= 0


def test_v1_regression_segment_adds_no_extra_mileage_reversal():
    values = [10000.0]
    for days in [10, 9, 0]:
        values.append(bounded_odometer(9000, 10000, values[-1], days, 60))
    assert values == [10000.0, 9000.0, 9000.0, 9000.0]
    assert sum(np.diff(values) < 0) == 1
    assert np.isnan(bounded_odometer(np.nan, 9000, 9000, 10, 60))


def test_generated_mileage_floors_after_bounds():
    assert bounded_odometer(10000, 9000, np.nan, 1, 30.25) == 9969
    assert bounded_odometer(10000, 9999, 9999, 1, 30.25) == 9999
    assert bounded_odometer(10000, np.nan, np.nan, 1, 30.25, synthetic=True) == 9969
    assert bounded_odometer(9000, 10000, 10000, 1, 30.25) == 9000


def test_inspections_have_whole_miles_and_second_precision(small_v1):
    tables, _ = read_source(small_v1)
    params = load_params()
    result = build_inspections(tables, build_lots(tables, params), params, load_rules())
    readings = result.inspections.odometer.dropna()
    np.testing.assert_array_equal(readings, np.floor(readings))
    times = result.inspections.inspected_at
    pd.testing.assert_series_equal(times, times.dt.floor("s"))


def test_inspection_bridge_and_duplicate_upload(small_v1):
    tables, _ = read_source(small_v1)
    params = load_params()
    source = tables["sales"].copy(deep=True)
    result = build_inspections(tables, build_lots(tables, params), params, load_rules())
    pd.testing.assert_frame_equal(tables["sales"], source)
    lots = result.auction_lots
    inspections = result.inspections.set_index("inspection_id")
    assert result.report["generated_inspection_regressions"] == 0
    assert lots.loc[lots.status.eq("withdrawn"), "inspection_id"].isna().all()
    for row in result.duplicate_pairs.itertuples(index=False):
        assert row.duplicate_inspection_id not in lots.inspection_id.dropna().values
        pd.testing.assert_series_equal(
            inspections.loc[row.original_inspection_id],
            inspections.loc[row.duplicate_inspection_id],
            check_names=False,
        )
    assert (
        inspections.report_version.eq("legacy") == inspections.grade_scale.eq("50pt")
    ).all()


def test_inspection_time_sequence_uses_adjusted_predecessor_and_legacy():
    frame = pd.DataFrame(
        {
            "vin": ["a", "A", "a"],
            "original_order": [0, 1, 2],
            "inspected_at": pd.to_datetime(
                ["2015-01-06 17:13:31", "2015-01-02 12:14:57", "2015-01-06 08:20:54"]
            ),
            "previous_auction": pd.to_datetime([None, "2015-01-06", "2015-01-06"]),
            "first_auction": pd.to_datetime(["2015-01-06", "2015-01-06", "2015-01-13"]),
        }
    )
    times, dates, seconds = ordered_inspection_times(frame)
    assert times.tolist() == list(
        pd.to_datetime(
            ["2015-01-06 17:13:31", "2015-01-06 17:13:32", "2015-01-06 17:13:33"]
        )
    )
    assert dates.tolist() == [False, True, False]
    assert seconds.tolist() == [False, True, True]


def test_inspection_time_sequence_rejects_crossing_date():
    frame = pd.DataFrame(
        {
            "vin": ["a", "a"],
            "original_order": [0, 1],
            "inspected_at": pd.to_datetime(
                ["2015-01-06 23:59:59", "2015-01-06 10:00:00"]
            ),
            "previous_auction": pd.to_datetime([None, "2015-01-06"]),
            "first_auction": pd.to_datetime(["2015-01-06", "2015-01-07"]),
        }
    )
    with pytest.raises(ValueError, match="crosses calendar day"):
        ordered_inspection_times(frame)


def test_rounded_money_preserves_real_bridge(small_v1):
    tables, _ = read_source(small_v1)
    result = build_lots(tables)
    lots = result.auction_lots.merge(result.provenance, on="lot_id")
    source = tables["sales"].set_index("sale_id")
    actual = lots.loc[lots.status.isin(["sold", "post_sale"])]
    np.testing.assert_array_equal(actual.mmr, actual.sale_id.map(source.mmr))
    sold = actual.loc[actual.status.eq("sold")]
    np.testing.assert_array_equal(sold.high_bid, sold.sale_id.map(source.selling_price))
    for field in ["reserve_price", "start_price", "high_bid", "mmr"]:
        mask = (
            (~lots.status.isin(["sold", "post_sale"]))
            if field == "mmr"
            else (
                lots.status.ne("sold")
                if field == "high_bid"
                else pd.Series(True, index=lots.index)
            )
        )
        values = lots.loc[mask, field].dropna()
        np.testing.assert_array_equal(
            values, values.round(load_params().money_decimal_places)
        )


@pytest.mark.parametrize("price", [999.99, 1000, 4999.99, 5000, 14999.99, 15000])
def test_fee_boundary(price):
    buyer, seller = fees([price], load_params(), load_rules())
    if price < 1000:
        fixed, rate = "150", "0"
    elif price < 5000:
        fixed, rate = "250", "0.02"
    elif price < 15000:
        fixed, rate = "350", "0.015"
    else:
        fixed, rate = "500", "0.01"

    def rounded(f, r):
        return float(
            (Decimal(str(price)) * Decimal(r) + Decimal(f)).quantize(
                Decimal(".01"), rounding=ROUND_HALF_UP
            )
        )

    assert buyer[0] == rounded(fixed, rate)
    assert seller[0] == rounded("125", ".005")


def test_small_complete_database(small_v1, tmp_path):
    output = tmp_path / "complete.duckdb"
    audit = tmp_path / "audit"
    report = generate(small_v1, output, report_dir=audit)
    verify_database(small_v1, output, report, audit, real=False)


@pytest.mark.integration
def test_real_complete_database_and_two_processes(real_v1, tmp_path):
    reports = []
    for value in (0, 1):
        output = tmp_path / f"full-{value}.duckdb"
        audit = tmp_path / f"audit-{value}"
        prelude = "import netrec\n" if importlib.util.find_spec("netrec") else ""
        script = (
            prelude
            + """import json,sys
from data.v2.generate import generate
print(json.dumps(generate(sys.argv[1],sys.argv[2],report_dir=sys.argv[3])))
"""
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(real_v1), str(output), str(audit)],
            cwd=ROOT,
            env=dict(os.environ, PYTHONHASHSEED=str(value)),
            capture_output=True,
            text=True,
            check=True,
        )
        report = json.loads(result.stdout.splitlines()[0])
        if prelude:
            assert "[netrec] total blocked connects=0" in result.stdout
        assert verify_database(real_v1, output, report, audit, real=True) == 172
        reports.append(report)
    assert reports[0]["table_hashes"] == reports[1]["table_hashes"]
    assert reports[0]["table_rows"] == reports[1]["table_rows"]


def test_cancellation_right_censoring_and_post_sale_dates():
    """独立构造函数式数据，不改 make_v1 的 430 行或默认参数。"""
    params = Params.model_validate(
        {
            **load_params().model_dump(),
            "cancel_base": 1.0,
            "cancel_structural_addition": 0.0,
            "cancel_damage_slope": 0.0,
            "cancel_missing_addition": 0.0,
            "cancel_delay_days": [1, 1],
        }
    )
    source = {
        "sales": pd.DataFrame(
            {"sale_id": [1, 2, 3], "selling_price": [1000.0, 5000.0, 15000.0]}
        ),
        "meta": pd.DataFrame({"key": ["data_max_date"], "value": ["2015-07-21"]}),
    }
    lots = pd.DataFrame(
        {
            "lot_id": [1, 2, 3],
            "status": ["sold", "sold", "post_sale"],
            "auction_date": pd.to_datetime(["2015-07-21", "2015-07-19", "2015-07-18"]),
            "inspection_id": pd.Series([pd.NA] * 3, dtype="Int32"),
        }
    )
    ir = SimpleNamespace(
        auction_lots=lots,
        inspections=pd.DataFrame(
            {
                "inspection_id": pd.Series([], dtype="int32"),
                "damage_count": pd.Series([], dtype="int32"),
                "has_structural_damage": pd.Series([], dtype=bool),
            }
        ),
    )
    lr = SimpleNamespace(
        provenance=pd.DataFrame({"lot_id": [1, 2, 3], "sale_id": [1, 2, 3]})
    )
    deals, report = build_deals(source, lr, ir, params, load_rules())
    assert deals.loc[0, "status"] == "completed" and pd.isna(
        deals.loc[0, "cancel_date"]
    )
    assert deals.loc[1, "cancel_date"] == pd.Timestamp("2015-07-20")
    assert deals.loc[1, "status"] == "cancelled"
    assert (deals.loc[2, "deal_date"] - pd.Timestamp("2015-07-18")).days in [1, 2, 3]
    assert report["cancel_right_censored"] >= 1


def test_small_proportion_policy():
    # n<50 仅报告，固定种子构造库不以小样本极端比例阻断。
    assert_proportion(
        {
            "total": 49,
            "expected_probability": 0.03,
            "actual": 0.0,
            "relative_error": 1.0,
        },
        real=False,
    )
    with pytest.raises(AssertionError):
        assert_proportion(
            {
                "total": 50000,
                "expected_probability": 0.03,
                "actual": 0.0,
                "relative_error": 1.0,
            },
            real=False,
        )
    with pytest.raises(AssertionError):
        assert_proportion(
            {
                "total": 49,
                "expected_probability": 0.03,
                "actual": 0.0,
                "relative_error": 1.0,
            },
            real=True,
        )
