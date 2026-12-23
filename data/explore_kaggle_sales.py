"""只读探查 Kaggle 二手车成交数据 car_prices.csv，生成 JSON 和中文 Markdown 报告。"""

import argparse
import json
from pathlib import Path

import pandas as pd

# 复用天池版的通用函数，口径保持一致（v3）。
from explore_tianchi import (
    NUMERIC_QUANTILES, _drop_reason, _frequencies, _json_safe, _quantiles, _recent_windows, _table,
)


DEFAULT_INPUT = "data/raw/car_prices.csv"
CATEGORY_COLUMNS = ("make", "model", "trim", "body", "transmission", "state", "color", "interior", "seller")
CASE_VARIANT_COLUMNS = ("make", "body", "transmission")
NUMERIC_COLUMNS = ("year", "condition", "odometer", "mmr", "sellingprice")


def load_raw(path):
    """按逗号分隔读取，不写入原始文件。"""
    return pd.read_csv(path)


def parse_saledate(series):
    """解析形如 "Tue Dec 16 2014 12:30:00 GMT-0800 (PST)" 的日期，只取日期部分。

    返回解析结果、无效数量及前五个无效原值；缺失（原值为空）不算无效，另行统计。
    """
    # 取出 "Dec 16 2014" 这一段，时间和时区直接忽略。
    date_text = series.astype("string").str.extract(r"^[A-Za-z]{3} ([A-Za-z]{3} \d{1,2} \d{4})\b")[0]
    parsed = pd.to_datetime(date_text, format="%b %d %Y", errors="coerce")
    invalid = parsed.isna() & series.notna()
    return parsed, int(invalid.sum()), series.loc[invalid].head(5).tolist()


def _date_distribution(dates, questions):
    """跨度、1%/99% 分位、集中跨度、按月/按周计数及相关提示，口径与天池版一致。"""
    result = {"span_days": None, "p1": None, "p99": None, "concentrated_span_days": None,
              "monthly_counts": {}, "weekly_counts": {}}
    if not dates.notna().any():
        return result
    span = int((dates.max() - dates.min()).days)
    # 1%/99% 分位取数据中实际出现的日期（nearest），两者之差为集中跨度。
    p1, p99 = dates.quantile([0.01, 0.99], interpolation="nearest")
    concentrated = int((p99 - p1).days)
    result.update(
        span_days=span, p1=p1, p99=p99, concentrated_span_days=concentrated,
        monthly_counts=dates.dt.to_period("M").value_counts().sort_index().to_dict(),
        # W-SUN 表示周一至周日；value_counts 只会列出有数据的周。
        weekly_counts=dates.dt.to_period("W-SUN").value_counts().sort_index().to_dict(),
    )
    if concentrated < 90:
        questions.append({"kind": "short_saledate_span", "days": concentrated,
                          "message": f"saledate 集中跨度（99% 分位 − 1% 分位）仅 {concentrated} 天，"
                                     "不足 90 天，请确认时间分析适用性。"})
    if span - concentrated > 30:
        questions.append({"kind": "outlier_dates", "days": span - concentrated,
                          "message": f"saledate 总跨度 {span} 天比集中跨度 {concentrated} 天多 "
                                     f"{span - concentrated} 天，存在离群日期，请确认处理方案。"})
    return result


def _case_variants(series):
    """按小写归并取值，列出每组的原始写法个数，例如 "BMW" 和 "bmw" 算同一组的 2 个写法。"""
    values = series.dropna().astype(str)
    groups = values.groupby(values.str.lower())
    table = pd.DataFrame({"variants": groups.unique(), "rows": groups.size()})
    table = table.sort_values("rows", ascending=False)
    return {
        "unique_count": int(values.nunique()),
        "unique_count_ignoring_case": len(table),
        "groups": [
            {"value": key, "variant_count": len(row.variants), "variants": sorted(row.variants),
             "rows": int(row.rows)}
            for key, row in table.iterrows()
        ],
    }


