"""离线敏感性实验；只生成变体，不修改默认参数或原始数据。"""

import argparse
import json
from pathlib import Path

import duckdb
import yaml

from data.v2.config import load_params
from data.v2.foundation import DIMENSION_KEYS, file_hash, read_source, table_hash
from data.v2.generate import generate

# 实验协议的抽样比例、扰动倍数和种子偏移，不是生成器业务参数。
SAMPLE_FRACTION = 0.05
MULTIPLIERS = (0.5, 1.5)
SEED_OFFSETS = (1, 2)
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


def require_equal_values(actual, expected, label):
    """忽略列名和 dtype，逐行核对值及空值；优化模式下仍执行。"""
    actual = actual.reset_index(drop=True)
    expected = expected.reset_index(drop=True)
    if len(actual) != len(expected):
        raise AssertionError(f"{label}: source row count changed")
    matches = actual.eq(expected) | (actual.isna() & expected.isna())
    if not matches.fillna(False).all():
        raise AssertionError(f"{label}: source values changed")


def real_projections(source, output):
    """以 deal_id 对齐成交骨架；车辆属性不含随流程变化的 first_seen_date。"""
    with duckdb.connect(str(output), read_only=True, config={"threads": 1}) as conn:
        deals = conn.execute(
            "SELECT deal_id, hammer_price FROM deals ORDER BY deal_id"
        ).fetchdf()
        lots = conn.execute(
            """SELECT d.deal_id, l.vin, l.auction_date, l.seller_id, l.state, l.mmr
            FROM deals d JOIN auction_lots l ON d.lot_id=l.lot_id
            WHERE l.status IN ('sold','post_sale') ORDER BY d.deal_id"""
        ).fetchdf()
        vehicles = conn.execute("SELECT * FROM vehicles ORDER BY vin").fetchdf()
        real = vehicles.loc[
            vehicles.vin.isin(source["sales"].vin), ["vin", *ATTRIBUTES]
        ]
        projections = {
            "deals": table_hash(deals, "deal_id"),
            "sold_lots": table_hash(lots, "deal_id"),
            "real_vehicles": table_hash(real, "vin"),
        }
        for name, key in sorted(DIMENSION_KEYS.items()):
            frame = conn.execute(f"SELECT * FROM {name} ORDER BY {key}").fetchdf()
            if not frame.equals(source[name]):
                raise AssertionError(f"{name}: source dimension changed")
            projections[name] = table_hash(frame, key)
        require_equal_values(deals.deal_id, source["sales"].sale_id, "deal_id")
        require_equal_values(
            deals.hammer_price, source["sales"].selling_price, "hammer_price"
        )
        for field, original in [
            ("vin", "vin"),
            ("auction_date", "sale_date"),
            ("seller_id", "seller_id"),
            ("state", "state"),
            ("mmr", "mmr"),
        ]:
            require_equal_values(
                lots[field], source["sales"][original], f"sold_lots.{field}"
            )
        metrics = conn.execute(
            """SELECT COUNT(*), AVG(hammer_price),
            AVG(CASE WHEN status='cancelled' THEN 1.0 ELSE 0 END) FROM deals"""
        ).fetchone()
        lot_metrics = conn.execute(
            """SELECT COUNT(*) FILTER (WHERE status='no_sale'),
            COUNT(*) FILTER (WHERE status IN ('sold','post_sale','no_sale')) FROM auction_lots"""
        ).fetchone()
    return projections, {
        "deal_count": metrics[0],
        "avg_hammer_price": metrics[1],
        "cancel_rate": metrics[2],
        "no_sale_count": lot_metrics[0],
        "no_sale_denominator": lot_metrics[1],
        "no_sale_rate": lot_metrics[0] / lot_metrics[1],
    }


