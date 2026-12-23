"""车辆拍卖领域工具、服务和评测的原始接口字节基线。"""

import importlib.util
from pathlib import Path

import pytest

DIRECTORY = Path(__file__).parent / 'fixtures/v1_baseline'
spec = importlib.util.spec_from_file_location('baseline_capture', DIRECTORY / 'generate.py')
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)


@pytest.mark.parametrize('name', ['tools.json', 'server.json', 'eval.json'])
def test_original_interface_bytes(name):
    assert baseline.capture_one(name) == (DIRECTORY / name).read_bytes()
