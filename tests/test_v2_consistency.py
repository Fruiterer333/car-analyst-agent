"""全量一致性、可信方向、固定迁移 SQL 与 golden 验收。"""

from collections import Counter
from importlib.metadata import version
import json
from pathlib import Path
import sys

import duckdb
import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data.v2.config import load_params
from data.v2.database import TABLE_KEYS
from data.v2.foundation import file_hash, read_source, table_hash
from data.v2.generate import generate
from v2_support import real_v1, small_v1, verify_database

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
GOLDEN_PATH = ROOT / "data/v2/golden_hashes.json"
# 六个迁移口径固定在测试中，成交骨架含退车，时间沿用真实上拍日。
# 第一个对照使用源 make/body_type 都非空的共同样本；src 仅为只读 v1。
MIGRATION_SQL = (
    (
        "brand_body_90_days",
        """SELECT make,body_type,COUNT(*) AS n,AVG(selling_price) AS mean_price
         FROM sales_enriched WHERE sale_date BETWEEN DATE '2015-04-23' AND DATE '2015-07-21'
         AND make IS NOT NULL AND body_type IS NOT NULL GROUP BY make,body_type ORDER BY make,body_type""",
        """SELECT v.make,v.body_type,COUNT(*) AS n,AVG(d.hammer_price) AS mean_price
         FROM deals d JOIN auction_lots l ON d.lot_id=l.lot_id JOIN vehicles v ON l.vin=v.vin
         JOIN src.sales s ON s.sale_id=d.deal_id
         WHERE l.auction_date BETWEEN DATE '2015-04-23' AND DATE '2015-07-21'
         AND s.make IS NOT NULL AND s.body_type IS NOT NULL
         GROUP BY v.make,v.body_type ORDER BY v.make,v.body_type""",
        2,
    ),
    (
        "quarter",
        """SELECT DATE_TRUNC('quarter',sale_date) AS period,COUNT(*) AS n,SUM(selling_price) AS revenue
         FROM sales_enriched GROUP BY period ORDER BY period""",
        """SELECT DATE_TRUNC('quarter',l.auction_date) AS period,COUNT(*) AS n,SUM(d.hammer_price) AS revenue
         FROM deals d JOIN auction_lots l ON d.lot_id=l.lot_id GROUP BY period ORDER BY period""",
        1,
    ),
    (
        "state",
        """SELECT state,COUNT(*) AS n,AVG(selling_price) AS mean_price
         FROM sales_enriched GROUP BY state ORDER BY state""",
        """SELECT l.state,COUNT(*) AS n,AVG(d.hammer_price) AS mean_price
         FROM deals d JOIN auction_lots l ON d.lot_id=l.lot_id GROUP BY l.state ORDER BY l.state""",
        1,
    ),
    (
        "seller_type",
        """SELECT seller_type,COUNT(*) AS n,MEDIAN(selling_price) AS median_price
         FROM sales_enriched GROUP BY seller_type ORDER BY seller_type""",
        """SELECT se.seller_type,COUNT(*) AS n,MEDIAN(d.hammer_price) AS median_price
         FROM deals d JOIN auction_lots l ON d.lot_id=l.lot_id JOIN sellers se ON l.seller_id=se.seller_id
         GROUP BY se.seller_type ORDER BY se.seller_type""",
        1,
    ),
    (
        "car_age_bucket",
        """SELECT car_age_bucket,COUNT(*) AS n,AVG(selling_price) AS mean_price
         FROM sales_enriched GROUP BY car_age_bucket ORDER BY car_age_bucket""",
        """SELECT CASE WHEN YEAR(l.auction_date)-v.year<=3 THEN '0-3'
             WHEN YEAR(l.auction_date)-v.year<=6 THEN '4-6'
             WHEN YEAR(l.auction_date)-v.year<=10 THEN '7-10' ELSE '11+' END AS car_age_bucket,
             COUNT(*) AS n,AVG(d.hammer_price) AS mean_price
         FROM deals d JOIN auction_lots l ON d.lot_id=l.lot_id JOIN vehicles v ON l.vin=v.vin
         GROUP BY car_age_bucket ORDER BY car_age_bucket""",
        1,
    ),
    (
        "premium_rate",
        """SELECT COUNT(*) AS n,AVG(premium_ratio)-1 AS premium_rate
         FROM sales_enriched WHERE mmr>0""",
        """SELECT COUNT(*) AS n,AVG(d.hammer_price/l.mmr)-1 AS premium_rate
         FROM deals d JOIN auction_lots l ON d.lot_id=l.lot_id WHERE l.mmr>0""",
        0,
    ),
)