def verify_variants(results, *, strict=False):
    baseline = results["baseline"]
    for name, result in results.items():
        if result["real_projection_hashes"] != baseline["real_projection_hashes"]:
            raise AssertionError(f"{name}: real projection hashes changed")
        if result["metrics"]["deal_count"] != baseline["metrics"]["deal_count"]:
            raise AssertionError(f"{name}: all-deal count changed")
        left, right = (
            result["metrics"]["avg_hammer_price"],
            baseline["metrics"]["avg_hammer_price"],
        )
        if abs(left - right) > abs(right) * 1e-9:
            raise AssertionError(f"{name}: all-deal mean price changed")
    for parameter, metric in [
        ("no_sale_base", "no_sale_rate"),
        ("cancel_base", "cancel_rate"),
    ]:
        values = [
            results[f"{parameter}_0.5"]["metrics"][metric],
            baseline["metrics"][metric],
            results[f"{parameter}_1.5"]["metrics"][metric],
        ]
        if not values[0] <= values[1] <= values[2] or (
            strict and not values[0] < values[1] < values[2]
        ):
            raise AssertionError(f"{parameter}: nonmonotone {metric}: {values}")


def run_sensitivity(v1_db, directory, *, sample_frac=SAMPLE_FRACTION):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    before = file_hash(v1_db)
    source, _ = read_source(v1_db, sample_frac)
    params = load_params()
    variants = {"baseline": params.model_dump()}
    for parameter in ("no_sale_base", "cancel_base"):
        for multiplier in MULTIPLIERS:
            variant = params.model_dump()
            variant[parameter] *= multiplier
            variants[f"{parameter}_{multiplier}"] = variant
    for offset in SEED_OFFSETS:
        variant = params.model_dump()
        variant["seed"] += offset
        variants[f"seed_plus_{offset}"] = variant
    results = {}
    for name, variant in variants.items():
        parameter_file = directory / f"{name}.yaml"
        parameter_file.write_text(
            yaml.safe_dump(variant, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        output = directory / f"{name}.duckdb"
        report = generate(
            v1_db, output, params_path=parameter_file, sample_frac=sample_frac
        )
        projections, metrics = real_projections(source, output)
        results[name] = {
            "seed": variant["seed"],
            "no_sale_base": variant["no_sale_base"],
            "cancel_base": variant["cancel_base"],
            "real_projection_hashes": projections,
            "metrics": metrics,
            "table_rows": report["table_rows"],
            "elapsed_seconds": report["elapsed_seconds"],
        }
    verify_variants(results)
    if file_hash(v1_db) != before:
        raise RuntimeError("v1 input hash changed during sensitivity analysis")
    result = {
        "sample_fraction": sample_frac,
        "sampling": "VIN SHA-256 threshold, independent of random streams",
        "source_rows": len(source["sales"]),
        "source_vins": source["sales"].vin.nunique(),
        "v1_sha256_before": before,
        "v1_sha256_after": file_hash(v1_db),
        "variants": results,
    }
    (directory / "sensitivity.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    lines = [
        "# 敏感性检验",
        "",
        "合成参数为假设；所有成交量与均价含后来退车的记录。",
        "",
        f'按 VIN 稳定 SHA-256 抽样 {sample_frac:.0%}：{result["source_vins"]:,} 辆车、{result["source_rows"]:,} 笔成交。',
        "",
        "| 变体 | 种子 | no_sale_base | cancel_base | 成交量 | 均价 | 流拍率 | 退车率 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, record in results.items():
        m = record["metrics"]
        lines.append(
            f'| {name} | {record["seed"]} | {record["no_sale_base"]} | {record["cancel_base"]} | '
            f'{m["deal_count"]} | {m["avg_hammer_price"]:.12g} | {m["no_sale_rate"]:.9f} | {m["cancel_rate"]:.9f} |'
        )
    lines += [
        "",
        "全部变体的真实列投影哈希相同；no_sale_base 与 cancel_base 的对应指标单调变化。",
        "",
        "真实车属性不含 first_seen_date（派生上拍日）；成交上拍按 deal_id 对齐，保留所有真实成交。",
        "",
        "| 真实列投影 | 基线 SHA-256（全部变体相同） |",
        "|---|---|",
    ]
    lines += [
        f"| {name} | {digest} |"
        for name, digest in sorted(
            results["baseline"]["real_projection_hashes"].items()
        )
    ]
    (directory / "sensitivity.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v1-db", type=Path, required=True)
    parser.add_argument(
        "--report-dir", type=Path, default=Path("reports/v2/sensitivity")
    )
    args = parser.parse_args(argv)
    print(
        json.dumps(
            run_sensitivity(args.v1_db, args.report_dir), ensure_ascii=False, indent=2
        )
    )


if __name__ == "__main__":
    main()
