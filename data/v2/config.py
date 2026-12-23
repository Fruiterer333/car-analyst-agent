"""严格校验合成假设和规则；全部业务数值来自配置文件。"""

import csv
from datetime import date
import math
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
import yaml

ROOT = Path(__file__).resolve().parent
Probability = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Nonnegative = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
PositiveInt = Annotated[int, Field(gt=0)]
NonnegativeInt = Annotated[int, Field(ge=0)]
Finite = Annotated[float, Field(allow_inf_nan=False)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class TrustIntervals(StrictModel):
    sell_through_rate: list[Probability] = Field(min_length=2, max_length=2)
    avg_runs_to_sell: list[Positive] = Field(min_length=2, max_length=2)
    buyer_fee_ratio: list[Probability] = Field(min_length=2, max_length=2)
    post_sale_share: list[Probability] = Field(min_length=2, max_length=2)
    cancel_rate: list[Probability] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def ordered(self):
        for name in type(self).model_fields:
            bounds = getattr(self, name)
            if bounds[0] >= bounds[1]:
                raise ValueError(f"{name}: lower bound must be less than upper bound")
        return self


class TrustDefinitions(StrictModel):
    sell_through_rate: str = Field(min_length=1)
    avg_runs_to_sell: str = Field(min_length=1)
    buyer_fee_ratio: str = Field(min_length=1)
    post_sale_share: str = Field(min_length=1)
    cancel_rate: str = Field(min_length=1)


class Params(StrictModel):
    seed: NonnegativeInt
    time_anchor_source: Literal["meta.data_max_date"]
    final_unsold_vehicle_ratio: Probability
    inspection_missing_share: Probability
    inspection_reuse_window_days: NonnegativeInt
    inspection_reuse_prob: Probability
    inspect_lead_days_weights: list[Nonnegative] = Field(min_length=11, max_length=11)
    inspect_hour_range: list[Annotated[int, Field(ge=0, le=24)]] = Field(
        min_length=2, max_length=2
    )
    pre_inspection_miles_per_day: list[Nonnegative] = Field(min_length=2, max_length=2)
    pre_inspection_grade_sd: Nonnegative
    grade_range: list[Positive] = Field(min_length=2, max_length=2)
    legacy_grade_factor: Positive
    damage_poisson_base: Nonnegative
    damage_grade_slope: Nonnegative
    structural_intercept: Finite
    structural_grade_reference: Positive
    structural_grade_slope: Nonnegative
    structural_odometer_slope: Nonnegative
    legacy_cutoff: str
    legacy_share_before_cutoff: Probability
    duplicate_upload_share: Probability
    post_sale_window_days: PositiveInt
    post_sale_base: Probability
    post_sale_slope: Probability
    no_sale_base: Probability
    no_sale_ratio_slope: Nonnegative
    no_sale_grade_slope: Nonnegative
    no_sale_grade_reference: Positive
    no_sale_dealer_addition: Probability
    no_sale_cap: Probability
    max_pre_lots: PositiveInt
    pre_lot_gap_days: list[PositiveInt] = Field(min_length=2, max_length=2)
    withdraw_share_of_pre_lots: Probability
    no_reserve_share: Probability
    sold_reserve_ratio: list[Probability] = Field(min_length=2, max_length=2)
    start_reserve_ratio: list[Probability] = Field(min_length=2, max_length=2)
    no_reserve_start_ratio: list[Probability] = Field(min_length=2, max_length=2)
    start_price_rounding: Positive
    sold_bid_poisson_base: Nonnegative
    sold_bid_premium_addition: Nonnegative
    post_sale_high_bid_ratio: list[Probability] = Field(min_length=2, max_length=2)
    post_sale_reserve_ratio: list[Positive] = Field(min_length=2, max_length=2)
    post_sale_bid_poisson: Nonnegative
    no_sale_reserve_ratio: list[Positive] = Field(min_length=2, max_length=2)
    no_sale_high_bid_ratio: list[Probability] = Field(min_length=2, max_length=2)
    no_sale_bid_poisson: Nonnegative
    no_bid_share: Probability
    pre_lot_mmr_weekly_growth: Nonnegative
    unsold_lot_count_range: list[PositiveInt] = Field(min_length=2, max_length=2)
    unsold_min_gap_days: PositiveInt
    unsold_mmr_ratio: list[Positive] = Field(min_length=2, max_length=2)
    pending_window_days: NonnegativeInt
    cancel_base: Probability
    cancel_structural_addition: Probability
    cancel_damage_slope: Probability
    cancel_damage_cap: NonnegativeInt
    cancel_missing_addition: Probability
    cancel_delay_days: list[PositiveInt] = Field(min_length=2, max_length=2)
    buyer_pool_size: PositiveInt
    buyer_zipf_s: Positive
    money_decimal_places: NonnegativeInt
    trust_intervals: TrustIntervals
    trust_definitions: TrustDefinitions

    @field_validator("legacy_cutoff")
    @classmethod
    def iso_date(cls, value):
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError("legacy_cutoff must use YYYY-MM-DD")
        return value

    @model_validator(mode="after")
    def coherent(self):
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, list) and name != "inspect_lead_days_weights":
                if value[0] > value[1]:
                    raise ValueError(f"{name}: bounds must be ordered")
        if sum(self.inspect_lead_days_weights) <= 0:
            raise ValueError(
                "inspect_lead_days_weights: at least one weight must be positive"
            )
        if self.inspect_hour_range[0] == self.inspect_hour_range[1]:
            raise ValueError("inspect_hour_range must have positive width")
        if self.final_unsold_vehicle_ratio >= 1:
            raise ValueError("final_unsold_vehicle_ratio must be less than 1")
        if self.post_sale_base + self.post_sale_slope > 1:
            raise ValueError("post_sale_base + post_sale_slope must not exceed 1")
        if (
            self.cancel_base
            + self.cancel_structural_addition
            + self.cancel_damage_slope * self.cancel_damage_cap
            + self.cancel_missing_addition
            > 1
        ):
            raise ValueError("cancel probability maximum must not exceed 1")
        if self.post_sale_high_bid_ratio[1] >= 1 or self.post_sale_reserve_ratio[0] < 1:
            raise ValueError("post_sale price ratios must place high_bid below reserve")
        if self.no_sale_high_bid_ratio[1] >= 1:
            raise ValueError("no_sale_high_bid_ratio must be below 1")
        if self.start_reserve_ratio[1] > self.no_sale_high_bid_ratio[0]:
            raise ValueError("start_reserve_ratio may exceed no_sale high_bid")
        if (
            self.start_reserve_ratio[1] * self.post_sale_reserve_ratio[1]
            > self.post_sale_high_bid_ratio[0]
        ):
            raise ValueError("start_reserve_ratio may exceed post_sale high_bid")
        return self


