"""严格配置、进程间确定性、输入保护、维表逐行复制。"""

import ast
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import duckdb
import numpy as np
import pandas as pd
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# tests 不是包，遵循现有测试先设置 ROOT 的写法，辅助模块用测试目录导入。
from v2_support import SOURCE_DDL, small_v1, real_v1
from data.v2.config import ROOT as CONFIG_ROOT, Params, load_params, load_rules
from data.v2.foundation import (
    DIMENSION_KEYS,
    STREAM_NAMES,
    file_hash,
    portable_uniform,
    random_streams,
    read_source,
    table_hash,
    write_dimensions,
)
from data.v2.foundation import table_hash
from data.v2.generate import generate


def test_default_params_and_rules():
    params = load_params()
    rules = load_rules()
    assert params.seed == 20261203
    assert params.time_anchor_source == "meta.data_max_date"
    assert params.inspect_lead_days_weights == [5, 20, 25, 20, 10, 6, 4, 3, 3, 2, 2]
    assert params.trust_intervals.avg_runs_to_sell == [1.25, 1.50]
    assert len(rules.buyer_fee_tiers) == 4
    assert len(rules.inspector_channel_mix) == 6
    assert load_params(seed=123).seed == 123


@pytest.mark.parametrize(
    "mutation,match",
    [
        ("missing", "inspection_missing_share"),
        ("extra", "extra"),
        ("string", "seed"),
        ("bool", "seed"),
        ("negative_seed", "seed"),
        ("probability", "inspection_missing_share"),
        ("nan", "no_sale_base"),
        ("weights", "weights"),
        ("date", "legacy_cutoff"),
        ("range", "bounds"),
        ("trust", "lower bound"),
        ("cancel", "cancel probability"),
    ],
)
def test_invalid_params(mutation, match):
    data = load_params().model_dump()
    if mutation == "missing":
        del data["inspection_missing_share"]
    elif mutation == "extra":
        data["unknown_parameter"] = 1
    elif mutation == "string":
        data["seed"] = "123"
    elif mutation == "bool":
        data["seed"] = True
    elif mutation == "negative_seed":
        data["seed"] = -1
    elif mutation == "probability":
        data["inspection_missing_share"] = 1.1
    elif mutation == "nan":
        data["no_sale_base"] = float("nan")
    elif mutation == "weights":
        data["inspect_lead_days_weights"] = [0] * 11
    elif mutation == "date":
        data["legacy_cutoff"] = "not-a-date"
    elif mutation == "range":
        data["pre_lot_gap_days"] = [21, 7]
    elif mutation == "trust":
        data["trust_intervals"]["avg_runs_to_sell"] = [1.5, 1.25]
    elif mutation == "cancel":
        data["cancel_base"] = 1.0
    with pytest.raises(ValueError, match=match):
        Params.model_validate(data)


@pytest.mark.parametrize(
    "filename,old,new,match",
    [
        ("buyer_fee_tiers.csv", "1000,5000", "999,5000", "non-overlapping"),
        ("buyer_fee_tiers.csv", "1000,5000", "1001,5000", "continuous"),
        ("buyer_fee_tiers.csv", "15000,,", "15000,20000,", "unbounded"),
        ("buyer_fee_tiers.csv", "150,0", "-150,0", "fixed"),
        ("seller_fee.csv", "0.005", "nan", "rate"),
        ("inspector_channel_mix.csv", "0.70,0.20,0.10", "0.80,0.20,0.10", "sum to 1"),
        ("inspector_channel_mix.csv", "rental,", "dealer,", "exactly once"),
        ("buyer_fee_tiers.csv", "lower,upper", "lower,unexpected", "columns"),
    ],
)
def test_invalid_rules(tmp_path, filename, old, new, match):
    target = tmp_path / "rules"
    shutil.copytree(CONFIG_ROOT / "rules", target)
    path = target / filename
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=match):
        load_rules(target)


def test_random_streams_isolated():
    left, right = random_streams(20261203), random_streams(20261203)
    assert tuple(left) == STREAM_NAMES
    for name in STREAM_NAMES:
        np.testing.assert_array_equal(left[name].random(12), right[name].random(12))
    left["inspections"].random(10000)
    for name in STREAM_NAMES:
        if name != "inspections":
            np.testing.assert_array_equal(left[name].random(20), right[name].random(20))
    values = [
        random_streams(20261203)[name].random(20).tolist() for name in STREAM_NAMES
    ]
    assert all(values[i] != values[j] for i in range(len(values)) for j in range(i))
    assert random_streams(1)["prices"].random() != random_streams(2)["prices"].random()