def summarize(df):
    """计算探查统计；仅操作内存中的视图，不清洗或改写输入。"""
    rows = len(df)
    summary = {"row_count": rows, "columns": {}, "dates": {}, "top_categories": {},
               "case_variants": {}, "numeric": {}, "price_to_mmr": {}, "decision_questions": []}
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

    if "saledate" in df:
        dates, invalid_count, examples = parse_saledate(df["saledate"])
        missing_count = int(df["saledate"].isna().sum())
        summary["dates"]["saledate"] = {
            "exists": True, "raw_dtype": str(df["saledate"].dtype),
            "parsed_min": dates.min(), "parsed_max": dates.max(),
            "valid_count": int(dates.notna().sum()), "missing_count": missing_count,
            "invalid_count": invalid_count, "invalid_examples": examples,
        }
        if missing_count:
            questions.append({"kind": "missing_date", "column": "saledate", "count": missing_count,
                              "message": f"saledate 有 {missing_count} 行缺失日期，请确认处理方案。"})
        if invalid_count:
            questions.append({"kind": "invalid_date", "column": "saledate", "count": invalid_count,
                              "message": f"saledate 有 {invalid_count} 行无效日期，请确认处理方案。"})
    else:
        dates = pd.Series(dtype="datetime64[ns]")
        summary["dates"]["saledate"] = {"exists": False}
        questions.append({"kind": "missing_column", "column": "saledate",
                          "message": "缺少 saledate，无法完成相关日期统计。"})
    summary["dates"]["distribution"] = _date_distribution(dates, questions)
    summary["dates"]["recent_windows"] = _recent_windows(dates)

    for column in CATEGORY_COLUMNS:
        summary["top_categories"][column] = {
            "unique_count": int(df[column].nunique()), "top_10": _frequencies(df[column], 10)
        } if column in df else None
    for column in CASE_VARIANT_COLUMNS:
        summary["case_variants"][column] = _case_variants(df[column]) if column in df else None

    numeric = {}
    for column in NUMERIC_COLUMNS:
        if column not in df:
            summary["numeric"][column] = None
            continue
        numeric[column] = pd.to_numeric(df[column], errors="coerce")
        summary["numeric"][column] = {
            "describe": numeric[column].describe().to_dict(),
            "quantiles": _quantiles(numeric[column], NUMERIC_QUANTILES),
            "non_numeric_count": int((df[column].notna() & numeric[column].isna()).sum()),
        }

    if "mmr" in numeric and "sellingprice" in numeric:
        mmr = numeric["mmr"]
        # mmr 为 0 或缺失时比值没有意义，不参与分位数计算。
        ratio = (numeric["sellingprice"] / mmr).where(mmr.ne(0) & mmr.notna())
        summary["price_to_mmr"] = {
            "valid_count": int(ratio.notna().sum()),
            "quantiles": _quantiles(ratio, NUMERIC_QUANTILES),
            "mmr_eq_0": int(mmr.eq(0).sum()),
            "mmr_missing": int(mmr.isna().sum()),
            "mmr_eq_0_or_missing": int((mmr.eq(0) | mmr.isna()).sum()),
        }
    else:
        summary["price_to_mmr"] = None
    return _json_safe(summary)


