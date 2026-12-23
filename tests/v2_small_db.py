"""车辆拍卖领域小型八表库与关联陷阱。"""

from datetime import date, datetime, timedelta
import json
from pathlib import Path

import duckdb
import pytest

from data.v2.database import CORE_DDL
from v2_support import SOURCE_DDL


def make_database(path):
    path = Path(path)
    with duckdb.connect(str(path), config={'threads': 1}) as conn:
        for name in ('makes', 'sellers', 'regions', 'body_types'):
            conn.execute(f'CREATE TABLE {name} ({SOURCE_DDL[name]})')
        for name, ddl in CORE_DDL.items():
            conn.execute(f'CREATE TABLE {name} ({ddl})')
        for index in range(1, 31):
            vin = f'{index:017d}'
            day = date(2015, 1, 1) + timedelta(days=index * 3)
            conn.execute('INSERT INTO makes VALUES (?, ?, ?, ?)', [f'brand_{index}', f'品牌{index}', 'mass', 'domestic'])
            conn.execute('INSERT INTO sellers VALUES (?, ?, ?, ?, ?)', [index, f'seller_{index}', f'seller_{index}', 'dealer', 999])
            conn.execute('INSERT INTO regions VALUES (?, ?, ?, ?, ?)', [f'r{index}', f'地区{index}', 'west', '西部', 'us'])
            conn.execute('INSERT INTO body_types VALUES (?, ?)', [f'body_{index}', f'车身{index}'])
            conn.execute('INSERT INTO vehicles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                         [vin, 2010, f'brand_{index}', f'model_{index}', 'base', f'body_{index}', 'automatic', 'white', 'black', day])
            for offset in (0, 1):
                inspection_id = index * 2 - offset
                conn.execute('INSERT INTO inspections VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                             [inspection_id, vin, datetime.combine(day - timedelta(days=offset), datetime.min.time()),
                              10000.0 + index, 4.0, '5pt', 'current', 0, False, 'onsite'])
            conn.execute('INSERT INTO auction_lots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                         [index, vin, index*2, index, f'r{index}', day, 1, 10000.0, 8000.0, 5000.0, 9000.0, 3, 'sold'])
            conn.execute('INSERT INTO deals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                         [index, index, day, 'hammer', 9000.0+index, 100.0, 50.0, 9150.0+index,
                          'cancelled' if index % 5 == 0 else 'completed', day if index % 5 == 0 else None, index])
        times = {name: {'min': '2015-01-01', 'max': '2015-04-01'}
                 for name in ('deal_date', 'auction_date', 'inspected_at')}
        meta = dict(data_min_date='2015-01-01', data_max_date='2015-04-01', sparse_periods='[]',
                    time_fields=json.dumps(times), inspections_row_count='60', deals_row_count='30',
                    auction_lots_row_count='30', vehicles_row_count='30')
        conn.executemany('INSERT INTO meta VALUES (?, ?)', sorted(meta.items()))
    return path


@pytest.fixture(scope='module')
def small_v2(tmp_path_factory):
    return make_database(tmp_path_factory.mktemp('eight-tables') / 'auction.duckdb')


@pytest.fixture(scope='module')
def golden_v2(tmp_path_factory):
    from data.v2.generate import generate
    source = Path(__file__).resolve().parents[1] / 'data/car_sales.duckdb'
    if not source.is_file():
        pytest.skip('真实 v1 库不存在')
    output = tmp_path_factory.mktemp('golden-tools') / 'auction.duckdb'
    generate(source, output)
    return output
