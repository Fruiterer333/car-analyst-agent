"""生成车辆拍卖领域默认数据集的固定快照。"""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_v1_snapshot import FIXTURES, encoded, snapshots


def main():
    with TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as patch:
        for name, value in snapshots(Path(directory), patch).items():
            target = FIXTURES / name
            if target.exists():
                raise ValueError(f"快照已存在：{target.name}")
            target.write_bytes(encoded(value))


if __name__ == "__main__":
    main()
