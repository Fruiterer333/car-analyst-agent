"""全部测试使用构造数据，不需要真实训练集。"""

import importlib.util
import json
from pathlib import Path
import sys

import pandas as pd
import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "data" / "explore_tianchi.py"
SPEC = importlib.util.spec_from_file_location("explore_tianchi", SCRIPT)
explore = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(explore)


@pytest.fixture
def raw_csv(tmp_path):
    frame = pd.DataFrame({
        "SaleID": range(10),
        "regDate": [20150001] + [20150101] * 9,
        "creatDate": [20160301, 20160302, 20160307, 20160314, 20160321,
                      20160328, 20160401, 20160403, 20160405, 20160407],
        "bodyType": [0, 1] * 5,
        "fuelType": [0] * 10,
        "gearbox": [0, 1] * 5,
        "notRepairedDamage": ["-"] + ["0"] * 9,
        "seller": [0] * 10,
        "offerType": [0] * 10,
        "brand": [1, 2] * 5,
        "model": [10, 20] * 5,
        "regionCode": [100, 200] * 5,
        "power": [0, 1000] + [100] * 8,
        "kilometer": [1.5] * 10,
        "price": [50] + [10000] * 9,
        "v_0": ["-"] + ["0.1"] * 9,
    })
    path = tmp_path / "small_train.csv"
    frame.to_csv(path, sep=" ", index=False)
    return path


def test_parse_yyyymmdd():
    raw = pd.Series([20200229, 20200001, 20210229, 20201301, 20200132,
                     2020011, None, 20200101])
    parsed, invalid_count, examples = explore.parse_yyyymmdd(raw)
    assert parsed.iloc[0] == pd.Timestamp("2020-02-29")
    assert parsed.iloc[-1] == pd.Timestamp("2020-01-01")
    assert invalid_count == 5  # None 是缺失，不计入无效
    assert pd.isna(parsed.iloc[6])
    assert examples == [20200001, 20210229, 20201301, 20200132, 2020011]
    assert parsed.index.equals(raw.index)


def test_load_and_summarize(raw_csv):
    before = raw_csv.read_bytes()
    frame = explore.load_raw(raw_csv)
    original = frame.copy(deep=True)
    summary = explore.summarize(frame)
    assert summary["row_count"] == 10
    assert summary["columns"]["notRepairedDamage"]["missing_rate"] == pytest.approx(0.1)
    assert {"value": None, "count": 1} in summary["categories"]["notRepairedDamage"]
    assert summary["numeric"]["threshold_counts"] == {
        "power_eq_0": 1, "power_gt_600": 1, "price_lt_100": 1,
    }
    assert summary["numeric"]["kilometer"]["describe"]["mean"] == 1.5
    assert summary["dates"]["regDate"]["invalid_count"] == 1
    assert summary["dates"]["regDate"]["raw_min"] == 20150001
    assert summary["dates"]["regDate"]["parsed_min"] == "2015-01-01"
    assert summary["dates"]["regDate"]["missing_count"] == 0
    assert summary["dates"]["creatDate_span_days"] == 37
    assert summary["dates"]["creatDate_monthly_counts"] == {"2016-03": 6, "2016-04": 4}
    assert sum(summary["dates"]["creatDate_weekly_counts"].values()) == 10
    assert summary["dates"]["age_years"]["valid_pair_count"] == 9
    assert summary["dates"]["age_years"]["quantiles"]["50%"] == pytest.approx(452 / 365.25)
    assert summary["anonymous_features"]["v_0"] == {"exists": True, "missing_rate": 0.1}
    assert summary["anonymous_features"]["v_14"] == {"exists": False, "missing_rate": None}
    pd.testing.assert_frame_equal(frame, original)
    assert raw_csv.read_bytes() == before


def test_decision_questions(raw_csv):
    summary = explore.summarize(explore.load_raw(raw_csv))
    questions = summary["decision_questions"]
    assert any(item["kind"] == "possible_drop" and item["column"] == "seller"
               and item["reason"] == "常量" for item in questions)
    assert any(item["kind"] == "invalid_date" and item["count"] == 1 for item in questions)
    assert any(item["kind"] == "short_creatDate_span" for item in questions)
    windows = summary["dates"]["recent_windows"]
    assert windows["status"] == "confirmed"
    assert windows["last_90_days"] == {"start": "2016-01-09", "end": "2016-04-07", "rows": 10}
    assert windows["last_calendar_quarter"] == {"start": "2016-01-01", "end": "2016-03-31", "rows": 6}
    assert windows["current_quarter_to_date"] == {"start": "2016-04-01", "end": "2016-04-07", "rows": 4}
    assert "seller 可能可丢弃（原因：常量）" in explore.render_markdown(summary)


