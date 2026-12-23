"""只读探查天池二手车训练集，生成 JSON 和中文 Markdown 报告。"""

import argparse
import json
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd


DEFAULT_INPUT = "data/raw/used_car_train_20200313.csv"
CATEGORY_COLUMNS = (
    "bodyType", "fuelType", "gearbox", "notRepairedDamage", "seller", "offerType"
)
TOP_COLUMNS = ("brand", "model", "regionCode")
AGE_QUANTILES = (0, 0.05, 0.25, 0.5, 0.75, 0.95, 1)
NUMERIC_QUANTILES = (0.01, 0.05, 0.5, 0.95, 0.99)


def load_raw(path):
    """按原始空格分隔格式读取，'-' 作为缺失值，不写入原始文件。"""
    return pd.read_csv(path, sep=" ", na_values=["-"])


def parse_yyyymmdd(series):
    """返回解析结果、无效数量及前五个无效原值；缺失（原值为空）不算无效，另行统计。"""
    # 含缺失的整数列可能被 pandas 读成浮点数，允许其末尾的 .0。
    text = series.astype("string").str.replace(r"\.0$", "", regex=True)
    valid_format = text.str.fullmatch(r"[0-9]{8}", na=False)
    parsed = pd.to_datetime(text.where(valid_format), format="%Y%m%d", errors="coerce")
    # 无效 = 有原值但解析失败，例如月份为 00。
    invalid = parsed.isna() & series.notna()
    return parsed, int(invalid.sum()), series.loc[invalid].head(5).tolist()


def _json_safe(value):
    """统一转换 numpy、日期和缺失值，禁止输出非标准 JSON 的 NaN。"""
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if value is None or pd.isna(value):
        return None
    if isinstance(value, datetime):  # pd.Timestamp 也是 datetime；只保留日期部分。
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def _frequencies(series, limit=None):
    counts = series.value_counts(dropna=False)
    if limit is not None:
        counts = counts.head(limit)
    return [{"value": value, "count": int(count)} for value, count in counts.items()]


def _quantiles(series, levels):
    return {f"{level * 100:g}%": value for level, value in series.quantile(levels).items()}


def _date_summary(raw, parsed, invalid_count, examples):
    valid_raw = raw.dropna()
    return {
        "raw_dtype": str(raw.dtype),
        "raw_min": valid_raw.min() if len(valid_raw) else None,
        "raw_max": valid_raw.max() if len(valid_raw) else None,
        "parsed_min": parsed.min(),
        "parsed_max": parsed.max(),
        "valid_count": int(parsed.notna().sum()),
        "missing_count": int(raw.isna().sum()),
        "invalid_count": invalid_count,
        "invalid_examples": examples,
    }


def _recent_windows(created):
    """以最大有效日期为基准，按已确认的闭区间计算三个窗口。"""
    names = ("last_90_days", "last_calendar_quarter", "current_quarter_to_date")
    if created is None or not created.notna().any():
        return {
            "reference_date": None, "status": "no_valid_dates",
            **{name: {"start": None, "end": None, "rows": None} for name in names},
        }
    reference = created.max()
    quarter = reference.to_period("Q")
    quarter_start = quarter.start_time
    # 最后一个自然季度：季度结束日 <= T 的最近完整季度。T 恰为季度末时就是 T 所在季度。
    if reference == quarter.end_time.normalize():
        last_quarter = quarter
    else:
        last_quarter = quarter - 1
    boundaries = (
        (reference - pd.Timedelta(days=89), reference),
        (last_quarter.start_time, last_quarter.end_time.normalize()),
        (quarter_start, reference),
    )
    result = {"reference_date": reference.date().isoformat(), "status": "confirmed"}
    for name, (start, end) in zip(names, boundaries):
        result[name] = {
            "start": start.date().isoformat(), "end": end.date().isoformat(),
            "rows": int(created.between(start, end, inclusive="both").sum()),
        }
    return result