def assert_numeric_equal(left, right):
    """汇总浮点按相对误差比较；参考为零时必须同为零，NULL 必须同为空。"""
    left, right = np.asarray(left, dtype=float), np.asarray(right, dtype=float)
    assert left.shape == right.shape
    assert np.array_equal(np.isnan(left), np.isnan(right))
    valid = ~np.isnan(right)
    zeros = valid & (right == 0)
    assert np.array_equal(left[zeros], right[zeros])
    nonzero = valid & ~zeros
    errors = np.abs((left[nonzero] - right[nonzero]) / right[nonzero])
    assert (errors < 1e-9).all(), f"relative errors: {errors}"
    return float(errors.max()) if errors.size else 0.0


def compare_migrations(source_path, output):
    results = {}
    with duckdb.connect(
        str(source_path), read_only=True, config={"threads": 1}
    ) as source, duckdb.connect(
        str(output), read_only=True, config={"threads": 1}
    ) as conn:
        # 小库独立构造测试用视图，不调用 v1 构建器或加载器，不写源库。
        if ("sales_enriched",) not in source.execute("SHOW TABLES").fetchall():
            source.execute(
                """CREATE TEMP VIEW sales_enriched AS SELECT s.*,se.seller_type,
                CASE WHEN car_age<=3 THEN '0-3' WHEN car_age<=6 THEN '4-6'
                    WHEN car_age<=10 THEN '7-10' ELSE '11+' END AS car_age_bucket,
                CASE WHEN mmr>0 THEN selling_price/mmr END AS premium_ratio
                FROM sales s LEFT JOIN sellers se ON s.seller_id=se.seller_id"""
            )
        escaped = str(Path(source_path).resolve()).replace("'", "''")
        conn.execute(f"ATTACH '{escaped}' AS src (READ_ONLY)")
        for name, v1_sql, v2_sql, keys in MIGRATION_SQL:
            reference = source.execute(v1_sql).fetchdf()
            actual = conn.execute(v2_sql).fetchdf()
            pd.testing.assert_frame_equal(
                actual.iloc[:, :keys], reference.iloc[:, :keys], check_dtype=False
            )
            assert actual.n.tolist() == reference.n.tolist()
            error = assert_numeric_equal(
                actual.iloc[:, keys + 1 :], reference.iloc[:, keys + 1 :]
            )
            results[name] = {
                "groups": len(actual),
                "relative_error_max": error,
                "v1": reference.to_json(orient="records", date_format="iso"),
                "v2": actual.to_json(orient="records", date_format="iso"),
            }
    return results