@pytest.mark.parametrize("use_default", [False, True])
def test_main_writes_readable_reports(raw_csv, tmp_path, monkeypatch, capsys, use_default):
    monkeypatch.chdir(tmp_path)
    if use_default:
        monkeypatch.setattr(explore, "DEFAULT_INPUT", str(raw_csv))
        argv = [str(SCRIPT)]
    else:
        argv = [str(SCRIPT), "--input", str(raw_csv)]
    monkeypatch.setattr(sys, "argv", argv)
    explore.main()
    output = tmp_path / "reports"
    assert (output / "explore_summary.json").is_file()
    assert (output / "explore_report.md").is_file()
    with (output / "explore_summary.json").open(encoding="utf-8") as handle:
        summary = json.load(handle)
    assert summary["row_count"] == 10
    report = (output / "explore_report.md").read_text(encoding="utf-8")
    assert "总跨度（天）：37" in report
    assert "已确认口径" in report
    assert "万公里" in report
    assert "已探查 10 行" in capsys.readouterr().out


@pytest.mark.parametrize("span,has_warning", [(89, True), (90, False), (120, False)])
def test_span_boundaries(span, has_warning):
    created = pd.Series(pd.to_datetime(["2020-01-01", "2020-01-01"]) + pd.to_timedelta([0, span], unit="D"))
    frame = pd.DataFrame({"regDate": [20190101, 20190101], "creatDate": created.dt.strftime("%Y%m%d")})
    summary = explore.summarize(frame)
    assert summary["dates"]["creatDate_span_days"] == span
    # 两行数据时 1%/99% 分位就是首尾两天，集中跨度等于总跨度。
    assert summary["dates"]["creatDate_concentrated_span_days"] == span
    assert summary["dates"]["creatDate_weekly_counts"]  # 总跨度再长也输出按周计数
    assert any(q["kind"] == "short_creatDate_span" for q in summary["decision_questions"]) == has_warning


@pytest.mark.parametrize("size", [0, 2])
def test_empty_or_invalid_dates_are_json_safe(size):
    frame = pd.DataFrame({"regDate": [20200001] * size, "creatDate": [20210230] * size,
                          "power": [float("nan")] * size, "kilometer": [float("nan")] * size,
                          "price": [float("nan")] * size})
    summary = explore.summarize(frame)
    assert summary["dates"]["creatDate_span_days"] is None
    assert summary["dates"]["creatDate"]["invalid_count"] == size
    assert summary["dates"]["creatDate"]["parsed_min"] is None
    assert summary["dates"]["age_years"]["valid_pair_count"] == 0
    assert summary["dates"]["recent_windows"]["status"] == "no_valid_dates"
    assert json.loads(json.dumps(summary, allow_nan=False))["row_count"] == size
    assert explore.render_markdown(summary)


@pytest.mark.parametrize("raw_dates,expected", [
    ([20151231, 20160101, 20160108, 20160109, 20160331, 20160401, 20160407, 20160001],
     {"last_90_days": {"start": "2016-01-09", "end": "2016-04-07", "rows": 4},
      "last_calendar_quarter": {"start": "2016-01-01", "end": "2016-03-31", "rows": 4},
      "current_quarter_to_date": {"start": "2016-04-01", "end": "2016-04-07", "rows": 2}}),
    ([20150930, 20151001, 20151231, 20160101],
     {"last_90_days": {"start": "2015-10-04", "end": "2016-01-01", "rows": 2},
      "last_calendar_quarter": {"start": "2015-10-01", "end": "2015-12-31", "rows": 2},
      "current_quarter_to_date": {"start": "2016-01-01", "end": "2016-01-01", "rows": 1}}),
    # 测试 7：T 恰为季度末，T 所在季度已完整，即为「最后一个自然季度」。
    ([20151231, 20160101, 20160331],
     {"last_90_days": {"start": "2016-01-02", "end": "2016-03-31", "rows": 1},
      "last_calendar_quarter": {"start": "2016-01-01", "end": "2016-03-31", "rows": 2},
      "current_quarter_to_date": {"start": "2016-01-01", "end": "2016-03-31", "rows": 2}}),
])
def test_recent_windows_include_boundaries_and_handle_year_change(raw_dates, expected):
    frame = pd.DataFrame({"regDate": [20100101] * len(raw_dates), "creatDate": raw_dates})
    windows = explore.summarize(frame)["dates"]["recent_windows"]
    for name, window in expected.items():
        assert windows[name] == window


@pytest.mark.parametrize("rows,flagged", [(100, False), (200, True)])
def test_top_share_drop_rule_is_strictly_above_99_percent(rows, flagged):
    # 只有 1 个不同值：100 行时占比恰为 0.99（不提示），200 行时为 0.995（提示）。
    frame = pd.DataFrame({"seller": [0] * (rows - 1) + [1]})
    questions = explore.summarize(frame)["decision_questions"]
    reasons = [q["reason"] for q in questions if q["kind"] == "possible_drop" and q["column"] == "seller"]
    assert reasons == (["近乎常量"] if flagged else [])