@pytest.mark.parametrize("size", [None, 0, 17, (3, 4)])
def test_portable_uniform_separate_rounding_and_rng_consumption(size):
    rng, reference, native = [np.random.default_rng(20261203) for _ in range(3)]
    low, high = 30.0, 60.0
    u = reference.random(size)

    # 逐个 Python float 运算给出两次舍入参考值，不调用平台 C uniform。
    def separate(value):
        scaled = (high - low) * float(value)
        return low + scaled

    expected = (
        separate(u)
        if size is None
        else np.array([separate(value) for value in u.flat]).reshape(u.shape)
    )
    np.testing.assert_array_equal(portable_uniform(rng, low, high, size), expected)
    native.uniform(low, high, size)
    following = rng.random(20)
    np.testing.assert_array_equal(following, native.random(20))
    np.testing.assert_array_equal(following, reference.random(20))


def test_generator_uniform_calls_are_absent():
    calls = []
    for path in sorted((ROOT / "data" / "v2").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "uniform"
            ):
                calls.append(f"{path.name}:{node.lineno}")
    assert calls == [], f"platform-dependent uniform calls: {calls}"


def hash_frame():
    return pd.DataFrame(
        {
            "id": pd.Series([2, 1], dtype="int64"),
            "value": [1.5, np.nan],
            "text": ["甲", None],
            "date": pd.to_datetime(["2015-01-01", None]),
        }
    )


def test_hash_order_schema_and_content():
    frame = hash_frame()
    original = table_hash(frame, "id")
    assert table_hash(frame.iloc[::-1], "id") == original
    changed = frame.copy()
    changed.loc[0, "value"] = 2.5
    assert table_hash(changed, "id") != original
    assert table_hash(frame[list(reversed(frame.columns))], "id") != original
    assert table_hash(frame.astype({"id": "int32"}), "id") != original
    with pytest.raises(ValueError, match="unique"):
        table_hash(pd.concat([frame, frame]), "id")
    with pytest.raises(ValueError, match="non-null"):
        table_hash(pd.DataFrame({"id": [None], "value": [1]}), "id")


def run_python(script, hash_seed):
    env = dict(os.environ, PYTHONHASHSEED=str(hash_seed))
    # 外部网络记录插件（如已启用）可用时子进程同步装载；干净克隆仍执行全部业务断言。
    prelude = (
        "import netrec\n" if importlib.util.find_spec("netrec") is not None else ""
    )
    return subprocess.run(
        [sys.executable, "-c", prelude + script],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )


def test_hash_across_independent_processes():
    script = """import pandas as pd
from data.v2.foundation import table_hash
frame = pd.DataFrame({'id': pd.Series([2,1], dtype='int64'), 'value': [1.5, None],
                      'text': ['甲', None], 'date': pd.to_datetime(['2015-01-01', None])})
print(table_hash(frame, 'id'))
"""
    outputs = [run_python(script, value).stdout for value in (0, 1)]
    assert outputs[0].splitlines()[0] == outputs[1].splitlines()[0]
    if importlib.util.find_spec("netrec") is not None:
        assert all("[netrec] total blocked connects=0" in output for output in outputs)


def assert_dimensions(source, output):
    with duckdb.connect(
        str(source), read_only=True, config={"threads": 1}
    ) as left, duckdb.connect(
        str(output), read_only=True, config={"threads": 1}
    ) as right:
        names = right.execute(
            "SELECT table_name FROM information_schema.tables ORDER BY table_name"
        ).fetchall()
        assert names == [
            (name,)
            for name in sorted(
                [
                    *DIMENSION_KEYS,
                    "vehicles",
                    "auction_lots",
                    "inspections",
                    "deals",
                    "meta",
                ]
            )
        ]
        for name in sorted(DIMENSION_KEYS):
            key = DIMENSION_KEYS[name]
            query = f"SELECT * FROM {name} ORDER BY {key}"
            assert left.execute(query).fetchall() == right.execute(query).fetchall()
            assert (
                left.execute(f"DESCRIBE {name}").fetchall()
                == right.execute(f"DESCRIBE {name}").fetchall()
            )


def test_small_dimension_copy_and_input_unchanged(small_v1, tmp_path):
    before = file_hash(small_v1)
    output = tmp_path / "out.duckdb"
    result = generate(small_v1, output)
    assert result["stage"] == "complete database"
    assert result["source_rows_selected"] == 430
    assert result["v1_sha256_before"] == result["v1_sha256_after"] == before
    assert file_hash(small_v1) == before
    assert small_v1.stat().st_mode & 0o222 == 0
    assert_dimensions(small_v1, output)
    with pytest.raises(FileExistsError, match="overwrite"):
        generate(small_v1, output)
    result2 = generate(small_v1, output, overwrite=True)
    assert result["table_hashes"] == result2["table_hashes"]


@pytest.mark.parametrize("alias", ["same", "symlink", "hardlink"])
def test_never_overwrite_input(small_v1, tmp_path, alias):
    output = small_v1
    if alias != "same":
        output = tmp_path / "alias.duckdb"
        if alias == "symlink":
            output.symlink_to(small_v1)
        else:
            os.link(small_v1, output)
    before = file_hash(small_v1)
    with pytest.raises(ValueError, match="v1 input"):
        generate(small_v1, output, overwrite=True)
    assert file_hash(small_v1) == before


