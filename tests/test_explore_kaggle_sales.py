"""全部测试使用构造数据，不需要真实 car_prices.csv。"""

import importlib.util
import json
from pathlib import Path
import sys

import pandas as pd
import pytest


DATA_DIR = Path(__file__).resolve().parents[1] / "data"
SCRIPT = DATA_DIR / "explore_kaggle_sales.py"
# 脚本会 import 同目录的 explore_tianchi，需要把 data/ 加入搜索路径。
sys.path.insert(0, str(DATA_DIR))
SPEC = importlib.util.spec_from_file_location("explore_kaggle_sales", SCRIPT)
explore = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(explore)


def _saledate(text):
    return f"{text} 12:30:00 GMT-0800 (PST)"


@pytest.fixture
def raw_csv(tmp_path):
    frame = pd.DataFrame({
        "year": [2015, 2014, 2013, 2012, 2011, 2010, 2009, 2008, 2007, 2006],
        "make": ["BMW", "bmw", "Kia", "Kia", "Ford", "Ford", "Ford", None, "Kia", "BMW"],
        "model": ["3 Series"] * 5 + ["Sorento"] * 5,
        "trim": ["LX"] * 10,
        "body": ["SUV", "suv", "Sedan", "Sedan", "SUV", "Sedan", "SUV", "Sedan", "SUV", "Sedan"],
        "transmission": ["automatic"] * 9 + [None],
        "vin": [f"vin{i}" for i in range(10)],
        "state": ["ca", "tx"] * 5,
        "condition": [5, 4, 3, 2, 1, 5, 4, 3, 2, 1],
        "odometer": [1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000, 10000],
        "color": ["white", "black"] * 5,
        "interior": ["black"] * 10,
        "seller": ["dealer a", "dealer b"] * 5,
        "mmr": [10000, 0, None, 20000, 10000, 10000, 10000, 10000, 10000, 10000],
        "sellingprice": [11000, 5000, 6000, 18000, 10000, 9000, 12000, 10000, 10000, 10000],
        "saledate": [
            _saledate("Tue Dec 16 2014"), _saledate("Wed Dec 17 2014"), _saledate("Thu Jan 01 2015"),
            _saledate("Tue Mar 31 2015"), _saledate("Wed Apr 01 2015"), _saledate("Mon Jun 15 2015"),
            _saledate("Tue Jun 16 2015"), "16500", None, _saledate("Fri Feb 30 2015"),
        ],
    })
    path = tmp_path / "car_prices.csv"
    frame.to_csv(path, index=False)
    return path


def test_parse_saledate_ignores_time_and_counts_invalid():
    raw = pd.Series([_saledate("Tue Dec 16 2014"), "Thu Jan 1 2015 00:00:00 GMT-0800 (PST)",
                     "16500", "Fri Feb 30 2015 12:30:00 GMT-0800 (PST)", None, "2015-01-01"])
    parsed, invalid_count, examples = explore.parse_saledate(raw)
    assert parsed.iloc[0] == pd.Timestamp("2014-12-16")
    assert parsed.iloc[1] == pd.Timestamp("2015-01-01")
    assert invalid_count == 3  # None 是缺失，不计入无效
    assert examples == ["16500", "Fri Feb 30 2015 12:30:00 GMT-0800 (PST)", "2015-01-01"]
    assert parsed.index.equals(raw.index)


def test_summarize_dates_and_windows(raw_csv):
    before = raw_csv.read_bytes()
    summary = explore.summarize(explore.load_raw(raw_csv))
    saledate = summary["dates"]["saledate"]
    assert summary["row_count"] == 10
    assert saledate["parsed_min"] == "2014-12-16"
    assert saledate["parsed_max"] == "2015-06-16"
    assert (saledate["valid_count"], saledate["missing_count"], saledate["invalid_count"]) == (7, 1, 2)
    assert saledate["invalid_examples"] == ["16500", _saledate("Fri Feb 30 2015")]
    distribution = summary["dates"]["distribution"]
    assert distribution["span_days"] == 182
    assert distribution["monthly_counts"] == {"2014-12": 2, "2015-01": 1, "2015-03": 1, "2015-04": 1, "2015-06": 2}
    assert sum(distribution["weekly_counts"].values()) == 7
    windows = summary["dates"]["recent_windows"]
    assert windows["reference_date"] == "2015-06-16"
    assert windows["last_90_days"] == {"start": "2015-03-19", "end": "2015-06-16", "rows": 4}
    assert windows["last_calendar_quarter"] == {"start": "2015-01-01", "end": "2015-03-31", "rows": 2}
    assert windows["current_quarter_to_date"] == {"start": "2015-04-01", "end": "2015-06-16", "rows": 3}
    kinds = {(q["kind"], q.get("count")) for q in summary["decision_questions"]}
    assert ("missing_date", 1) in kinds
    assert ("invalid_date", 2) in kinds
    assert raw_csv.read_bytes() == before


