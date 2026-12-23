"""车辆与上拍内存生成；不写核心表数据库。"""

from dataclasses import dataclass
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from data.v2.config import load_params
from data.v2.foundation import portable_uniform, random_streams, table_hash

ATTRIBUTES = (
    "year",
    "make",
    "model",
    "trim",
    "body_type",
    "transmission",
    "color",
    "interior",
)
LOT_COLUMNS = (
    "lot_id",
    "vin",
    "inspection_id",
    "seller_id",
    "state",
    "auction_date",
    "run_number",
    "mmr",
    "reserve_price",
    "start_price",
    "high_bid",
    "bid_count",
    "status",
)
# VIN 校验使用标准字符映射和位置权重，属于格式定义，不是业务参数。
VIN_ALPHABET = "0123456789abcdefghjklmnprstuvwxyz"
VIN_VALUES = dict(
    zip(
        "0123456789abcdefghjklmnprstuvwxyz",
        (
            0,
            1,
            2,
            3,
            4,
            5,
            6,
            7,
            8,
            9,
            1,
            2,
            3,
            4,
            5,
            6,
            7,
            8,
            1,
            2,
            3,
            4,
            5,
            7,
            9,
            2,
            3,
            4,
            5,
            6,
            7,
            8,
            9,
        ),
    )
)
VIN_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)


@dataclass
class LotsResult:
    vehicles: pd.DataFrame
    auction_lots: pd.DataFrame
    # 以下为内存审计，不增加业务表字段，不建立宽视图。
    provenance: pd.DataFrame
    synthetic_vins: pd.DataFrame
    report: dict


def no_sale_probabilities(sales, sellers, params):
    """缺失评分只在概率计算中回退，不修改输入列。"""
    grades = sales["condition"] / params.legacy_grade_factor
    missing = int(grades.isna().sum())
    median = float(grades.dropna().median()) if grades.notna().any() else None
    fallback = params.no_sale_grade_reference if median is None else median
    effective = grades.fillna(fallback)
    price = sales.selling_price.to_numpy(dtype=float)
    mmr = sales.mmr.to_numpy(dtype=float)
    ratio = np.divide(price, mmr, out=np.ones(len(sales)), where=mmr != 0)
    types = sales.seller_id.map(sellers.set_index("seller_id").seller_type)
    probabilities = np.clip(
        params.no_sale_base
        + params.no_sale_ratio_slope * np.maximum(0, 1 - ratio)
        + params.no_sale_grade_slope
        * np.maximum(0, params.no_sale_grade_reference - effective)
        + params.no_sale_dealer_addition * (types == "dealer"),
        0,
        params.no_sale_cap,
    )
    return (
        np.asarray(probabilities),
        ratio,
        {
            "condition_missing_rows": missing,
            "condition_grade_median": median,
            "condition_grade_probability_fallback": float(fallback),
        },
    )


def real_vehicles(sales):
    """各属性独立取非空众数，并列由该值最早 sale_id 决定。"""
    ordered = sales.sort_values("sale_id", kind="stable")
    vehicles = pd.DataFrame({"vin": sorted(ordered.vin.unique())}).set_index("vin")
    conflicts = set()
    by_attribute = {}
    for attribute in ATTRIBUTES:
        nonnull = ordered.loc[ordered[attribute].notna(), ["vin", attribute, "sale_id"]]
        counts = (
            nonnull.groupby(["vin", attribute], sort=True, observed=True)
            .agg(count=("sale_id", "size"), first=("sale_id", "min"))
            .reset_index()
        )
        distinct = counts.groupby("vin", sort=True).size()
        conflicting = distinct.index[distinct > 1]
        conflicts.update(conflicting.tolist())
        by_attribute[attribute] = len(conflicting)
        winners = counts.sort_values(
            ["vin", "count", "first"], ascending=[True, False, True], kind="stable"
        ).drop_duplicates("vin")
        vehicles[attribute] = winners.set_index("vin")[attribute]
    vehicles = vehicles.reset_index()
    vehicles["year"] = vehicles.year.astype("Int32")
    return vehicles, {
        "attribute_conflict_vins": len(conflicts),
        "attribute_conflicts": by_attribute,
    }


def vin_check_digit(vin):
    total = sum(VIN_VALUES[letter] * weight for letter, weight in zip(vin, VIN_WEIGHTS))
    remainder = total % 11
    return "x" if remainder == 10 else str(remainder)