def test_failed_write_keeps_old_output(small_v1, tmp_path):
    output = tmp_path / "out.duckdb"
    generate(small_v1, output)
    before = file_hash(output)
    tables, schemas = read_source(small_v1)
    tables["sellers"] = pd.concat([tables["sellers"], tables["sellers"]])
    with pytest.raises(ValueError, match="unique"):
        write_dimensions(small_v1, output, tables, schemas, overwrite=True)
    assert file_hash(output) == before


@pytest.mark.parametrize("fraction", [0, -0.1, 1.1, float("nan"), float("inf")])
def test_sample_fraction_validation(small_v1, fraction):
    with pytest.raises(ValueError, match="sample_frac"):
        read_source(small_v1, fraction)


def test_stable_vin_sampling(small_v1):
    full, _ = read_source(small_v1)
    sampled, _ = read_source(small_v1, 0.5)
    again, _ = read_source(small_v1, 0.5)
    pd.testing.assert_frame_equal(sampled["sales"], again["sales"])
    assert 0 < len(sampled["sales"]) < len(full["sales"])
    selected = sampled["sales"].vin.unique()
    pd.testing.assert_frame_equal(
        sampled["sales"],
        full["sales"].loc[full["sales"].vin.isin(selected)].reset_index(drop=True),
    )
    for name in sorted(DIMENSION_KEYS):
        pd.testing.assert_frame_equal(full[name], sampled[name])


def test_fixture_boundary_cases(small_v1):
    tables, _ = read_source(small_v1)
    sales = tables["sales"]
    repeated = sales.loc[sales.vin == "00000000000000001"]
    assert len(repeated) == 5
    assert repeated.sale_date.duplicated().any()
    assert (repeated.sale_date.diff().dt.days == 3).any()
    assert repeated.model.nunique() == 2
    assert (repeated.odometer.diff() < 0).any()
    assert sales.sale_date.max() == pd.Timestamp("2015-07-21")
    assert sales.sale_date.min() == pd.Timestamp("2014-01-01")
    assert (sales.sale_date == pd.Timestamp("2015-07-19")).any()
    assert (sales.selling_price == 1).any() and (sales.mmr == 0).any()
    assert (
        sales[["condition", "odometer", "make", "body_type"]].isna().all(axis=1).any()
    )
    tied = sales.loc[sales.vin == "00000000000000421"].sort_values("sale_id")
    assert tied.trim.value_counts().to_dict() == {"z_first": 2, "a_later": 2}
    assert tied.iloc[0].trim == "z_first"  # 最早值不同于字典序最小值。
    assert tied.sale_id.tolist() == [421, 422, 423, 424]
    for vin, gap in [("00000000000000425", 7), ("00000000000000427", 8)]:
        pair = sales.loc[sales.vin == vin].sort_values("sale_id")
        assert len(pair) == 2
        assert pair.sale_date.diff().dt.days.iloc[1] == gap


def test_cli_independent_builds_and_custom_params(small_v1, tmp_path):
    params = load_params().model_dump()
    params["seed"] = 123
    params_path = tmp_path / "params.yaml"
    params_path.write_text(yaml.safe_dump(params), encoding="utf-8")
    reports = []
    for seed in (0, 1):
        output = tmp_path / f"out-{seed}.duckdb"
        args = [
            "--v1-db",
            str(small_v1),
            "--out",
            str(output),
            "--params",
            str(params_path),
            "--sample-frac",
            "0.5",
            "--seed",
            "42",
            "--report-dir",
            str(tmp_path / f"report-{seed}"),
        ]
        script = "from data.v2.generate import main\nmain(" + repr(args) + ")"
        result = run_python(script, seed)
        report = json.JSONDecoder().raw_decode(result.stdout)[0]
        assert report["seed"] == 42
        if importlib.util.find_spec("netrec") is not None:
            assert "[netrec] total blocked connects=0" in result.stdout
        assert_dimensions(small_v1, output)
        reports.append(report)
    assert reports[0]["table_hashes"] == reports[1]["table_hashes"]


@pytest.mark.integration
def test_real_schema_matches_fixture(real_v1, small_v1):
    with duckdb.connect(
        str(real_v1), read_only=True, config={"threads": 1}
    ) as real, duckdb.connect(
        str(small_v1), read_only=True, config={"threads": 1}
    ) as small:
        for name in sorted(SOURCE_DDL):
            assert (
                real.execute(f"DESCRIBE {name}").fetchall()
                == small.execute(f"DESCRIBE {name}").fetchall()
            )


@pytest.mark.integration
def test_real_dimensions_preserved(real_v1, tmp_path):
    output = tmp_path / "v2.duckdb"
    report = generate(real_v1, output)
    assert report["source_rows_selected"] == 558799
    assert report["v1_sha256_before"] == report["v1_sha256_after"]
    assert_dimensions(real_v1, output)