def load_params(path=ROOT / "params.yaml", *, seed=None):
    with Path(path).open(encoding="utf-8") as stream:
        data = yaml.safe_load(stream)
    params = Params.model_validate(data)
    if seed is not None:
        params = Params.model_validate({**params.model_dump(), "seed": seed})
    return params


class BuyerTier(StrictModel):
    lower: Nonnegative
    upper: Positive | None
    fixed: Nonnegative
    rate: Probability


class SellerFee(StrictModel):
    fixed: Nonnegative
    rate: Probability


class ChannelMix(StrictModel):
    seller_type: Literal[
        "rental", "finance", "dealer", "fleet", "manufacturer", "other"
    ]
    onsite: Probability
    mobile: Probability
    third_party: Probability

    @model_validator(mode="after")
    def normalized(self):
        if not math.isclose(
            self.onsite + self.mobile + self.third_party, 1, abs_tol=1e-12
        ):
            raise ValueError(f"{self.seller_type}: channel probabilities must sum to 1")
        return self


class Rules(StrictModel):
    buyer_fee_tiers: list[BuyerTier] = Field(min_length=1)
    seller_fee: SellerFee
    inspector_channel_mix: list[ChannelMix]

    @model_validator(mode="after")
    def complete(self):
        boundary = 0
        for index, tier in enumerate(self.buyer_fee_tiers):
            if tier.lower != boundary:
                raise ValueError(
                    "buyer_fee_tiers: tiers must be continuous, ordered and non-overlapping from 0"
                )
            if tier.upper is None:
                if index != len(self.buyer_fee_tiers) - 1:
                    raise ValueError(
                        "buyer_fee_tiers: only last upper bound may be empty"
                    )
            elif tier.upper <= tier.lower:
                raise ValueError("buyer_fee_tiers: upper must exceed lower")
            boundary = tier.upper
        if boundary is not None:
            raise ValueError("buyer_fee_tiers: last tier must be unbounded")
        names = sorted(row.seller_type for row in self.inspector_channel_mix)
        if names != ["dealer", "finance", "fleet", "manufacturer", "other", "rental"]:
            raise ValueError(
                "inspector_channel_mix: each of the six seller types is required exactly once"
            )
        return self


def _csv_rows(path, columns, text_columns=()):
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != columns:
            raise ValueError(f"{path.name}: expected CSV columns {columns}")
        rows = []
        for line, row in enumerate(reader, start=2):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"{path.name}:{line}: invalid field count")
            parsed = {}
            for key in columns:
                value = row[key]
                if key in text_columns:
                    parsed[key] = value
                elif key == "upper" and value == "":
                    parsed[key] = None
                else:
                    try:
                        parsed[key] = float(value)
                    except ValueError as exc:
                        raise ValueError(
                            f"{path.name}:{line}: {key} must be numeric"
                        ) from exc
            rows.append(parsed)
        return rows


def load_rules(directory=ROOT / "rules"):
    """费率及渠道比例为合成假设，可调；费率区间为左闭右开。"""
    directory = Path(directory)
    buyer = _csv_rows(
        directory / "buyer_fee_tiers.csv", ["lower", "upper", "fixed", "rate"]
    )
    seller = _csv_rows(directory / "seller_fee.csv", ["fixed", "rate"])
    channels = _csv_rows(
        directory / "inspector_channel_mix.csv",
        ["seller_type", "onsite", "mobile", "third_party"],
        ("seller_type",),
    )
    if len(seller) != 1:
        raise ValueError("seller_fee.csv: exactly one rule is required")
    return Rules.model_validate(
        {
            "buyer_fee_tiers": buyer,
            "seller_fee": seller[0],
            "inspector_channel_mix": channels,
        }
    )