def synthetic_vehicles(sales, real, params, rng):
    count = round(
        len(real)
        * params.final_unsold_vehicle_ratio
        / (1 - params.final_unsold_vehicle_ratio)
    )
    source = (
        sales.sort_values("sale_id", kind="stable")
        .iloc[rng.integers(0, len(sales), size=count)]
        .copy()
    )
    used = set(real.vin)
    vins = []
    for _ in range(count):
        while True:
            letters = rng.choice(list(VIN_ALPHABET), size=len(VIN_WEIGHTS)).tolist()
            letters[8] = vin_check_digit(letters)
            vin = "".join(letters)
            if vin not in used:
                used.add(vin)
                vins.append(vin)
                break
    vehicles = source[list(ATTRIBUTES)].reset_index(drop=True)
    vehicles.insert(0, "vin", pd.Series(vins, dtype="str"))
    vehicles["year"] = vehicles.year.astype("Int32")
    source = source.reset_index(drop=True)
    source["synthetic_vin"] = vins
    return vehicles, source


def _price_fields(lots, prices, params, rng):
    """按最终状态赋价；撤拍的 mmr 和全部价格字段也置空。"""
    size = len(lots)
    reserve = np.full(size, np.nan)
    high = np.full(size, np.nan)
    start = np.full(size, np.nan)
    bids = np.zeros(size, dtype=np.int32)
    sold = lots.status.eq("sold").to_numpy()
    post = lots.status.eq("post_sale").to_numpy()
    failed = lots.status.isin(["no_sale", "pending"]).to_numpy()
    for mask, reserve_bounds, high_bounds, poisson, post_sale in (
        (sold, params.sold_reserve_ratio, None, None, False),
        (
            post,
            params.post_sale_reserve_ratio,
            params.post_sale_high_bid_ratio,
            params.post_sale_bid_poisson,
            True,
        ),
        (
            failed,
            params.no_sale_reserve_ratio,
            params.no_sale_high_bid_ratio,
            params.no_sale_bid_poisson,
            False,
        ),
    ):
        count = int(mask.sum())
        reserve[mask] = prices[mask] * portable_uniform(
            rng, *reserve_bounds, size=count
        )
        if high_bounds is None:
            high[mask] = prices[mask]
            bids[mask] = 1 + rng.poisson(
                params.sold_bid_poisson_base
                + params.sold_bid_premium_addition
                * (prices[mask] > lots.mmr.to_numpy()[mask])
            )
        else:
            base = prices[mask] if post_sale else reserve[mask]
            high[mask] = base * portable_uniform(rng, *high_bounds, size=count)
            bids[mask] = rng.poisson(poisson, size=count) + int(post_sale)
        start[mask] = (
            np.floor(
                reserve[mask]
                * portable_uniform(rng, *params.start_reserve_ratio, size=count)
                / params.start_price_rounding
            )
            * params.start_price_rounding
        )
    no_reserve = sold & (rng.random(size) < params.no_reserve_share)
    reserve[no_reserve] = np.nan
    start[no_reserve] = (
        np.floor(
            prices[no_reserve]
            * portable_uniform(
                rng, *params.no_reserve_start_ratio, size=int(no_reserve.sum())
            )
            / params.start_price_rounding
        )
        * params.start_price_rounding
    )
    no_bid = lots.status.eq("no_sale").to_numpy() & (
        rng.random(size) < params.no_bid_share
    )
    high[no_bid] = np.nan
    bids[no_bid] = 0
    lots["reserve_price"], lots["start_price"], lots["high_bid"], lots["bid_count"] = (
        reserve,
        start,
        high,
        bids,
    )
    lots.loc[lots.status.eq("withdrawn"), "mmr"] = np.nan
    # 只规范合成金额的表示；成交上拍的真实估值和落槌最高价逐值保留。
    lots[["reserve_price", "start_price"]] = lots[
        ["reserve_price", "start_price"]
    ].round(params.money_decimal_places)
    lots.loc[~sold, "high_bid"] = lots.loc[~sold, "high_bid"].round(
        params.money_decimal_places
    )
    generated_mmr = ~lots.status.isin(["sold", "post_sale"])
    lots.loc[generated_mmr, "mmr"] = lots.loc[generated_mmr, "mmr"].round(
        params.money_decimal_places
    )


