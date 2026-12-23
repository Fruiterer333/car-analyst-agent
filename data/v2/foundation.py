"""具名随机流、稳定内容哈希、只读输入和维表写出。"""

import hashlib
import json
import math
import os
from pathlib import Path
import uuid

import duckdb
import numpy as np
import pandas as pd

# 名单顺序固定，只能在末尾追加；使用不同流的步骤不共享随机状态。
STREAM_NAMES = (
    "vehicles",
    "synthetic_vehicles",
    "pre_lots",
    "prices",
    "inspections",
    "deals",
    "buyers",
    "inspection_missing",
    "inspection_duplicates",
    "inspection_legacy",
    "inspection_channels",
    "inspection_damage",
    "inspection_times",
    "post_sale",
    "withdrawals",
    "unsold_lots",
)
DIMENSION_KEYS = {
    "makes": "make",
    "sellers": "seller_id",
    "regions": "state",
    "body_types": "body_type",
}
SOURCE_KEYS = {"sales": "sale_id", **DIMENSION_KEYS, "meta": "key"}


def random_streams(seed):
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError("seed must be a nonnegative integer")
    children = np.random.SeedSequence(seed).spawn(len(STREAM_NAMES))
    return {
        name: np.random.default_rng(child)
        for name, child in zip(STREAM_NAMES, children)
    }


def portable_uniform(rng, low, high, size=None):
    """与 uniform 消耗相同随机数，乘法和加法分开舍入，避免平台 FMA 差异。"""
    u = rng.random(size)
    width = float(high) - float(low)
    if size is None:
        scaled = width * float(u)
        return float(low) + scaled
    scaled = np.multiply(width, u)
    return np.add(float(low), scaled)


def table_hash(frame, primary_key):
    """按主键稳定排序，SHA-256 汇总列名/dtype 和 pandas 行哈希。

    不包括索引。行哈希使用固定默认 hash_key，再编码为小端 uint64；
    列名与 dtype 以紧凑 UTF-8 JSON 编码。依赖版本随 golden 一起冻结。
    """
    keys = [primary_key] if isinstance(primary_key, str) else list(primary_key)
    if not keys or not frame.columns.is_unique:
        raise ValueError("primary key required and column names must be unique")
    if frame[keys].isna().any().any() or frame.duplicated(keys).any():
        raise ValueError("primary key must be non-null and unique")
    ordered = frame.sort_values(keys, kind="stable").reset_index(drop=True)
    schema = [
        (str(name), str(dtype)) for name, dtype in zip(ordered.columns, ordered.dtypes)
    ]
    digest = hashlib.sha256(
        json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    digest.update(b"\n")
    hashes = pd.util.hash_pandas_object(ordered, index=False).to_numpy(dtype="<u8")
    digest.update(hashes.tobytes())
    return digest.hexdigest()


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def vin_selected(vin, fraction):
    """按 VIN 的 SHA-256 选样，独立于种子；同 VIN 的全部成交同进同出。"""
    if not isinstance(vin, str) or not vin:
        raise ValueError("vin must be a nonempty string")
    score = int.from_bytes(hashlib.sha256(vin.encode("utf-8")).digest(), "big")
    numerator, denominator = fraction.as_integer_ratio()
    return score * denominator < numerator * (1 << 256)


def read_source(path, sample_frac=1.0):
    if (
        isinstance(sample_frac, bool)
        or not math.isfinite(sample_frac)
        or not 0 < sample_frac <= 1
    ):
        raise ValueError("sample_frac must be finite and in (0, 1]")
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    tables, schemas = {}, {}
    with duckdb.connect(str(path), read_only=True, config={"threads": 1}) as conn:
        for name in sorted(SOURCE_KEYS):
            schemas[name] = conn.execute(f'DESCRIBE "{name}"').fetchall()
            key = SOURCE_KEYS[name]
            tables[name] = conn.execute(
                f'SELECT * FROM "{name}" ORDER BY "{key}"'
            ).fetchdf()
    sales = tables["sales"]
    if sales.empty or sales.sale_id.isna().any() or sales.sale_id.duplicated().any():
        raise ValueError("sales: nonempty source with unique sale_id required")
    if sales.vin.isna().any() or sales.sale_date.isna().any():
        raise ValueError("sales: vin and sale_date must be non-null")
    meta = tables["meta"].set_index("key")["value"].to_dict()
    for name in ("data_min_date", "data_max_date", "sparse_periods"):
        if name not in meta:
            raise ValueError(f"meta: missing {name}")
    if pd.Timestamp(meta["data_min_date"]) != sales.sale_date.min():
        raise ValueError("meta.data_min_date differs from sales")
    if pd.Timestamp(meta["data_max_date"]) != sales.sale_date.max():
        raise ValueError("meta.data_max_date differs from sales")
    if not isinstance(json.loads(meta["sparse_periods"]), list):
        raise ValueError("meta.sparse_periods must contain a JSON list")
    if sample_frac < 1:
        selected = {
            vin: vin_selected(vin, float(sample_frac))
            for vin in sorted(sales.vin.unique())
        }
        tables["sales"] = sales.loc[sales.vin.map(selected)].reset_index(drop=True)
        if tables["sales"].empty:
            raise ValueError("sample_frac selected no vehicles")
    return tables, schemas


def _quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def create_source_table(conn, name, schema, primary_key):
    """维表两种写出入口共用原始列类型、非空约束和主键定义。"""
    definitions = []
    for column, dtype, nullable, constraint, default, extra in schema:
        definition = f"{_quote(column)} {dtype}"
        if column == primary_key:
            definition += " PRIMARY KEY"
        elif nullable == "NO":
            definition += " NOT NULL"
        definitions.append(definition)
    conn.execute(f'CREATE TABLE {_quote(name)} ({", ".join(definitions)})')


def validate_destination(source, destination, overwrite):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if source == destination or (
        destination.exists() and os.path.samefile(source, destination)
    ):
        raise ValueError(
            "output must not be the v1 input (including aliases and hard links)"
        )
    if destination.exists() and not overwrite:
        raise FileExistsError(
            f"{destination}: output exists; pass --overwrite explicitly"
        )
    return destination


def write_dimensions(source, destination, tables, schemas, *, overwrite=False):
    """在同目录临时库内事务写入，关闭后原子改名；失败时保留临时库便于检查。"""
    destination = validate_destination(source, destination, overwrite)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(
        f"{destination.stem}.staging-{uuid.uuid4().hex}.duckdb"
    )
    with duckdb.connect(str(temporary), config={"threads": 1}) as conn:
        conn.execute("BEGIN TRANSACTION")
        for name in sorted(DIMENSION_KEYS):
            frame = tables[name]
            key = DIMENSION_KEYS[name]
            table_hash(frame, key)  # 写入前验证主键。
            create_source_table(conn, name, schemas[name], key)
            conn.register("_dimension_frame", frame)
            conn.execute(
                f"INSERT INTO {_quote(name)} SELECT * FROM _dimension_frame ORDER BY {_quote(key)}"
            )
            conn.unregister("_dimension_frame")
        conn.execute("COMMIT")
        conn.execute("CHECKPOINT")
    # 防止生成期间输出被另一个普通调用创建；输入别名也再次核对。
    validate_destination(source, destination, overwrite)
    os.replace(temporary, destination)
    return destination
