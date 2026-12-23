"""从只读 v1 成交库构建八张业务表及 meta；不创建分析宽视图。"""

import argparse
from importlib.metadata import version
import json
from pathlib import Path
import time

from data.v2.config import ROOT, load_params, load_rules
from data.v2.foundation import (
    DIMENSION_KEYS,
    file_hash,
    read_source,
    validate_destination,
)
from data.v2.lots import build_lots
from data.v2.inspections import build_inspections
from data.v2.deals import build_deals
from data.v2.database import TABLE_KEYS, make_meta, write_database


def generate(
    v1_db,
    out,
    *,
    seed=None,
    sample_frac=1.0,
    params_path=ROOT / "params.yaml",
    overwrite=False,
    report_dir=None
):
    started = time.perf_counter()
    params = load_params(params_path, seed=seed)
    rules = load_rules()
    validate_destination(v1_db, out, overwrite)
    before = file_hash(v1_db)
    source, schemas = read_source(v1_db, sample_frac)
    supported = sorted(row.seller_type for row in rules.inspector_channel_mix)
    if any(
        name not in supported
        for name in sorted(source["sellers"].seller_type.dropna().unique())
    ):
        raise ValueError("source sellers contain unsupported seller_type")
    lot_result = build_lots(source, params)
    inspection_result = build_inspections(source, lot_result, params, rules)
    if inspection_result.report["generated_inspection_regressions"]:
        raise ValueError("generated mileage regression has no v1 explanation")
    deals, deal_report = build_deals(
        source, lot_result, inspection_result, params, rules
    )
    tables = {name: source[name].copy() for name in sorted(DIMENSION_KEYS)}
    tables.update(
        {
            "vehicles": lot_result.vehicles,
            "auction_lots": inspection_result.auction_lots,
            "inspections": inspection_result.inspections,
            "deals": deals,
        }
    )
    tables["meta"] = make_meta(source, tables, params)
    hashes = write_database(v1_db, out, tables, schemas, overwrite=overwrite)
    after = file_hash(v1_db)
    if before != after:
        raise RuntimeError("v1 input hash changed during generation")
    lots, inspections = tables["auction_lots"], tables["inspections"]
    dirty = {
        "E1": {
            c: int(source["sales"][c].isna().sum())
            for c in ["make", "body_type", "transmission", "condition", "odometer"]
        },
        "E2": inspection_result.report["proportions"],
        "E3": inspection_result.report["duplicate_uploads"],
        "E4": {
            "vins_with_multiple_lots": int(lots.groupby("vin").size().gt(1).sum()),
            "vins_with_multiple_inspections": int(
                inspections.groupby(inspections.vin.str.lower()).size().gt(1).sum()
            ),
        },
        "E5": {
            "legacy_rows_including_duplicates": int(
                inspections.report_version.eq("legacy").sum()
            ),
            "legacy_originals": inspection_result.report["legacy_originals"],
        },
        "E6": len(deals),
        "E7": {
            "post_sale": deal_report["post_sale_deals"],
            "cross_month": deal_report["post_sale_cross_month"],
        },
        "E8": {
            "pending": int(lots.status.eq("pending").sum()),
            "suppressed_cancellations": deal_report["cancel_right_censored"],
        },
        "E9": lots.status.value_counts().sort_index().to_dict(),
        "E10": deal_report["cancelled_deals"],
        "E11": lot_result.report["attribute_conflict_vins"],
        "E12": {
            key: value
            for key, value in inspection_result.report.items()
            if "regression" in key
        },
        "E13": json.loads(
            source["meta"].set_index("key").loc["sparse_periods", "value"]
        ),
    }
    report = {
        "stage": "complete database",
        "seed": params.seed,
        "sample_frac": sample_frac,
        "source_rows_selected": len(source["sales"]),
        "output": str(Path(out).resolve()),
        "v1_sha256_before": before,
        "v1_sha256_after": after,
        "table_rows": {name: len(tables[name]) for name in sorted(TABLE_KEYS)},
        "table_hashes": hashes,
        "versions": {name: version(name) for name in ("numpy", "pandas", "duckdb")},
        "lot_report": lot_result.report,
        "inspection_report": inspection_result.report,
        "deal_report": deal_report,
        "dirty_data": dirty,
        "elapsed_seconds": time.perf_counter() - started,
    }
    if report_dir is not None:
        directory = Path(report_dir)
        directory.mkdir(parents=True, exist_ok=True)
        lot_result.synthetic_vins.sort_values("vin").to_csv(
            directory / "synthetic_vins.csv", index=False
        )
        lot_result.provenance.to_csv(directory / "lot_provenance.csv", index=False)
        inspection_result.duplicate_pairs.to_csv(
            directory / "duplicate_inspections.csv", index=False
        )
        inspection_result.originals.to_csv(
            directory / "original_inspections.csv", index=False
        )
        inspection_result.v1_regressions.to_csv(
            directory / "v1_regression_ledger.csv", index=False
        )
        inspection_result.mileage_events.to_json(
            directory / "inspection_mileage_events.json", orient="records", indent=2
        )
        (directory / "build_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (directory / "build_report.md").write_text(
            "# 数据库构建报告\n\n金额与流程参数为合成假设；不分发数据。\n\n"
            + "里程异常分为原始 v1 回退、生成逻辑新增回退和异常注入，见下方 E12。\n\n```json\n"
            + json.dumps(report, ensure_ascii=False, indent=2)
            + "\n```\n",
            encoding="utf-8",
        )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v1-db", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--sample-frac", type=float, default=1.0)
    parser.add_argument("--params", type=Path, default=ROOT / "params.yaml")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--report-dir", type=Path, default=Path("reports/v2"))
    args = parser.parse_args(argv)
    try:
        report = generate(
            args.v1_db,
            args.out,
            seed=args.seed,
            sample_frac=args.sample_frac,
            params_path=args.params,
            overwrite=args.overwrite,
            report_dir=args.report_dir,
        )
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