def _drop_reason(counts, unique_count, top_share):
    """判断列是否可丢弃，返回原因；不满足规则时返回 None。"""
    if unique_count > 1 and (top_share is None or top_share <= 0.99):
        return None
    # 最高频取值是缺失（或全部缺失）时，原因是缺失率过高，而不是常量。
    if unique_count == 0 or pd.isna(counts.index[0]):
        return "缺失率过高"
    return "常量" if unique_count == 1 else "近乎常量"


def summarize(df):
    """计算探查统计；仅操作内存中的视图，不清洗或改写输入。"""
    rows = len(df)
    summary = {
        "row_count": rows,
        "columns": {},
        "dates": {},
        "categories": {},
        "top_categories": {},
        "numeric": {},
        "anonymous_features": {},
        "decision_questions": [],
    }
    questions = summary["decision_questions"]
    for column in df.columns:
        series = df[column]
        unique_count = int(series.nunique(dropna=True))
        counts = series.value_counts(dropna=False)
        top_share = float(counts.iloc[0] / rows) if rows else None
        summary["columns"][column] = {
            "dtype": str(series.dtype),
            "missing_rate": float(series.isna().mean()) if rows else None,
            "unique_count": unique_count,
            "top_value_share": top_share,
        }
        reason = _drop_reason(counts, unique_count, top_share)
        if reason is not None:
            questions.append({
                "kind": "possible_drop", "column": column, "reason": reason,
                "message": f"{column} 可能可丢弃（原因：{reason}）：非缺失唯一值数={unique_count}，"
                           f"最高频占比={top_share}（含缺失）；请人工决定。",
            })

    parsed_dates = {}
    for column in ("regDate", "creatDate"):
        if column not in df:
            summary["dates"][column] = {"exists": False}
            questions.append({"kind": "missing_column", "column": column,
                              "message": f"缺少 {column}，无法完成相关日期统计。"})
            continue
        parsed, invalid_count, examples = parse_yyyymmdd(df[column])
        parsed_dates[column] = parsed
        date_info = _date_summary(df[column], parsed, invalid_count, examples)
        summary["dates"][column] = date_info
        if date_info["missing_count"]:
            questions.append({"kind": "missing_date", "column": column,
                              "count": date_info["missing_count"],
                              "message": f"{column} 有 {date_info['missing_count']} 行缺失日期，请确认处理方案。"})
        if invalid_count:
            questions.append({"kind": "invalid_date", "column": column,
                              "count": invalid_count,
                              "message": f"{column} 有 {invalid_count} 行无效日期，请确认处理方案。"})

    created = parsed_dates.get("creatDate")
    span = None
    p1 = p99 = None
    concentrated_span = None
    monthly = {}
    weekly = {}
    if created is not None and created.notna().any():
        span = int((created.max() - created.min()).days)
        # 1%/99% 分位取数据中实际出现的日期（nearest），两者之差为集中跨度。
        p1, p99 = created.quantile([0.01, 0.99], interpolation="nearest")
        concentrated_span = int((p99 - p1).days)
        monthly = created.dt.to_period("M").value_counts().sort_index().to_dict()
        # W-SUN 表示周一至周日，键同时列出起止日期；value_counts 只会列出有数据的周。
        weekly = created.dt.to_period("W-SUN").value_counts().sort_index().to_dict()
        if concentrated_span < 90:
            questions.append({"kind": "short_creatDate_span", "days": concentrated_span,
                              "message": f"creatDate 集中跨度（99% 分位 − 1% 分位）仅 {concentrated_span} 天，"
                                         "不足 90 天，请确认时间分析适用性。"})
        if span - concentrated_span > 30:
            questions.append({"kind": "outlier_dates", "days": span - concentrated_span,
                              "message": f"creatDate 总跨度 {span} 天比集中跨度 {concentrated_span} 天多 "
                                         f"{span - concentrated_span} 天，存在离群日期，请确认处理方案。"})
    summary["dates"]["creatDate_span_days"] = span
    summary["dates"]["creatDate_p1"] = p1
    summary["dates"]["creatDate_p99"] = p99
    summary["dates"]["creatDate_concentrated_span_days"] = concentrated_span
    summary["dates"]["creatDate_monthly_counts"] = monthly
    summary["dates"]["creatDate_weekly_counts"] = weekly
    summary["dates"]["age_years"] = {
        "definition": "(有效 creatDate - 有效 regDate) 的天数 / 365.25；保留负值，不清洗",
        "valid_pair_count": 0,
        "quantiles": {f"{q * 100:g}%": None for q in AGE_QUANTILES},
    }
    if "regDate" in parsed_dates and created is not None:
        age = (created - parsed_dates["regDate"]).dt.days / 365.25
        summary["dates"]["age_years"].update(
            valid_pair_count=int(age.notna().sum()), quantiles=_quantiles(age, AGE_QUANTILES)
        )

    summary["dates"]["recent_windows"] = _recent_windows(created)

    for column in CATEGORY_COLUMNS:
        summary["categories"][column] = _frequencies(df[column]) if column in df else None
    for column in TOP_COLUMNS:
        summary["top_categories"][column] = {
            "unique_count": int(df[column].nunique()), "top_10": _frequencies(df[column], 10)
        } if column in df else None
    for column in ("power", "kilometer", "price"):
        if column not in df:
            summary["numeric"][column] = None
            continue
        values = pd.to_numeric(df[column], errors="coerce")
        summary["numeric"][column] = {
            "describe": values.describe().to_dict(),
            "quantiles": _quantiles(values, NUMERIC_QUANTILES),
            "non_numeric_count": int((df[column].notna() & values.isna()).sum()),
        }
    summary["numeric"]["threshold_counts"] = {
        "power_eq_0": int(pd.to_numeric(df["power"], errors="coerce").eq(0).sum()) if "power" in df else None,
        "power_gt_600": int(pd.to_numeric(df["power"], errors="coerce").gt(600).sum()) if "power" in df else None,
        "price_lt_100": int(pd.to_numeric(df["price"], errors="coerce").lt(100).sum()) if "price" in df else None,
    }
    for number in range(15):
        column = f"v_{number}"
        summary["anonymous_features"][column] = {
            "exists": column in df,
            "missing_rate": float(df[column].isna().mean()) if column in df and rows else None,
        }
    return _json_safe(summary)