def independent_attributes(sales, vehicles):
    """独立 Counter 重算重复 VIN；并列用该值首次 sale_id，而非字符串排序。"""
    repeated = sales.vin.duplicated(keep=False)
    single = sales.loc[~repeated].set_index("vin")
    groups = list(sales.loc[repeated].sort_values("sale_id").groupby("vin", sort=True))
    expected = {}
    conflicts = set()
    per_attribute = {}
    for name in ATTRIBUTES:
        values = single[name].to_dict()
        attribute_conflicts = set()
        for vin, group in groups:
            known = [
                (row.sale_id, getattr(row, name))
                for row in group[["sale_id", name]].itertuples(index=False)
                if pd.notna(getattr(row, name))
            ]
            counts = Counter(value for _, value in known)
            first = {}
            for sale_id, value in known:
                first.setdefault(value, sale_id)
            values[vin] = (
                min(counts, key=lambda value: (-counts[value], first[value]))
                if counts
                else None
            )
            if len(counts) > 1:
                attribute_conflicts.add(vin)
        expected[name] = values
        conflicts |= attribute_conflicts
        per_attribute[name] = attribute_conflicts
    joined = sales.merge(
        vehicles, on="vin", validate="many_to_one", suffixes=("_source", "_vehicle")
    )
    classified = {}
    for name in ATTRIBUTES:
        independent = joined.vin.map(expected[name])
        original, actual = joined[name + "_source"], joined[name + "_vehicle"]
        assert (
            actual.eq(independent).fillna(False) | (actual.isna() & independent.isna())
        ).all()
        a = original.notna() & original.eq(actual).fillna(False)
        b = original.notna() & actual.notna() & ~original.eq(actual).fillna(False)
        c = original.isna() & actual.notna()
        reverse = original.notna() & actual.isna()
        both_null = original.isna() & actual.isna()
        assert not reverse.any()
        assert joined.loc[b, "vin"].isin(per_attribute[name]).all()
        assert joined.loc[b, "vin"].isin(conflicts).all()
        if name in ("year", "make", "body_type"):
            assert not b.any()
        # 每个 C 行源值为空、同 VIN 另有非空值且实际值为独立众数。
        assert joined.loc[c, "vin"].map(expected[name]).notna().all()
        assert (
            (a.astype(int) + b.astype(int) + c.astype(int) + both_null.astype(int))
            .eq(1)
            .all()
        )
        classified[name] = {
            "A_nonnull_equal": int(a.sum()),
            "B_nonnull_different": int(b.sum()),
            "C_source_null_completed": int(c.sum()),
            "both_null": int(both_null.sum()),
            "vehicle_null_source_nonnull": int(reverse.sum()),
            "conflict_vins": len(per_attribute[name]),
        }
    completions = joined.loc[
        (joined.make_source.isna() & joined.make_vehicle.notna())
        | (joined.body_type_source.isna() & joined.body_type_vehicle.notna()),
        [
            "sale_id",
            "vin",
            "sale_date",
            "make_source",
            "make_vehicle",
            "body_type_source",
            "body_type_vehicle",
        ],
    ]
    return classified, conflicts, completions


