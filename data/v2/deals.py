"""成交桥接、合成佣金和退车；原始成交价不改写。"""

from decimal import Decimal, ROUND_HALF_UP

import numpy as np
import pandas as pd

from data.v2.foundation import random_streams


def commission(prices, fixed, rate, decimal_places):
    """十进制四舍五入到分，百分比按全额计算。"""
    unit = Decimal(1).scaleb(-decimal_places)
    fixed, rate = Decimal(str(fixed)), Decimal(str(rate))
    return np.array(
        [
            float(
                (Decimal(str(p)) * rate + fixed).quantize(unit, rounding=ROUND_HALF_UP)
            )
            for p in prices
        ],
        dtype=float,
    )


def fees(prices, params, rules):
    prices = np.asarray(prices, dtype=float)
    buyer = np.full(len(prices), np.nan)
    for tier in rules.buyer_fee_tiers:
        mask = prices >= tier.lower
        if tier.upper is not None:
            mask &= prices < tier.upper
        buyer[mask] = commission(
            prices[mask], tier.fixed, tier.rate, params.money_decimal_places
        )
    if np.isnan(buyer).any():
        raise ValueError("price outside buyer fee tiers")
    seller = commission(
        prices,
        rules.seller_fee.fixed,
        rules.seller_fee.rate,
        params.money_decimal_places,
    )
    return buyer, seller


def build_deals(tables, lot_result, inspection_result, params, rules):
    streams = random_streams(params.seed)
    lots = inspection_result.auction_lots
    lots = (
        lots.loc[lots.status.isin(["sold", "post_sale"])]
        .merge(
            lot_result.provenance[["lot_id", "sale_id"]],
            on="lot_id",
            validate="one_to_one",
        )
        .sort_values("sale_id")
    )
    sales = tables["sales"].set_index("sale_id")
    n = len(lots)
    post = lots.status.eq("post_sale").to_numpy()
    delays = streams["deals"].integers(1, params.post_sale_window_days + 1, size=n)
    dates = lots.auction_date.reset_index(drop=True) + pd.to_timedelta(
        np.where(post, delays, 0), unit="D"
    )
    price = lots.sale_id.map(sales.selling_price).to_numpy(dtype=float)
    buyer, seller = fees(price, params, rules)
    inspections = inspection_result.inspections.set_index("inspection_id")
    missing = lots.inspection_id.isna().to_numpy()
    damage = (
        lots.inspection_id.map(inspections.damage_count).fillna(0).to_numpy(dtype=float)
    )
    structural = (
        lots.inspection_id.map(inspections.has_structural_damage)
        .eq(True)
        .fillna(False)
        .to_numpy(dtype=bool)
    )
    probability = (
        params.cancel_base
        + params.cancel_structural_addition * structural
        + params.cancel_damage_slope * np.minimum(damage, params.cancel_damage_cap)
        + params.cancel_missing_addition * missing
    )
    requested = streams["deals"].random(n) < probability
    cancel_delay = streams["deals"].integers(
        params.cancel_delay_days[0], params.cancel_delay_days[1] + 1, size=n
    )
    proposed = dates + pd.to_timedelta(cancel_delay, unit="D")
    maximum = pd.Timestamp(
        tables["meta"].set_index("key").loc["data_max_date", "value"]
    )
    allowed = proposed.le(maximum).to_numpy()
    cancelled = requested & allowed
    ranks = np.arange(1, params.buyer_pool_size + 1)
    weights = ranks.astype(float) ** -params.buyer_zipf_s
    buyers = streams["buyers"].choice(ranks, size=n, p=weights / weights.sum())
    deals = pd.DataFrame(
        {
            "deal_id": lots.sale_id.to_numpy(dtype="int32"),
            "lot_id": lots.lot_id.to_numpy(dtype="int32"),
            "deal_date": dates,
            "deal_type": np.where(post, "post_sale", "hammer"),
            "hammer_price": price,
            "buyer_fee": buyer,
            "seller_fee": seller,
            "buyer_total": np.round(price + buyer, params.money_decimal_places),
            "status": np.where(cancelled, "cancelled", "completed"),
            "cancel_date": proposed.where(cancelled),
            "buyer_id": buyers.astype("int32"),
        }
    )
    report = {
        "post_sale_deals": int(post.sum()),
        "post_sale_cross_month": int(
            (
                post
                & (
                    dates.dt.to_period("M").to_numpy()
                    != lots.auction_date.dt.to_period("M").to_numpy()
                )
            ).sum()
        ),
        "cancelled_deals": int(cancelled.sum()),
        "cancel_rate": float(cancelled.mean()),
        "cancel_expected_count": float((probability * allowed).sum()),
        "cancel_right_censored": int((requested & ~allowed).sum()),
        "cancel_proposals": int(requested.sum()),
    }
    return deals, report