def test_categories_and_case_variants(raw_csv):
    summary = explore.summarize(explore.load_raw(raw_csv))
    assert set(summary["top_categories"]) == set(explore.CATEGORY_COLUMNS)
    make = summary["top_categories"]["make"]
    assert make["unique_count"] == 4
    assert {"value": None, "count": 1} in make["top_10"]
    variants = summary["case_variants"]["make"]
    assert variants["unique_count"] == 4
    assert variants["unique_count_ignoring_case"] == 3
    bmw = next(group for group in variants["groups"] if group["value"] == "bmw")
    assert bmw == {"value": "bmw", "variant_count": 2, "variants": ["BMW", "bmw"], "rows": 3}
    kia = next(group for group in variants["groups"] if group["value"] == "kia")
    assert kia["variant_count"] == 1
    assert summary["case_variants"]["body"]["unique_count_ignoring_case"] == 2
    assert summary["case_variants"]["transmission"]["groups"] == [
        {"value": "automatic", "variant_count": 1, "variants": ["automatic"], "rows": 9}
    ]
    assert set(summary["case_variants"]) == {"make", "body", "transmission"}


def test_numeric_and_price_to_mmr(raw_csv):
    summary = explore.summarize(explore.load_raw(raw_csv))
    assert set(summary["numeric"]) == {"year", "condition", "odometer", "mmr", "sellingprice"}
    assert summary["numeric"]["odometer"]["describe"]["mean"] == 5500
    assert list(summary["numeric"]["year"]["quantiles"]) == ["1%", "5%", "50%", "95%", "99%"]
    ratio = summary["price_to_mmr"]
    assert (ratio["mmr_eq_0"], ratio["mmr_missing"], ratio["mmr_eq_0_or_missing"]) == (1, 1, 2)
    # 比值：1.1, 0.9, 1.0, 0.9, 1.2, 1.0, 1.0, 1.0 → 中位数 1.0
    assert ratio["valid_count"] == 8
    assert ratio["quantiles"]["50%"] == pytest.approx(1.0)
    assert "anonymous_features" not in summary


def test_outlier_and_short_span_warnings():
    days = pd.date_range("2015-03-01", periods=30).strftime("%a %b %d %Y 12:30:00 GMT-0800 (PST)").tolist()
    frame = pd.DataFrame({"saledate": (days * 4)[:100] + [_saledate("Sat Mar 01 2014")]})
    summary = explore.summarize(frame)
    distribution = summary["dates"]["distribution"]
    assert distribution["concentrated_span_days"] == 29
    assert distribution["span_days"] == 394
    # 2015-03-01 是周日，3 月 1–30 日跨 6 周，加上离群那 1 周共 7 周，没有空周。
    assert len(distribution["weekly_counts"]) == 7
    kinds = [q["kind"] for q in summary["decision_questions"]]
    assert "outlier_dates" in kinds
    assert "short_saledate_span" in kinds


def test_main_writes_reports(raw_csv, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--input", str(raw_csv)])
    explore.main()
    output = tmp_path / "reports"
    with (output / "explore_kaggle_summary.json").open(encoding="utf-8") as handle:
        summary = json.load(handle)
    assert summary["row_count"] == 10
    report = (output / "explore_kaggle_report.md").read_text(encoding="utf-8")
    assert "| bmw | 2 | [\"BMW\", \"bmw\"] | 3 |" in report
    assert "## 匿名特征" not in report
    assert "00:00:00" not in report
    assert "已探查 10 行" in capsys.readouterr().out


def test_empty_frame_is_json_safe():
    frame = pd.DataFrame({column: [] for column in
                          ("saledate", "make", "body", "transmission", "mmr", "sellingprice")})
    summary = explore.summarize(frame)
    assert summary["dates"]["recent_windows"]["status"] == "no_valid_dates"
    assert json.loads(json.dumps(summary, allow_nan=False))["row_count"] == 0
    assert explore.render_markdown(summary)