def consistency_checks(source_path, output, report, audit, *, real):
    assert verify_database(source_path, output, report, audit, real=real) == (
        172 if real else 1
    )
    source, _ = read_source(source_path)
    sales = source["sales"]
    with duckdb.connect(str(output), read_only=True, config={"threads": 1}) as conn:
        frames = {
            name: conn.execute(f"SELECT * FROM {name} ORDER BY {key}").fetchdf()
            for name, key in TABLE_KEYS.items()
        }
    lots, deals, vehicles = [
        frames[name] for name in ["auction_lots", "deals", "vehicles"]
    ]
    actual = deals.merge(lots, on="lot_id", validate="one_to_one").merge(
        vehicles[["vin", "make", "body_type"]], on="vin", validate="many_to_one"
    )
    groups = {}
    for name, fields in [
        ("day", ["date"]),
        ("month", ["month"]),
        ("state_day", ["state", "date"]),
        ("seller", ["seller_id"]),
    ]:
        left = actual.assign(
            date=actual.auction_date, month=actual.auction_date.dt.to_period("M")
        )
        right = sales.assign(
            date=sales.sale_date, month=sales.sale_date.dt.to_period("M")
        )
        a, b = (
            left.groupby(fields, dropna=False).size(),
            right.groupby(fields, dropna=False).size(),
        )
        pd.testing.assert_series_equal(a, b, check_names=False)
        groups[name] = {"groups": len(a), "row_count": int(a.sum()), "differences": 0}
    classified, conflicts, completions = independent_attributes(sales, vehicles)
    by_id = sales.set_index("sale_id")
    actual["source_make"] = actual.deal_id.map(by_id.make)
    completed_make = (
        actual.loc[actual.source_make.isna() & actual.make.notna()]
        .groupby("make")
        .size()
    )
    brands = sorted(set(actual.make.dropna()) | set(sales.make.dropna()))
    v2_counts = actual.groupby("make").size().reindex(brands, fill_value=0)
    v1_counts = sales.groupby("make").size().reindex(brands, fill_value=0)
    differences = v2_counts - v1_counts
    pd.testing.assert_series_equal(
        differences, completed_make.reindex(brands, fill_value=0), check_names=False
    )
    source_null = int(sales.make.isna().sum())
    vehicle_null = int(actual.make.isna().sum())
    # 属性补全的精确 NULL 总账；全空 VIN 保持 NULL，69 是可补全子集。
    assert source_null == vehicle_null + int(differences.sum())
    if real:
        assert len(conflicts) == 2547
        assert source_null == 10301 and vehicle_null == 10232
        assert int(differences.sum()) == 69
        expected_c = {
            "year": 0,
            "make": 69,
            "body_type": 1,
            "model": 69,
            "trim": 56,
            "transmission": 1163,
            "color": 394,
            "interior": 379,
        }
        assert {
            name: value["C_source_null_completed"] for name, value in classified.items()
        } == expected_c
        assert len(completions) == 70
    with duckdb.connect(
        str(source_path), read_only=True, config={"threads": 1}
    ) as v1, duckdb.connect(str(output), read_only=True, config={"threads": 1}) as v2:
        reference = v1.execute(
            "SELECT SUM(selling_price),AVG(selling_price),MEDIAN(selling_price),AVG(mmr) FROM sales"
        ).fetchone()
        values = v2.execute(
            """SELECT SUM(d.hammer_price),AVG(d.hammer_price),MEDIAN(d.hammer_price),AVG(l.mmr)
            FROM deals d JOIN auction_lots l ON d.lot_id=l.lot_id WHERE l.status IN ('sold','post_sale')"""
        ).fetchone()
    error = assert_numeric_equal(values, reference)
    migrations = compare_migrations(source_path, output)
    if real:
        assert sum(result["groups"] for result in migrations.values()) == 285
    return {
        "groups": groups,
        "aggregate_v1": reference,
        "aggregate_v2": values,
        "aggregate_relative_error_max": error,
        "attribute_categories": classified,
        "conflicting_vins": len(conflicts),
        "brand_completions": {
            name: int(count) for name, count in completed_make.items()
        },
        "brand_source_null_total": source_null,
        "brand_vehicle_null_total": vehicle_null,
        "brand_completion_count": int(differences.sum()),
        "brand_body_completed_rows": json.loads(
            completions.to_json(orient="records", date_format="iso")
        ),
        "migrations": migrations,
        "source_rows": len(sales),
        "table_rows": report["table_rows"],
    }


def spearman(left, right):
    paired = pd.DataFrame({"left": left, "right": right}).dropna()
    return float(
        paired.left.rank(method="average").corr(paired.right.rank(method="average"))
    )