def test_top_categories_and_numeric_quantiles():
    frame = pd.DataFrame({"brand": list(range(12)) + [0, 0, None], "price": range(15)})
    summary = explore.summarize(frame)
    brand = summary["top_categories"]["brand"]
    assert brand["unique_count"] == 12
    assert len(brand["top_10"]) == 10
    assert brand["top_10"][0] == {"value": 0.0, "count": 3}
    quantiles = summary["numeric"]["price"]["quantiles"]
    assert list(quantiles) == ["1%", "5%", "50%", "95%", "99%"]
    assert quantiles["50%"] == 7


def test_power_thresholds_use_same_numeric_conversion():
    frame = pd.DataFrame({"power": ["0", "700", "x"]})
    counts = explore.summarize(frame)["numeric"]["threshold_counts"]
    assert counts["power_eq_0"] == 1
    assert counts["power_gt_600"] == 1
    assert explore.summarize(frame)["numeric"]["power"]["non_numeric_count"] == 1


def test_markdown_lists_missing_count_and_invalid_examples_separately():
    # 缺失不进入无效示例；示例列表按 JSON 显示。
    frame = pd.DataFrame({"regDate": [20150001, None], "creatDate": [20160101, 20160102]})
    report = explore.render_markdown(explore.summarize(frame))
    assert "| missing_count | 1 |" in report
    assert "| invalid_examples | [20150001.0] |" in report


def test_missing_and_invalid_dates_are_counted_separately(tmp_path):
    # 测试 8：空的 regDate 写入 CSV 后是两个相邻空格，读回来是缺失。
    frame = pd.DataFrame({"regDate": [None, 20150001, 20150101],
                          "creatDate": [20160101, 20160102, 20160103]})
    path = tmp_path / "dates.csv"
    frame.to_csv(path, sep=" ", index=False)
    summary = explore.summarize(explore.load_raw(path))
    reg = summary["dates"]["regDate"]
    assert reg["missing_count"] == 1
    assert reg["invalid_count"] == 1
    assert reg["invalid_examples"] == [20150001]
    kinds = {(q["kind"], q.get("count")) for q in summary["decision_questions"] if q.get("column") == "regDate"}
    assert ("missing_date", 1) in kinds
    assert ("invalid_date", 1) in kinds


def test_outlier_date_keeps_weekly_counts_and_warns():
    # 测试 9：100 行集中在 30 天内，另有 1 行早一年。
    # 用 100 行是因为 1% 分位要能跳过这 1 行离群值（10 行时 1% 分位就是它本身）。
    days = pd.date_range("2016-03-01", periods=30).strftime("%Y%m%d").astype(int).tolist()
    frame = pd.DataFrame({"creatDate": (days * 4)[:100] + [20150301]})
    summary = explore.summarize(frame)
    dates = summary["dates"]
    assert dates["creatDate_span_days"] == 395
    assert dates["creatDate_p1"] == "2016-03-01"
    assert dates["creatDate_p99"] == "2016-03-30"
    assert dates["creatDate_concentrated_span_days"] == 29
    assert len(dates["creatDate_weekly_counts"]) == 6  # 离群那 1 周 + 3 月的 5 周，没有空周
    kinds = [q["kind"] for q in summary["decision_questions"]]
    assert "outlier_dates" in kinds
    assert "short_creatDate_span" in kinds
    assert "存在离群日期" in explore.render_markdown(summary)


def test_drop_reason_for_mostly_missing_column():
    frame = pd.DataFrame({"v_0": [None] * 199 + [1.0]})
    questions = explore.summarize(frame)["decision_questions"]
    assert any(q["kind"] == "possible_drop" and q["column"] == "v_0" and q["reason"] == "缺失率过高"
               for q in questions)


def test_no_decision_questions_renders_none():
    frame = pd.DataFrame({"regDate": [20100101, 20110101], "creatDate": [20160101, 20160501]})
    summary = explore.summarize(frame)
    assert summary["decision_questions"] == []
    assert explore.render_markdown(summary).rstrip().endswith("（只提示，不删除列）\n\n无")


def test_dates_are_output_as_yyyy_mm_dd(raw_csv):
    summary = explore.summarize(explore.load_raw(raw_csv))
    dates = summary["dates"]
    values = [dates["regDate"]["parsed_min"], dates["creatDate"]["parsed_max"],
              dates["creatDate_p1"], dates["creatDate_p99"], dates["recent_windows"]["reference_date"]]
    assert all(len(value) == 10 and value[4] == value[7] == "-" for value in values)
    assert "T00:00:00" not in json.dumps(summary)
    assert "00:00:00" not in explore.render_markdown(summary)
