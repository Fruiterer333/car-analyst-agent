"""车辆拍卖领域默认成交数据集。"""

from pathlib import Path

from dataset.profile import DatasetProfile

PROFILE = DatasetProfile(
    name="v1",
    db_path=Path("data/car_sales.duckdb"),
    semantic_path=Path("semantic/metrics.yaml"),
)