def trust_checks(source_path, output, report, audit):
    source, _ = read_source(source_path)
    with duckdb.connect(str(output), read_only=True, config={"threads": 1}) as conn:
        l = conn.execute("SELECT * FROM auction_lots ORDER BY lot_id").fetchdf()
        i = conn.execute("SELECT * FROM inspections ORDER BY inspection_id").fetchdf()
        d = conn.execute("SELECT * FROM deals ORDER BY deal_id").fetchdf()
    grade = i.condition_grade.where(
        i.grade_scale.ne("50pt"), i.condition_grade / load_params().legacy_grade_factor
    )
    correlations = {
        "grade_damage": spearman(grade, i.damage_count),
        "grade_structural": spearman(grade, i.has_structural_damage.astype(int)),
    }
    assert correlations["grade_damage"] < 0 and correlations["grade_structural"] < 0
    provenance = pd.read_csv(audit / "lot_provenance.csv")
    rounds = l.merge(provenance, on="lot_id", validate="one_to_one")
    failed_ids = rounds.loc[
        ~rounds.synthetic & rounds.status.eq("no_sale"), "source_sale_id"
    ]
    sales = source["sales"].copy()
    sales["had_no_sale"] = sales.sale_id.isin(failed_ids)
    sales["ratio"] = sales.selling_price / sales.mmr.where(sales.mmr.gt(0))
    sales["grade_band"] = pd.cut(
        sales["condition"] / load_params().legacy_grade_factor,
        [-np.inf, 2.5, 3.5, np.inf],
        labels=["poor", "middle", "good"],
        right=False,
    )
    grade_flow = sales.groupby("grade_band", observed=True).had_no_sale.agg(
        ["mean", "size"]
    )
    assert (
        grade_flow["mean"].iloc[0]
        > grade_flow["mean"].iloc[1]
        > grade_flow["mean"].iloc[2]
    )
    correlations["premium_no_sale"] = spearman(
        sales.ratio, sales.had_no_sale.astype(int)
    )
    assert correlations["premium_no_sale"] < 0
    sales["seller_type"] = sales.seller_id.map(
        source["sellers"].set_index("seller_id").seller_type
    )
    dealer = sales.groupby(sales.seller_type.eq("dealer")).had_no_sale.agg(
        ["mean", "size"]
    )
    assert dealer.loc[True, "mean"] > dealer.loc[False, "mean"]
    post_ids = rounds.loc[rounds.status.eq("post_sale"), "sale_id"]
    sales["post_sale"] = sales.sale_id.isin(post_ids)
    correlations["premium_post_sale"] = spearman(
        sales.ratio, sales.post_sale.astype(int)
    )
    assert correlations["premium_post_sale"] < 0
    observed = d.merge(
        l[["lot_id", "inspection_id"]], on="lot_id", validate="one_to_one"
    ).merge(
        i[["inspection_id", "damage_count", "has_structural_damage"]],
        on="inspection_id",
        how="left",
        validate="many_to_one",
    )
    observed["cancelled"] = observed.status.eq("cancelled")

    def rate(mask):
        group = observed.loc[mask]
        assert len(group) > 0
        return {
            "cancelled": int(group.cancelled.sum()),
            "deals": len(group),
            "rate": float(group.cancelled.mean()),
        }

    present = observed.inspection_id.notna()
    rates = {
        "structural": rate(present & observed.has_structural_damage.eq(True)),
        "no_structural": rate(present & observed.has_structural_damage.eq(False)),
        "missing": rate(~present),
        "present": rate(present),
        "present_zero_damage": rate(
            present
            & observed.damage_count.eq(0)
            & observed.has_structural_damage.eq(False)
        ),
    }
    assert rates["structural"]["rate"] > 1.5 * rates["no_structural"]["rate"]
    assert rates["missing"]["rate"] > rates["present_zero_damage"]["rate"]
    denominator = l.status.isin(["sold", "post_sale", "no_sale"]).sum()
    completed_lots = l.loc[l.status.isin(["sold", "post_sale"])]
    quantities = {
        "sell_through_rate": len(completed_lots) / denominator,
        "avg_runs_to_sell": float(completed_lots.run_number.mean()),
        "buyer_fee_ratio": float(d.buyer_fee.sum() / d.hammer_price.sum()),
        "post_sale_share": float(completed_lots.status.eq("post_sale").mean()),
        "cancel_rate": float(d.status.eq("cancelled").mean()),
    }
    intervals = load_params().trust_intervals.model_dump()
    for name, value in quantities.items():
        assert (
            intervals[name][0] <= value <= intervals[name][1]
        ), f"{name}: {value} outside {intervals[name]}"
    return {
        "spearman": correlations,
        "grade_no_sale": json.loads(grade_flow.to_json(orient="index")),
        "dealer_no_sale": json.loads(dealer.to_json(orient="index")),
        "cancellation_groups": rates,
        "quantities": quantities,
        "intervals": intervals,
        "table_rows": report["table_rows"],
        "v1_rows": len(sales),
        "dirty_data": report["dirty_data"],
        "synthetic_vehicles": report["lot_report"]["synthetic_vehicles"],
        "extra_lots": len(l) - len(sales),
        "definitions": {
            "flow": "每笔真实成交之前是否发生至少一次 no_sale；不含合成车与 withdrawn",
            "grade": "统一 1–5 分；缺失评分不用于方向相关",
            "cancellation": "含退车的所有成交；有检测零损伤组按 damage_count=0 且 structural=false",
        },
    }


