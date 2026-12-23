"""敏感性：真实投影不变量、单调性及固定抽样。"""

import copy
import hashlib
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data.v2.foundation import read_source, vin_selected
from data.v2.sensitivity import run_sensitivity, verify_variants
from v2_support import small_v1, real_v1


def test_sample_threshold_is_independent_sha256(small_v1):
    source, _ = read_source(small_v1)
    sampled, _ = read_source(small_v1, 0.05)
    selected = [
        vin
        for vin in sorted(source["sales"].vin.unique())
        if int(hashlib.sha256(vin.encode()).hexdigest(), 16) < 0.05 * (1 << 256)
    ]
    assert sorted(sampled["sales"].vin.unique()) == selected
    assert all(
        vin_selected(vin, 0.05) == (vin in selected)
        for vin in source["sales"].vin.unique()
    )


def test_small_sensitivity_all_variants(small_v1, tmp_path):
    # 小库仅检验单调不减，不以抽样比例强迫调参；不改变固定种子。
    # 比例断言如需使用：n>=50 时 max(0.1*p,3*sqrt(p*(1-p)/n))，n<50 只报告。
    # 原因是小样本抽样波动；真实库比例仍严格相对误差<10%。
    result = run_sensitivity(small_v1, tmp_path / "variants", sample_frac=1.0)
    assert len(result["variants"]) == 7
    assert result["source_rows"] == 430
    assert result["v1_sha256_before"] == result["v1_sha256_after"]
    corrupt = copy.deepcopy(result["variants"])
    corrupt["seed_plus_1"]["real_projection_hashes"]["deals"] = "changed"
    with pytest.raises(AssertionError, match="real projection"):
        verify_variants(corrupt)
    corrupt = copy.deepcopy(result["variants"])
    corrupt["cancel_base_0.5"]["metrics"]["cancel_rate"] = 1.0
    with pytest.raises(AssertionError, match="nonmonotone"):
        verify_variants(corrupt)


@pytest.mark.integration
def test_real_sensitivity_projection_and_monotonicity(real_v1, tmp_path):
    result = run_sensitivity(real_v1, tmp_path / "variants")
    verify_variants(result["variants"], strict=True)
    assert len(result["variants"]) == 7
    print(
        "SENSITIVITY_RESULT " + json.dumps(result, ensure_ascii=False, sort_keys=True)
    )
