"""整库构建与原子写入，元数据独立于八张业务表。"""

import json
import os
from pathlib import Path
import uuid

import duckdb
import pandas as pd

from data.v2.foundation import (
    DIMENSION_KEYS,
    _quote,
    create_source_table,
    table_hash,
    validate_destination,
)

TABLE_KEYS = {
    **DIMENSION_KEYS,
    "vehicles": "vin",
    "auction_lots": "lot_id",
    "inspections": "inspection_id",
    "deals": "deal_id",
}
CORE_DDL = {
    "vehicles": """vin VARCHAR PRIMARY KEY, year INTEGER, make VARCHAR, model VARCHAR, trim VARCHAR,
        body_type VARCHAR, transmission VARCHAR, color VARCHAR, interior VARCHAR, first_seen_date DATE""",
    "auction_lots": """lot_id INTEGER PRIMARY KEY, vin VARCHAR, inspection_id INTEGER, seller_id INTEGER,
        state VARCHAR, auction_date DATE, run_number INTEGER, mmr DOUBLE, reserve_price DOUBLE,
        start_price DOUBLE, high_bid DOUBLE, bid_count INTEGER, status VARCHAR""",
    "inspections": """inspection_id INTEGER PRIMARY KEY, vin VARCHAR, inspected_at TIMESTAMP,
        odometer DOUBLE, condition_grade DOUBLE, grade_scale VARCHAR, report_version VARCHAR,
        damage_count INTEGER, has_structural_damage BOOLEAN, inspector_channel VARCHAR""",
    "deals": """deal_id INTEGER PRIMARY KEY, lot_id INTEGER UNIQUE, deal_date DATE, deal_type VARCHAR,
        hammer_price DOUBLE, buyer_fee DOUBLE, seller_fee DOUBLE, buyer_total DOUBLE,
        status VARCHAR, cancel_date DATE, buyer_id INTEGER""",
    "meta": "key VARCHAR PRIMARY KEY, value VARCHAR",
}


def make_meta(source, tables, params):
    meta = source["meta"].set_index("key").value.to_dict()
    sparse = json.loads(meta["sparse_periods"])
    times = {}
    for field, table in [
        ("auction_date", "auction_lots"),
        ("deal_date", "deals"),
        ("inspected_at", "inspections"),
    ]:
        values = tables[table][field]
        times[field] = {
            "min": str(pd.Timestamp(values.min())),
            "max": str(pd.Timestamp(values.max())),
            "sparse_periods": [] if field == "inspected_at" else sparse,
        }
    meta.update(
        {
            "time_fields": json.dumps(times, sort_keys=True),
            "dataset": "v2",
            "generator_version": "2.0.0",
            "seed": str(params.seed),
            "v1_row_count": str(len(source["sales"])),
        }
    )
    for name in sorted(TABLE_KEYS):
        meta[f"{name}_row_count"] = str(len(tables[name]))
    return pd.DataFrame(sorted(meta.items()), columns=["key", "value"])


def write_database(source, destination, tables, schemas, *, overwrite=False):
    destination = validate_destination(source, destination, overwrite)
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = destination.with_name(
        f"{destination.stem}.staging-{uuid.uuid4().hex}.duckdb"
    )
    hashes = {}
    with duckdb.connect(str(staging), config={"threads": 1}) as conn:
        conn.execute("BEGIN TRANSACTION")
        for name in sorted(tables):
            key = "key" if name == "meta" else TABLE_KEYS[name]
            table_hash(tables[name], key)  # 拒绝空/重复主键。
            if name in CORE_DDL:
                ddl = CORE_DDL[name]
                conn.execute(f"CREATE TABLE {_quote(name)} ({ddl})")
            else:
                create_source_table(conn, name, schemas[name], key)
            conn.register("_output_frame", tables[name])
            conn.execute(
                f"INSERT INTO {_quote(name)} SELECT * FROM _output_frame ORDER BY {_quote(key)}"
            )
            conn.unregister("_output_frame")
        conn.execute("COMMIT")
        for name in sorted(TABLE_KEYS):
            frame = conn.execute(
                f"SELECT * FROM {_quote(name)} ORDER BY {_quote(TABLE_KEYS[name])}"
            ).fetchdf()
            hashes[name] = table_hash(frame, TABLE_KEYS[name])
        conn.execute("CHECKPOINT")
    validate_destination(source, destination, overwrite)
    os.replace(staging, destination)
    return hashes