def build_lots(tables, params=None):
    """返回两张业务表及独立审计对象；不生成检测、成交或核心表数据库。"""
    started = time.perf_counter()
    params = load_params() if params is None else params
    streams = random_streams(params.seed)
    sales = (
        tables["sales"]
        .sort_values(["vin", "sale_date", "sale_id"], kind="stable")
        .reset_index(drop=True)
    )
    meta = tables["meta"].set_index("key").value.to_dict()
    minimum, maximum = pd.Timestamp(meta["data_min_date"]), pd.Timestamp(
        meta["data_max_date"]
    )
    probabilities, ratio, report = no_sale_probabilities(
        sales, tables["sellers"], params
    )
    real, conflicts = real_vehicles(sales)
    report.update(conflicts)
    synthetic, sources = synthetic_vehicles(
        sales, real, params, streams["synthetic_vehicles"]
    )
    previous = sales.groupby("vin", sort=True).sale_date.shift()
    day = sales.sale_date.to_numpy(dtype="datetime64[D]").astype(np.int64)
    boundary = previous.to_numpy(dtype="datetime64[D]").astype(np.int64)
    same_day = sales.duplicated(["vin", "sale_date"], keep=False).to_numpy()
    minimum_day, maximum_day = minimum.to_numpy().astype("datetime64[D]").astype(
        np.int64
    ), maximum.to_numpy().astype("datetime64[D]").astype(np.int64)
    calendars = {
        state: np.unique(
            group.sale_date.to_numpy(dtype="datetime64[D]").astype(np.int64)
        )
        for state, group in sales.groupby("state", sort=True)
    }
    states = {
        state: np.flatnonzero(sales.state.eq(state).to_numpy())
        for state in sorted(calendars)
    }
    post = (day <= maximum_day - params.post_sale_window_days) & (
        streams["post_sale"].random(len(sales))
        < params.post_sale_base + params.post_sale_slope * np.maximum(0, 1 - ratio)
    )
    base = sales[["vin", "seller_id", "state", "mmr"]].copy()
    base["auction_date"] = sales.sale_date
    base["status"] = np.where(post, "post_sale", "sold")
    base["_sale_id"] = sales.sale_id
    base["_source_id"] = sales.sale_id
    base["_price"] = sales.selling_price
    base["_boundary"] = previous
    base["_terminal_date"] = sales.sale_date
    base["_synthetic"] = False
    pieces = [base]
    active = ~same_day
    retained_dates = []
    for k in range(1, params.max_pre_lots + 1):
        active &= streams["pre_lots"].random(len(sales)) < probabilities
        gaps = streams["pre_lots"].integers(
            params.pre_lot_gap_days[0], params.pre_lot_gap_days[1] + 1, size=len(sales)
        )
        targets = day - k * gaps
        snapped = np.full(len(sales), minimum_day - 1, dtype=np.int64)
        for state in sorted(states):
            indices = states[state]
            calendar = calendars[state]
            positions = np.searchsorted(calendar, targets[indices], side="right") - 1
            valid = positions >= 0
            snapped[indices[valid]] = calendar[positions[valid]]
        active &= (snapped > boundary) & (snapped >= minimum_day) & (snapped < day)
        for prior in retained_dates:
            active &= snapped != prior
        retained_dates.append(np.where(active, snapped, minimum_day - 1))
        chosen = np.flatnonzero(active)
        pre = base.iloc[chosen].copy()
        pre["auction_date"] = pd.to_datetime(snapped[chosen], unit="D")
        pre["status"] = np.where(
            streams["withdrawals"].random(len(chosen))
            < params.withdraw_share_of_pre_lots,
            "withdrawn",
            "no_sale",
        )
        weeks = (
            sales.sale_date.iloc[chosen].to_numpy() - pre.auction_date.to_numpy()
        ) / np.timedelta64(1, "W")
        pre["mmr"] = pre.mmr.to_numpy() * (1 + params.pre_lot_mmr_weekly_growth * weeks)
        pieces.append(pre)
    # 最终未售出车按州内日历均匀抽取可用日期，间距不满足时减少次数。
    unsold_rows = []
    for row in sources.itertuples(index=False):
        count = int(
            streams["unsold_lots"].integers(
                params.unsold_lot_count_range[0], params.unsold_lot_count_range[1] + 1
            )
        )
        candidates = streams["unsold_lots"].permutation(calendars[row.state])
        chosen = []
        for candidate in candidates:
            if all(
                abs(int(candidate) - prior) >= params.unsold_min_gap_days
                for prior in chosen
            ):
                chosen.append(int(candidate))
                if len(chosen) == count:
                    break
        for chosen_day in sorted(chosen):
            status = (
                "pending"
                if chosen_day >= maximum_day - params.pending_window_days
                else "no_sale"
            )
            if streams["withdrawals"].random() < params.withdraw_share_of_pre_lots:
                status = "withdrawn"
            unsold_rows.append(
                {
                    "vin": row.synthetic_vin,
                    "seller_id": row.seller_id,
                    "state": row.state,
                    "mmr": row.mmr
                    * portable_uniform(
                        streams["unsold_lots"], *params.unsold_mmr_ratio
                    ),
                    "auction_date": pd.Timestamp(chosen_day, unit="D"),
                    "status": status,
                    "_sale_id": None,
                    "_source_id": row.sale_id,
                    "_price": row.selling_price,
                    "_boundary": pd.NaT,
                    "_terminal_date": pd.NaT,
                    "_synthetic": True,
                }
            )
    if unsold_rows:
        pieces.append(pd.DataFrame(unsold_rows))
    lots = pd.concat(pieces, ignore_index=True)
    lots["_sequence"] = np.arange(len(lots))
    lots = lots.sort_values(
        ["vin", "_sale_id", "auction_date", "_sequence"],
        kind="stable",
        na_position="last",
    )
    lots["run_number"] = (
        lots.groupby(["vin", "_sale_id"], sort=True, dropna=False).cumcount() + 1
    )
    lots = lots.sort_values(
        ["auction_date", "vin", "run_number", "_sequence"], kind="stable"
    ).reset_index(drop=True)
    lots["lot_id"] = np.arange(1, len(lots) + 1, dtype=np.int32)
    lots["inspection_id"] = pd.Series(pd.NA, index=lots.index, dtype="Int32")
    lots["seller_id"] = lots.seller_id.astype("int32")
    lots["run_number"] = lots.run_number.astype("int32")
    _price_fields(lots, lots._price.to_numpy(dtype=float), params, streams["prices"])
    provenance = lots[
        [
            "lot_id",
            "_sale_id",
            "_source_id",
            "_boundary",
            "_terminal_date",
            "_synthetic",
            "_sequence",
        ]
    ].copy()
    provenance.columns = [
        "lot_id",
        "sale_id",
        "source_sale_id",
        "boundary",
        "terminal_date",
        "synthetic",
        "source_sequence",
    ]
    provenance["sale_id"] = provenance.sale_id.astype("Int32")
    vehicles = (
        pd.concat([real, synthetic], ignore_index=True)
        .sort_values("vin", kind="stable")
        .reset_index(drop=True)
    )
    first_seen = lots.groupby("vin", sort=True).auction_date.min()
    vehicles["first_seen_date"] = vehicles.vin.map(first_seen)
    lots = lots[list(LOT_COLUMNS)]
    by_id = tables["sales"].sort_values(["vin", "sale_id"], kind="stable")
    reversals = int(
        (by_id.groupby("vin", sort=True).sale_date.diff().dt.days < 0).sum()
    )
    report.update(
        {
            "seed": params.seed,
            "v1_rows": len(sales),
            "real_vehicles": len(real),
            "synthetic_vehicles": len(synthetic),
            "vehicles": len(vehicles),
            "auction_lots": len(lots),
            "sale_id_date_reversals": reversals,
            "status_counts": lots.status.value_counts().sort_index().to_dict(),
            "table_hashes": {
                "vehicles": table_hash(vehicles, "vin"),
                "auction_lots": table_hash(lots, "lot_id"),
            },
            "elapsed_seconds": time.perf_counter() - started,
        }
    )
    return LotsResult(vehicles, lots, provenance, synthetic[["vin"]].copy(), report)


def write_audit(result, directory):
    """仅写审计报告和合成 VIN 清单，不写业务数据库。"""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    result.synthetic_vins.sort_values("vin", kind="stable").to_csv(
        directory / "synthetic_vins.csv", index=False
    )
    (directory / "lots_build_report.json").write_text(
        json.dumps(result.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