def render_markdown(summary):
    """将统计字典渲染为报告，不读取数据或修改统计值。"""
    dates = summary["dates"]
    distribution = dates["distribution"]
    windows = dates["recent_windows"]
    parts = [
        "# Kaggle 二手车成交数据（car_prices.csv）探查报告",
        f"总行数：{summary['row_count']}。只读原始文件，逗号分隔。",
        "缺失率使用 0–1 比例；唯一值数不含缺失，频次统计含缺失。",
        "## 基本信息",
        _table(["列名", "dtype", "缺失率", "唯一值数"],
               [(name, info["dtype"], info["missing_rate"], info["unique_count"])
                for name, info in summary["columns"].items()]),
        "## 日期分析（saledate）",
        "只取日期部分，忽略时间和时区，日期格式为 YYYY-MM-DD。"
        "缺失（原值为空）与无效（有值但无法解析）分开计数；无效示例保留原值。",
        _table(["指标", "值"], dates["saledate"].items()),
        f"saledate 总跨度（天）：{distribution['span_days']}（最大有效日期减最小有效日期，不加 1）。",
        f"saledate 主要集中区间：1% 分位 {distribution['p1']} 至 99% 分位 {distribution['p99']}；"
        f"集中跨度（天）：{distribution['concentrated_span_days']}（99% 分位减 1% 分位）。",
        "### saledate 按月行数",
        _table(["月份", "行数"], distribution["monthly_counts"].items()),
        "### saledate 按周行数（周一至周日，只列有数据的周）",
        _table(["周区间", "行数"], distribution["weekly_counts"].items()),
        "### 最近时间窗口（已确认口径）",
        f"基准：最大有效 saledate = {windows['reference_date']}。",
        "最后 90 天为 [T−89天, T]；最后一个自然季度为季度结束日 ≤ T 的最近完整季度；"
        "同时统计 T 所在季度的季度初至 T。三个区间均含两端，无效日期不参与。"
        "若没有有效 saledate，基准、边界和行数为 null，无法计算。",
    ]
    window_labels = {"last_90_days": "最后 90 天", "last_calendar_quarter": "最后一个完整自然季度",
                     "current_quarter_to_date": "T 所在季度截至 T"}
    parts.append(_table(["窗口", "起始日期（含）", "结束日期（含）", "行数"],
                        [(label, windows[key]["start"], windows[key]["end"], windows[key]["rows"])
                         for key, label in window_labels.items()]))

    parts.append("## 类别字段")
    for name, info in summary["top_categories"].items():
        parts.append(f"### {name}")
        if info is None:
            parts.append("列不存在。")
        else:
            parts.extend([f"唯一值数：{info['unique_count']}；以下为频次前 10 项（含缺失）。",
                          _table(["取值", "计数"], [(item["value"], item["count"]) for item in info["top_10"]])])

    parts.extend(["## 大小写变体",
                  "按小写归并后统计每组的原始写法个数；写法个数大于 1 表示同一取值存在大小写不同的写法。"])
    for name, info in summary["case_variants"].items():
        parts.append(f"### {name}")
        if info is None:
            parts.append("列不存在。")
        else:
            parts.extend([f"原始唯一值数：{info['unique_count']}；忽略大小写后：{info['unique_count_ignoring_case']}。",
                          _table(["小写取值", "写法个数", "原始写法", "行数"],
                                 [(group["value"], group["variant_count"], group["variants"], group["rows"])
                                  for group in info["groups"]])])

    parts.append("## 数值字段")
    for name, info in summary["numeric"].items():
        parts.append(f"### {name}")
        if info is None:
            parts.append("列不存在。")
        else:
            parts.extend([_table(["describe 指标", "值"], info["describe"].items()),
                          _table(["分位数", "值"], info["quantiles"].items()),
                          f"无法转为数值的非缺失项：{info['non_numeric_count']}。"])

    parts.append("## sellingprice / mmr")
    ratio = summary["price_to_mmr"]
    if ratio is None:
        parts.append("缺少 sellingprice 或 mmr，无法计算。")
    else:
        parts.extend([
            f"mmr 为 0 或缺失的行不参与比值计算；参与计算的行数：{ratio['valid_count']}。",
            _table(["分位数", "比值"], ratio["quantiles"].items()),
            _table(["指标", "行数"], [("mmr = 0", ratio["mmr_eq_0"]), ("mmr 缺失", ratio["mmr_missing"]),
                                     ("mmr 为 0 或缺失", ratio["mmr_eq_0_or_missing"])]),
        ])
    parts.extend([
        "## 需要人工决策的问题（只提示，不删除列）",
        "\n".join(f"- {item['message']}" for item in summary["decision_questions"]) or "无",
    ])
    return "\n\n".join(parts) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default=DEFAULT_INPUT, help="逗号分隔的 car_prices.csv 路径")
    args = parser.parse_args()
    summary = summarize(load_raw(args.input))
    output = Path("reports")
    output.mkdir(parents=True, exist_ok=True)
    (output / "explore_kaggle_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    (output / "explore_kaggle_report.md").write_text(render_markdown(summary), encoding="utf-8")
    print(f"已探查 {summary['row_count']} 行，报告已写入 {output.resolve()}")


if __name__ == "__main__":
    main()
