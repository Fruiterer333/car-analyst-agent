from functools import lru_cache
import re

import duckdb
import yaml
from fastapi import APIRouter, HTTPException
from semantic.load import load_columns, load_semantic
from tools.impl import CONNECTION_SETTINGS


def overview_router(db_path, semantic, *, select_dataset=None):
    router = APIRouter(prefix='/api/data')

    def query(sql):
        try:
            with duckdb.connect(str(db_path), read_only=True, config=CONNECTION_SETTINGS) as db:
                return db.execute(sql).fetchall()
        except duckdb.Error:
            raise HTTPException(503, '数据概览不可用') from None

    def db_stamp():
        try:
            return db_path.stat().st_mtime_ns
        except OSError:
            raise HTTPException(503, '销售数据库不可用') from None

    @lru_cache(maxsize=64)
    def distinct(column, stamp):
        rows = query(f'SELECT DISTINCT "{column}" FROM sales_enriched WHERE "{column}" IS NOT NULL ORDER BY 1 LIMIT 50')
        return dict(source='distinct', values=[dict(value=str(value), label=None) for value, in rows])

    def multitable(dataset):
        if select_dataset is None:
            return None
        try:
            database, path = select_dataset(dataset)
        except ValueError as exc:
            raise HTTPException(503, str(exc)) from None
        return (database, path) if path.parent.name == 'semantic_v2' else None

    @router.get('/dimensions/{name}')
    def dimension(name: str, dataset: str | None = None):
        selected = multitable(dataset)
        if selected:
            from dataset.v2_layer import load_layer
            database, path = selected
            layer = load_layer(path.parent)
            assembly = layer.assembler()
            definition = assembly.dimensions.get(name)
            if definition is None:
                raise HTTPException(404, '未知维度')
            metric = next((key for key, entry in assembly.metrics.items()
                           if assembly.dimension_edges(entry['base_table'], definition) is not None), None)
            if metric is None:
                raise HTTPException(404, '维度不可达')
            with duckdb.connect(str(database), read_only=True, config=CONNECTION_SETTINGS) as db:
                base = assembly.metrics[metric]['base_table']
                edges = assembly.dimension_edges(base, definition)
                expression = definition['column']
                rows = db.execute(f'SELECT DISTINCT {expression} AS value FROM ' + assembly.from_sql(base, edges) +
                                  f' WHERE {expression} IS NOT NULL ORDER BY 1 LIMIT 50').fetchall()
            return dict(source='distinct', values=[dict(value=str(value), label=None) for value, in rows])
        try:
            dimensions = load_semantic(semantic).dimensions
            columns = load_columns(semantic.with_name('columns.yaml'))
        except (OSError, ValueError, yaml.YAMLError):
            raise HTTPException(503, '维度字典不可用') from None
        column = next((d.column for d in dimensions if d.name == name), None)
        if not column or not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', column):
            raise HTTPException(404, '未知维度')
        doc = columns.get(column)
        if doc and doc.values:
            return dict(source='semantic', values=[dict(value=k, label=v) for k, v in doc.values.items()])
        return distinct(column, db_stamp())

    @lru_cache(maxsize=1)
    def weekly(stamp):
        rows = query("""WITH counts AS (SELECT date_trunc('week',sale_date)::DATE AS week, count(*) AS n
                        FROM sales_enriched WHERE sale_date IS NOT NULL GROUP BY 1),
                        weeks AS (SELECT unnest(generate_series(min(week), max(week), interval '7 days'))::DATE AS week
                        FROM counts) SELECT week, coalesce(n,0) FROM weeks LEFT JOIN counts USING(week) ORDER BY week""")
        return [dict(week=week.isoformat(), count=count) for week, count in rows]

    @router.get('/weekly')
    def weeks(dataset: str | None = None):
        selected = multitable(dataset)
        if selected:
            with duckdb.connect(str(selected[0]), read_only=True, config=CONNECTION_SETTINGS) as db:
                rows = db.execute("SELECT date_trunc('week', deal_date)::DATE AS week, COUNT(*) FROM deals WHERE status='completed' GROUP BY 1 ORDER BY 1").fetchall()
            return [dict(week=week.isoformat(), count=count) for week, count in rows]
        return weekly(db_stamp())
    return router
