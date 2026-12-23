"""车辆拍卖领域多表数据集的位置配置。"""

from pathlib import Path

from dataset.profile import DatasetProfile

PROFILE = DatasetProfile(name="v2", db_path=Path("data/car_auction_v2.duckdb"),
                         semantic_path=Path("semantic_v2/metrics.yaml"))


def require_database(path):
    if not Path(path).is_file():
        raise ValueError(f'v2 库缺失：{path}。生成命令：python -m data.v2.generate '
                         f'--v1-db data/car_sales.duckdb --out {path}')


FOLLOWUP_TIME_FIELDS = ('deal_date', 'auction_date', 'inspected_at')
