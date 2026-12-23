"""检测生成：原值桥接、干净里程约束、复用，最后才添加旧版表示和重复上传。"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from data.v2.foundation import portable_uniform, random_streams

INSPECTION_COLUMNS = (
    "inspection_id",
    "vin",
    "inspected_at",
    "odometer",
    "condition_grade",
    "grade_scale",
    "report_version",
    "damage_count",
    "has_structural_damage",
    "inspector_channel",
)


@dataclass
class InspectionResult:
    auction_lots: pd.DataFrame
    inspections: pd.DataFrame
    originals: pd.DataFrame
    duplicate_pairs: pd.DataFrame
    mileage_events: pd.DataFrame
    v1_regressions: pd.DataFrame
    report: dict


def bounded_odometer(
    source, previous_real, previous_clean, days, rate, *, synthetic=False
):
    """里程约束：空值保留；真实回退段使用后读数；正常段累计不降。"""
    if pd.isna(source):
        return np.nan
    if days < 0:
        raise ValueError("inspection anchor must not precede its auction")
    if not synthetic and pd.notna(previous_real) and previous_real > source:
        return float(source)
    candidates = [0.0, source - rate * days]
    if not synthetic and pd.notna(previous_real):
        candidates.append(previous_real)
    if pd.notna(previous_clean):
        candidates.append(previous_clean)
    return float(np.floor(min(source, max(candidates))))


def source_mileage(sales):
    """独立保留相邻行及跨 NULL 的真实回退账，不给整个 VIN 豁免。"""
    ordered = sales.sort_values(["vin", "sale_date", "sale_id"], kind="stable").copy()
    ordered["source_order"] = ordered.groupby("vin", sort=True).cumcount()
    adjacent = ordered.groupby("vin", sort=True).odometer.shift()
    previous_date = ordered.groupby("vin", sort=True).sale_date.shift()
    decrease = ordered.odometer.lt(adjacent)
    known = ordered.loc[ordered.odometer.notna()].copy()
    known["previous_reading"] = known.groupby("vin", sort=True).odometer.shift()
    known["previous_sale_id"] = (
        known.groupby("vin", sort=True).sale_id.shift().astype("Int32")
    )
    known["previous_order"] = known.groupby("vin", sort=True).source_order.shift()
    known["previous_date"] = known.groupby("vin", sort=True).sale_date.shift()
    ledger = known.loc[
        known.odometer.lt(known.previous_reading),
        [
            "vin",
            "previous_sale_id",
            "sale_id",
            "previous_order",
            "source_order",
            "previous_date",
            "sale_date",
            "previous_reading",
            "odometer",
        ],
    ].copy()
    ledger["crosses_null"] = ~ledger.sale_id.isin(ordered.loc[decrease, "sale_id"])
    # 最近前序非空真实里程；包括当前成交缺失时跨过空值找前值。
    ordered["previous_real"] = (
        ordered.groupby("vin", sort=True)
        .odometer.ffill()
        .groupby(ordered.vin, sort=True)
        .shift()
    )
    report = {
        "v1_original_adjacent_regressions": int(decrease.sum()),
        "v1_original_same_day_regressions": int(
            (decrease & ordered.sale_date.eq(previous_date)).sum()
        ),
        "v1_original_later_day_regressions": int(
            (decrease & ordered.sale_date.gt(previous_date)).sum()
        ),
        "v1_nonnull_regressions": len(ledger),
        "v1_cross_null_regressions": int(ledger.crosses_null.sum()),
    }
    return ordered, ledger.reset_index(drop=True), report


def proportion_record(count, total, probability):
    """保留分子分母、相对误差和二项分布标准误，不替换验收界限。"""
    actual = count / total if total else None
    return {
        "count": int(count),
        "total": int(total),
        "expected_probability": float(probability),
        "actual": actual,
        "relative_error": (
            abs(actual / probability - 1) if total and probability else None
        ),
        "binomial_standard_error": (
            float(np.sqrt(probability * (1 - probability) / total)) if total else None
        ),
    }


def ordered_inspection_times(original):
    """按新建报告的上拍顺序校正日期和完整时间；不重新分配代理键。"""
    times = original.inspected_at.copy()
    date_clamped = pd.Series(False, index=original.index)
    seconds_adjusted = pd.Series(False, index=original.index)
    previous_vin, previous_time = None, None
    ordered = original.assign(canonical_vin=original.vin.str.lower()).sort_values(
        ["canonical_vin", "original_order"], kind="stable"
    )
    for row in ordered.itertuples():
        if row.canonical_vin != previous_vin:
            previous_time = None
        corrected = row.inspected_at
        if (
            pd.notna(row.previous_auction)
            and corrected.normalize() < row.previous_auction
        ):
            corrected = row.previous_auction + (corrected - corrected.normalize())
            date_clamped.at[row.Index] = True
        if previous_time is not None and corrected <= previous_time:
            shifted = previous_time + pd.Timedelta(seconds=1)
            if shifted.normalize() != corrected.normalize():
                raise ValueError(
                    f"inspection {row.original_order}: time adjustment crosses calendar day"
                )
            corrected = shifted
            seconds_adjusted.at[row.Index] = True
        if (
            pd.notna(row.previous_auction)
            and corrected.normalize() < row.previous_auction
        ) or corrected.normalize() > row.first_auction:
            raise ValueError(
                f"inspection {row.original_order}: time outside auction date interval"
            )
        times.at[row.Index] = corrected
        previous_vin, previous_time = row.canonical_vin, corrected
    return times, date_clamped, seconds_adjusted


def build_inspections(tables, lot_result, params, rules):
    streams = random_streams(params.seed)
    source, ledger, report = source_mileage(tables["sales"])
    source = source.set_index("sale_id")
    lots = lot_result.auction_lots.copy(deep=True)
    work = lots.merge(lot_result.provenance, on="lot_id", validate="one_to_one")
    work["source_order"] = work.source_sale_id.map(source.source_order)
    work["source_odometer"] = work.source_sale_id.map(source.odometer)
    work["source_grade"] = (
        work.source_sale_id.map(source["condition"]) / params.legacy_grade_factor
    )
    work["previous_real"] = work.source_sale_id.map(source.previous_real)
    anchor = (
        work.loc[work.synthetic & work.status.ne("withdrawn")]
        .groupby("vin", sort=True)
        .auction_date.max()
    )
    work["anchor_date"] = work.terminal_date
    work.loc[work.synthetic, "anchor_date"] = work.loc[work.synthetic, "vin"].map(
        anchor
    )
    # 缺失抽签按稳定 lot_id 顺序，对所有非撤拍上拍执行相同概率。
    work["missing"] = (
        streams["inspection_missing"].random(len(work))
        < params.inspection_missing_share
    )
    work["reuse_draw"] = streams["inspections"].random(len(work))
    work["daily_rate"] = portable_uniform(
        streams["inspections"], *params.pre_inspection_miles_per_day, size=len(work)
    )
    work["grade_noise"] = streams["inspections"].normal(
        0, params.pre_inspection_grade_sd, size=len(work)
    )
    work = work.sort_values(
        ["vin", "auction_date", "source_order", "lot_id"], kind="stable"
    )
    work["previous_auction"] = work.groupby("vin", sort=True).auction_date.shift()
    records, links, reading_rows = [], [], []
    previous_vin = None
    previous_round = None
    previous_lot_date = None
    previous_report = None
    previous_clean = np.nan
    previous_observed = None
    events = []
    reversal_map = {
        vin: group.to_dict("records") for vin, group in ledger.groupby("vin", sort=True)
    }
    for row in work.itertuples(index=False):
        round_key = (row.vin, None if row.synthetic else row.source_sale_id)
        if row.vin != previous_vin:
            previous_clean, previous_observed = np.nan, None
        if round_key != previous_round:
            previous_report, previous_lot_date = None, None
        selected = None
        if row.status != "withdrawn" and not row.missing:
            terminal = row.status in ("sold", "post_sale")
            synthetic_anchor = row.synthetic and row.auction_date == row.anchor_date
            reuse = (
                not terminal
                and not synthetic_anchor
                and previous_report is not None
                and previous_lot_date is not None
                and (row.auction_date - previous_lot_date).days
                <= params.inspection_reuse_window_days
                and row.reuse_draw < params.inspection_reuse_prob
            )
            if reuse:
                selected = previous_report
                reading = records[selected]["odometer"]
            else:
                days = (row.anchor_date - row.auction_date).days
                if terminal or synthetic_anchor:
                    reading = row.source_odometer
                else:
                    reading = bounded_odometer(
                        row.source_odometer,
                        row.previous_real,
                        previous_clean,
                        days,
                        row.daily_rate,
                        synthetic=row.synthetic,
                    )
                grade = row.source_grade
                if not terminal and pd.notna(grade):
                    grade = float(np.clip(grade + row.grade_noise, *params.grade_range))
                selected = len(records)
                records.append(
                    {
                        "vin": row.vin,
                        "odometer": reading,
                        "condition_grade": grade,
                        "first_auction": row.auction_date,
                        "seller_id": row.seller_id,
                        "original_order": selected,
                        "previous_auction": row.previous_auction,
                    }
                )
            links.append((row.lot_id, selected))
            previous_report = selected
            if pd.notna(reading):
                if (
                    previous_observed is not None
                    and reading < previous_observed["reading"]
                ):
                    # 必须列出跨越的原始回退条目，不按 VIN 一概放行。
                    explanations = (
                        []
                        if row.synthetic
                        else [
                            int(item["sale_id"])
                            for item in reversal_map.get(row.vin, [])
                            if previous_observed["source_order"]
                            <= item["source_order"]
                            <= row.source_order
                            and previous_observed["reading"] <= item["previous_reading"]
                            and reading >= row.source_odometer
                        ]
                    )
                    events.append(
                        {
                            "vin": row.vin,
                            "previous_lot_id": previous_observed["lot_id"],
                            "lot_id": row.lot_id,
                            "previous_reading": previous_observed["reading"],
                            "reading": reading,
                            "v1_regression_sale_ids": explanations,
                            "origin": "v1" if explanations else "generated",
                        }
                    )
                previous_clean = reading
                previous_observed = {
                    "reading": reading,
                    "lot_id": row.lot_id,
                    "source_order": row.source_order,
                }
            reading_rows.append(
                {
                    "lot_id": row.lot_id,
                    "original_order": selected,
                    "odometer": reading,
                    "anchor": synthetic_anchor,
                    "synthetic": row.synthetic,
                }
            )
        previous_vin, previous_round, previous_lot_date = (
            row.vin,
            round_key,
            row.auction_date,
        )
    original = pd.DataFrame(records)
    if original.empty:
        raise ValueError(
            "no inspections available; input and inspection_missing_share produce an empty inspection population"
        )
    lead_weights = np.asarray(params.inspect_lead_days_weights, dtype=float)
    lead = streams["inspection_times"].choice(
        len(lead_weights), size=len(original), p=lead_weights / lead_weights.sum()
    )
    hours = portable_uniform(
        streams["inspection_times"], *params.inspect_hour_range, size=len(original)
    )
    original["inspected_at"] = (
        original.first_auction
        - pd.to_timedelta(lead, unit="D")
        + pd.to_timedelta(hours, unit="h")
    ).dt.floor("s")
    grade_median = original.condition_grade.median()
    miles_median = original.odometer.median()
    if pd.isna(grade_median) or pd.isna(miles_median):
        raise ValueError(
            "inspection damage probabilities require at least one non-null grade and odometer"
        )
    grade = original.condition_grade.fillna(grade_median).to_numpy()
    miles = original.odometer.fillna(miles_median).to_numpy()
    original["damage_count"] = (
        streams["inspection_damage"]
        .poisson(
            params.damage_poisson_base
            + params.damage_grade_slope * (params.grade_range[1] - grade)
        )
        .astype("int32")
    )
    score = (
        params.structural_intercept
        + params.structural_grade_slope * (params.structural_grade_reference - grade)
        + params.structural_odometer_slope * miles
    )
    structural_p = 1 / (1 + np.exp(-score))
    original["has_structural_damage"] = (
        streams["inspection_damage"].random(len(original)) < structural_p
    )
    types = original.seller_id.map(tables["sellers"].set_index("seller_id").seller_type)
    mix = {
        r.seller_type: [r.onsite, r.mobile, r.third_party]
        for r in rules.inspector_channel_mix
    }
    draws = streams["inspection_channels"].random(len(original))
    cumulative = np.cumsum(np.array([mix[kind] for kind in types]), axis=1)
    original["inspector_channel"] = np.array(["onsite", "mobile", "third_party"])[
        (draws[:, None] > cumulative).sum(axis=1)
    ]
    # 里程干净值全部生成完毕后，才添加旧版表示和重复上传。
    legacy_eligible = original.first_auction.lt(pd.Timestamp(params.legacy_cutoff))
    legacy = legacy_eligible & (
        streams["inspection_legacy"].random(len(original))
        < params.legacy_share_before_cutoff
    )
    original["grade_scale"] = np.where(legacy, "50pt", "5pt")
    original["report_version"] = np.where(legacy, "legacy", "v2")
    original.loc[legacy, "condition_grade"] *= params.legacy_grade_factor
    original.loc[legacy, "vin"] = original.loc[legacy, "vin"].str.upper()
    duplicate_count = round(len(original) * params.duplicate_upload_share)
    duplicate_indices = streams["inspection_duplicates"].choice(
        len(original), size=duplicate_count, replace=False
    )
    duplicates = original.iloc[duplicate_indices].copy()
    duplicates["original_order"] = np.arange(
        len(original), len(original) + duplicate_count
    )
    combined = (
        pd.concat([original, duplicates], ignore_index=True)
        .sort_values(["inspected_at", "vin", "original_order"], kind="stable")
        .reset_index(drop=True)
    )
    combined["inspection_id"] = np.arange(1, len(combined) + 1, dtype="int32")
    ids = combined.set_index("original_order").inspection_id
    # 编号按原始抽样时间分配后冻结；日期及完整时间修订不改变上拍引用。
    original["raw_inspected_at"] = original.inspected_at
    original["inspected_at"], date_clamped, seconds_adjusted = ordered_inspection_times(
        original
    )
    original["date_clamped"] = date_clamped
    original["seconds_adjusted"] = seconds_adjusted
    corrected_times = original.set_index("original_order").inspected_at
    combined["inspected_at"] = combined.original_order.map(corrected_times)
    duplicate_times = pd.Series(
        corrected_times.loc[duplicate_indices].to_numpy(),
        index=duplicates.original_order,
    )
    copies = combined.original_order.isin(duplicates.original_order)
    combined.loc[copies, "inspected_at"] = combined.loc[copies, "original_order"].map(
        duplicate_times
    )
    references = pd.DataFrame(links, columns=["lot_id", "original_order"])
    references["inspection_id"] = references.original_order.map(ids)
    lots["inspection_id"] = lots.lot_id.map(
        references.set_index("lot_id").inspection_id
    ).astype("Int32")
    duplicate_pairs = pd.DataFrame(
        {
            "original_inspection_id": ids.loc[duplicate_indices].to_numpy(),
            "duplicate_inspection_id": ids.loc[duplicates.original_order].to_numpy(),
        }
    )
    original_audit = original[
        [
            "original_order",
            "first_auction",
            "previous_auction",
            "raw_inspected_at",
            "date_clamped",
            "seconds_adjusted",
        ]
    ].copy()
    original_audit["inspection_id"] = original_audit.original_order.map(ids)
    events = pd.DataFrame(
        events,
        columns=[
            "vin",
            "previous_lot_id",
            "lot_id",
            "previous_reading",
            "reading",
            "v1_regression_sale_ids",
            "origin",
        ],
    )
    eligible_lots = lots.status.ne("withdrawn")
    deals = lots.status.isin(["sold", "post_sale"])
    report.update(
        {
            "original_inspections": len(original),
            "duplicate_uploads": duplicate_count,
            "inspection_dates_clamped": int(date_clamped.sum()),
            "inspection_times_adjusted": int(seconds_adjusted.sum()),
            "legacy_originals": int(legacy.sum()),
            "legacy_eligible_originals": int(legacy_eligible.sum()),
            "damage_grade_median": float(grade_median),
            "damage_odometer_median": float(miles_median),
            "reused_lots": len(links) - len(original),
            "attributed_v1_inspection_regressions": int(events.origin.eq("v1").sum()),
            "generated_inspection_regressions": int(
                events.origin.eq("generated").sum()
            ),
            "injected_odometer_regressions": 0,
            "proportions": {
                "E2_all": proportion_record(
                    (eligible_lots & lots.inspection_id.isna()).sum(),
                    eligible_lots.sum(),
                    params.inspection_missing_share,
                ),
                "E2_deal": proportion_record(
                    (deals & lots.inspection_id.isna()).sum(),
                    deals.sum(),
                    params.inspection_missing_share,
                ),
                "E3": proportion_record(
                    duplicate_count, len(original), params.duplicate_upload_share
                ),
                "E5": proportion_record(
                    legacy.sum(),
                    legacy_eligible.sum(),
                    params.legacy_share_before_cutoff,
                ),
            },
        }
    )
    return InspectionResult(
        lots,
        combined[list(INSPECTION_COLUMNS)],
        original_audit,
        duplicate_pairs,
        events,
        ledger,
        report,
    )