def check_golden(report, golden=None, versions=None):
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8")) if golden is None else golden
    versions = (
        {name: version(name) for name in golden["versions"]}
        if versions is None
        else versions
    )
    assert versions == golden["versions"], (
        "golden 依赖版本不一致："
        + str(versions)
        + "，记录 "
        + str(golden["versions"])
        + "；更新 golden 需要显式评审，不得自行更新或跳过。"
    )
    assert report["seed"] == golden["seed"] and report["sample_frac"] == 1.0
    assert (
        report["table_hashes"] == golden["table_hashes"]
    ), "golden 表哈希不一致；若为依赖版本变化，更新 golden 需要显式评审，不得自行更新。"


def write_trust_report(result, directory):
    """由实测验收结果生成报告；测试仅写入自己的临时目录。"""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    lines = [
        "# 真实性核对表",
        "",
        "合成参数为假设，量级含后来退车的记录。方向用 pandas 排名相关或分组比较。",
        "",
        "| 方向 | 实测 Spearman | 验收 |",
        "|---|---:|---|",
    ]
    for name, value in result["spearman"].items():
        lines.append(f"| {name} | {value:.12g} | 负相关，通过 |")
    lines += [
        "",
        "流拍发生率按每笔真实成交前是否发生至少一次 no_sale 计算，排除合成车及撤拍；缺失评分不用于车况方向。",
        "",
        "| 车况档 | 成交样本数 | 流拍发生率 |",
        "|---|---:|---:|",
    ]
    for name, value in result["grade_no_sale"].items():
        lines.append(f'| {name} | {value["size"]} | {value["mean"]:.9f} |')
    lines += ["", "| 卖方组 | 成交样本数 | 流拍发生率 |", "|---|---:|---:|"]
    for name, value in result["dealer_no_sale"].items():
        lines.append(
            f'| {"dealer" if name.lower()=="true" else "其他类型"} | {value["size"]} | {value["mean"]:.9f} |'
        )
    lines += ["", "| 退车比较组 | 退车数 | 成交数 | 退车率 |", "|---|---:|---:|---:|"]
    for name, value in result["cancellation_groups"].items():
        lines.append(
            f'| {name} | {value["cancelled"]} | {value["deals"]} | {value["rate"]:.9f} |'
        )
    lines += [
        "",
        "结构损伤组退车率大于无结构损伤组的 1.5 倍；无检测组大于有检测且 damage_count=0、has_structural_damage=false 的组，同条件验收通过。",
        "",
        f'已知局限：整体无检测 {result["cancellation_groups"]["missing"]["cancelled"]}/{result["cancellation_groups"]["missing"]["deals"]}（{result["cancellation_groups"]["missing"]["rate"]:.2%}），有检测 {result["cancellation_groups"]["present"]["cancelled"]}/{result["cancellation_groups"]["present"]["deals"]}（{result["cancellation_groups"]["present"]["rate"]:.2%}）。有检测组含损伤车，损伤项正贡献抬高整体率；整体比较不能单独解释检测缺失的影响，也不作因果解释。',
        "",
        "| 量级指标 | 实测 | params.yaml 区间 | 验收 |",
        "|---|---:|---|---|",
    ]
    for name, value in result["quantities"].items():
        lines.append(f'| {name} | {value:.12g} | {result["intervals"][name]} | 通过 |')
    lines += ["", "| 表 | v2 行数 |", "|---|---:|"]
    lines += [
        f"| {name} | {count} |" for name, count in sorted(result["table_rows"].items())
    ]
    lines += [
        "",
        f'v1 成交 {result["v1_rows"]:,} 笔，v2 deals 同数；合成车辆 {result["synthetic_vehicles"]:,} 辆，额外上拍 {result["extra_lots"]:,} 条。',
        "",
        "脏数据完整计数（E1–E13）：",
        "",
        "```json",
        json.dumps(result["dirty_data"], ensure_ascii=False, indent=2),
        "```",
        "",
        "构造库比例容差仅 n>=50 时为 max(0.1*p,3*sqrt(p*(1-p)/n))，n<50 只报告；原因是小样本抽样波动。真实全量仍严格相对误差<10%，不放宽量级区间。",
    ]
    (directory / "trust_table.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture(scope="module")
def full_consistency_db(tmp_path_factory):
    source_path = ROOT / "data/car_sales.duckdb"
    if not source_path.is_file():
        pytest.skip("真实 v1 库不存在")
    path = tmp_path_factory.mktemp("consistency-full")
    output = path / "v2.duckdb"
    audit = path / "audit"
    report = generate(source_path, output, report_dir=audit)
    return source_path, output, report, audit


def test_relative_metrics_handle_null_and_zero():
    assert assert_numeric_equal([0, np.nan, 1 + 1e-10], [0, np.nan, 1]) < 1e-9
    with pytest.raises(AssertionError):
        assert_numeric_equal([1e-20], [0])
    with pytest.raises(AssertionError):
        assert_numeric_equal([1.01], [1])


def test_golden_rejects_versions_and_content():
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    report = {
        "seed": golden["seed"],
        "sample_frac": 1.0,
        "table_hashes": golden["table_hashes"],
    }
    check_golden(report, versions=golden["versions"])
    with pytest.raises(AssertionError, match="更新 golden 需要显式评审"):
        check_golden(report, versions={**golden["versions"], "pandas": "changed"})
    with pytest.raises(AssertionError, match="golden 表哈希不一致"):
        check_golden({**report, "table_hashes": {}}, versions=golden["versions"])


def test_independent_mode_tie_and_null_completion():
    sales = pd.DataFrame(
        {
            "sale_id": [1, 2, 3, 4, 5],
            "vin": ["a"] * 5,
            "sale_date": pd.to_datetime(["2015-01-01"] * 5),
        }
    )
    for name in ATTRIBUTES:
        sales[name] = (
            ["z_first", "a_later", "a_later", "z_first", None]
            if name == "trim"
            else [2010] * 5
        )
    vehicles = pd.DataFrame(
        {
            "vin": ["a"],
            **{name: ["z_first" if name == "trim" else 2010] for name in ATTRIBUTES},
        }
    )
    categories, conflicts, _ = independent_attributes(sales, vehicles)
    assert categories["trim"]["B_nonnull_different"] == 2
    assert categories["trim"]["C_source_null_completed"] == 1
    assert conflicts == {"a"}


def test_small_consistency_and_fixed_sql(small_v1, tmp_path):
    output = tmp_path / "v2.duckdb"
    audit = tmp_path / "audit"
    report = generate(small_v1, output, report_dir=audit)
    result = consistency_checks(small_v1, output, report, audit, real=False)
    assert len(result["migrations"]) == 6
    assert result["source_rows"] == 430


@pytest.mark.integration
def test_real_consistency_and_migrations(full_consistency_db):
    source, output, report, audit = full_consistency_db
    before = file_hash(source)
    result = consistency_checks(source, output, report, audit, real=True)
    assert file_hash(source) == before
    print(
        "CONSISTENCY_RESULT " + json.dumps(result, ensure_ascii=False, sort_keys=True)
    )


@pytest.mark.integration
def test_real_trust_directions_and_quantities(full_consistency_db, tmp_path):
    result = trust_checks(*full_consistency_db)
    write_trust_report(result, tmp_path)
    text = (tmp_path / "trust_table.md").read_text(encoding="utf-8")
    missing = result["cancellation_groups"]["missing"]
    assert f'{missing["cancelled"]}/{missing["deals"]}' in text
    print("TRUST_RESULT " + json.dumps(result, ensure_ascii=False, sort_keys=True))


@pytest.mark.integration
def test_real_golden_hashes(full_consistency_db):
    check_golden(full_consistency_db[2])
    print(
        "GOLDEN_RESULT "
        + json.dumps(full_consistency_db[2]["table_hashes"], sort_keys=True)
    )
