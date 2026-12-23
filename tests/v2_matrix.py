"""车辆拍卖领域查询矩阵摘要。

算法为 SHA-256，输入为按指标、维度、时间口径的声明顺序枚举所得 SQL，
用换行符连接（末尾不加换行）后的 UTF-8 字节；不分组位于维度列表之前。
"""

import hashlib
import json
from pathlib import Path

import duckdb

from dataset.v2_layer import load_layer

ALGORITHM = 'SHA-256'
INPUT = 'SQL strings in declared metric, dimension (scalar first), time-range order, joined with newline, no trailing newline, encoded as UTF-8'


def queries(database):
    with duckdb.connect(str(database), read_only=True, config={'threads': 1}) as conn:
        meta = dict(conn.execute('SELECT * FROM meta ORDER BY key').fetchall())
        assembly = load_layer().assembler(meta, connection=conn)
    result = []
    for metric in assembly.metrics:
        for dimension in [None, *assembly.dimensions]:
            for time_range in assembly.ranges:
                compiled = assembly.compile_query(metric, dimension, time_range)
                if compiled['sql'] is not None:
                    result.append(compiled['sql'])
    return result


def digest(database):
    sql = queries(database)
    return dict(algorithm=ALGORITHM, input_format=INPUT, count=len(sql),
                sha256=hashlib.sha256('\n'.join(sql).encode('utf-8')).hexdigest())


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('database', type=Path)
    print(json.dumps(digest(parser.parse_args().database), indent=2))
