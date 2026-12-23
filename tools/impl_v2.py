"""车辆拍卖领域八表工具实现。"""

import json
import os
from pathlib import Path

import duckdb

from dataset import resolve_tool_profile
from dataset.v2 import require_database
from dataset.v2_layer import load_layer
from tools.errors import ToolError, failure, success
from tools.harness import check_sql
from tools.impl import Tools, MAX_STORED_ROWS, CONNECTION_SETTINGS, score


class ToolsV2(Tools):
    def __init__(self, db_path, semantic_path, store, sql_timeout_s=10, python_timeout_s=30, *, profile=None):
        self.profile = resolve_tool_profile(profile or 'v2')
        require_database(db_path)
        self.db_path = str(Path(db_path).resolve())
        self.layer = load_layer(Path(semantic_path).parent)
        self.store = store
        self.sql_timeout_s = sql_timeout_s
        self.python_timeout_s = python_timeout_s
        self.max_stored_rows = MAX_STORED_ROWS
        self.guard_mode = os.environ.get('DATASET_GUARD', 'block')
        if self.guard_mode not in ('block', 'warn', 'off'):
            raise ValueError('DATASET_GUARD 只允许 block、warn、off')
        from dataset.v2_guard import SQLGuard
        self.guard = SQLGuard() if self.guard_mode != 'off' else None
        with self.connect() as conn:
            self.meta = dict(conn.execute('SELECT key, value FROM meta').fetchall())
            self.assembly = self.layer.assembler(self.meta, connection=conn)

    def describe_schema(self):
        tables = []
        with self.connect() as conn:
            for name, table in self.assembly.tables.items():
                columns = []
                for column, sql_type, *_ in conn.execute(f'DESCRIBE {name}').fetchall():
                    doc = self.assembly.columns[name][column]
                    columns.append(dict(name=column, type=sql_type, description=doc['description'],
                                        values=doc.get('values'), notes=doc['description']))
                tables.append({**table, 'columns': columns})
        return success(tables=tables, relationships=list(self.assembly.relationships.values()),
                       time_fields=list(self.assembly.times.values()), conventions=self.layer.dataset.conventions)

    def metrics_lookup(self, query, top_k=5):
        matches = []
        for kind, entries in [('metric', self.assembly.metrics), ('dimension', self.assembly.dimensions),
                              ('time_range', self.assembly.ranges)]:
            for name, definition in entries.items():
                terms = [name, definition['label'], *definition.get('synonyms', [])]
                value = 1.0 if query == '*' else max((score(query, term) for term in terms if term and query), default=0)
                if value <= 0.2:
                    continue
                item = dict(kind=kind, name=name, label=definition['label'], score=value, definition=definition)
                if kind == 'metric':
                    compiled = self.assembly.compile_query(name)
                    explanation = compiled['explain']
                    start, end = self.assembly.bounds(definition['default_time_range'], self.meta, definition['time_field'])
                    item.update(base_table=definition['base_table'], filters=definition['filters'],
                                time_field=definition['time_field'], time_column=explanation['time_column'],
                                from_clause=self.assembly.from_sql(definition['base_table'], explanation['joins']),
                                where=' AND '.join(f'({part})' for part in explanation['filters']),
                                start=start.date().isoformat(), end=end.date().isoformat())
                elif kind == 'dimension':
                    item['join_path'] = definition['join_path']
                else:
                    item['bounds_by_metric'] = {}
                    for metric, entry in self.assembly.metrics.items():
                        start, end = self.assembly.bounds(name, self.meta, entry['time_field'])
                        item['bounds_by_metric'][metric] = dict(time_field=entry['time_field'],
                                                               start=start.date().isoformat(), end=end.date().isoformat())
                matches.append(item)
        matches.sort(key=lambda item: (-item['score'], item['name']))
        context = {key: self.meta[key] for key in ('data_min_date', 'data_max_date')}
        context['sparse_periods'] = json.loads(self.meta['sparse_periods'])
        return success(matches=matches if query == '*' else matches[:top_k], data_context=context)

    def compile_metric_sql(self, metric, dimension=None, time_range=None, start=None, end=None, filters=None):
        try:
            compiled = self.assembly.compile_query(metric, dimension, time_range, start, end, filters)
        except ValueError as exc:
            return failure('invalid_input', str(exc))
        if compiled['unreachable']:
            missing = compiled['unreachable']['dimension']
            base = self.assembly.metrics[metric]['base_table']
            reachable = [name for name, dim in self.assembly.dimensions.items() if self.assembly.dimension_edges(base, dim) is not None]
            alternatives = [name for name, entry in self.assembly.metrics.items()
                            if self.assembly.dimension_edges(entry['base_table'], self.assembly.dimensions[missing]) is not None]
            return {**failure('invalid_input', compiled['unreachable']['reason']), 'unreachable': {
                **compiled['unreachable'], 'reachable_dimensions': reachable, 'alternative_metrics': alternatives}}
        warnings = []
        for name, value in (filters or {}).items():
            if "DATE_TRUNC('month'" in self.assembly.dimensions[name]['column']:
                for item in value if isinstance(value, list) else [value]:
                    if item is not None and self.assembly.date_value(name, item).day != 1:
                        warnings.append(f'月份维度 {name} 使用非月首日期，可能没有匹配行')
        return success(sql=compiled['sql'], explain=compiled['explain'], warnings=warnings)

    def check_tables(self, sql):
        return self.guard.check(sql) if self.guard is not None else []

    def run_sql(self, sql, max_rows=50):
        sql = check_sql(sql)
        issues = self.check_tables(sql)
        errors = [item for item in issues if item['severity'] == 'error']
        if self.guard_mode == 'block' and errors:
            errors.sort(key=lambda item: item['rule'] != 'R3')
            return failure('invalid_input', '; '.join(item['message'] for item in errors))
        result = super().run_sql(sql, max_rows)
        if issues:
            result['guard_warnings'] = [{key: item[key] for key in ('rule', 'message')} for item in issues]
        return result