def _table(headers, rows):
    def cell(value):
        if value is None:
            return "缺失 / 无结果"
        if isinstance(value, list):
            # 列表按 JSON 显示，缺失项写作 null，与报告说明一致。
            value = json.dumps(value, ensure_ascii=False)
        return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")

    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    lines.extend("| " + " | ".join(cell(value) for value in row) + " |" for row in rows)
    return "\n".join(lines)


def render_markdown(summary):
    """将统计字典渲染为报告，不读取数据或修改统计值。"""
    dates = summary["dates"]
    parts = [
        "# 天池二手车训练集探查报告",
        f"总行数：{summary['row_count']}。只读训练集；'-' 按缺失统计。",
        "缺失率使用 0–1 比例；唯一值数不含缺失，频次统计含缺失。kilometer 单位保持万公里。"
        "匿名特征仅提供要求的基础列统计、存在性及缺失率。",
        "## 基本信息",
        _table(["列名", "dtype", "缺失率", "唯一值数"],
               [(name, info["dtype"], info["missing_rate"], info["unique_count"])
                for name, info in summary["columns"].items()]),
        "## 日期分析",
        "原始值范围与成功解析的日期范围分别列出，日期格式为 YYYY-MM-DD。"
        "缺失（原值为空）与无效（有值但不是合法日期）分开计数；无效示例保留原值。",
    ]
    for name in ("regDate", "creatDate"):
        info = dates[name]
        parts.append(f"### {name}")
        parts.append(_table(["指标", "值"], info.items()))
    parts.extend([
        f"creatDate 总跨度（天）：{dates['creatDate_span_days']}（最大有效日期减最小有效日期，不加 1）。",
        f"creatDate 主要集中区间：1% 分位 {dates['creatDate_p1']} 至 99% 分位 {dates['creatDate_p99']}；"
        f"集中跨度（天）：{dates['creatDate_concentrated_span_days']}（99% 分位减 1% 分位）。",
        "### creatDate 按月行数",
        _table(["月份", "行数"], dates["creatDate_monthly_counts"].items()),
        "### creatDate 按周行数（周一至周日，只列有数据的周）",
        _table(["周区间", "行数"], dates["creatDate_weekly_counts"].items()),
    ])
    parts.extend([
        "### 车龄（年）", dates["age_years"]["definition"],
        f"有效日期配对数：{dates['age_years']['valid_pair_count']}",
        _table(["分位数", "年"], dates["age_years"]["quantiles"].items()),
        "### 最近时间窗口（已确认口径）",
        f"基准：最大有效 creatDate = {dates['recent_windows']['reference_date']}。",
        "最后 90 天为 [T−89天, T]；最后一个自然季度为季度结束日 ≤ T 的最近完整季度；"
        "同时统计 T 所在季度的季度初至 T。三个区间均含两端，无效日期不参与。"
        "若没有有效 creatDate，基准、边界和行数为 null，无法计算。",
    ])
    window_labels = {"last_90_days": "最后 90 天", "last_calendar_quarter": "最后一个完整自然季度",
                     "current_quarter_to_date": "T 所在季度截至 T"}
    parts.append(_table(["窗口", "起始日期（含）", "结束日期（含）", "行数"],
                        [(label, dates["recent_windows"][key]["start"],
                          dates["recent_windows"][key]["end"], dates["recent_windows"][key]["rows"])
                         for key, label in window_labels.items()]))
    parts.append("## 类别字段")
    for name, counts in summary["categories"].items():
        parts.extend([f"### {name}", _table(["取值", "计数"],
                     [(item["value"], item["count"]) for item in counts]) if counts is not None else "列不存在。"])
    for name, info in summary["top_categories"].items():
        parts.append(f"### {name}")
        if info is None:
            parts.append("列不存在。")
        else:
            parts.extend([f"唯一值数：{info['unique_count']}；以下为频次前 10 项（含缺失）。",
                          _table(["取值", "计数"], [(item["value"], item["count"]) for item in info["top_10"]])])
    parts.append("## 数值字段（kilometer：万公里）")
    for name in ("power", "kilometer", "price"):
        info = summary["numeric"][name]
        parts.append(f"### {name}")
        if info is None:
            parts.append("列不存在。")
        else:
            parts.extend([_table(["describe 指标", "值"], info["describe"].items()),
                          _table(["分位数", "值"], info["quantiles"].items()),
                          f"无法转为数值的非缺失项：{info['non_numeric_count']}。"])
    parts.extend([
        _table(["阈值", "行数"], summary["numeric"]["threshold_counts"].items()),
        "## 匿名特征",
        _table(["特征", "是否存在", "缺失率"], [(name, info["exists"], info["missing_rate"])
               for name, info in summary["anonymous_features"].items()]),
        "## 需要人工决策的问题（只提示，不删除列）",
        "\n".join(f"- {item['message']}" for item in summary["decision_questions"]) or "无",
    ])
    return "\n\n".join(parts) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default=DEFAULT_INPUT, help="空格分隔的训练集路径")
    args = parser.parse_args()
    summary = summarize(load_raw(args.input))
    output = Path("reports")
    output.mkdir(parents=True, exist_ok=True)
    (output / "explore_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    (output / "explore_report.md").write_text(render_markdown(summary), encoding="utf-8")
    print(f"已探查 {summary['row_count']} 行，报告已写入 {output.resolve()}")


if __name__ == "__main__":
    main()
