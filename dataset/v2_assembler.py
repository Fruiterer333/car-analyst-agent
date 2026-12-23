"""车辆拍卖领域多表语义查询装配。"""

from collections import deque
from datetime import date, datetime
import math
import re

import pandas as pd

from dataset.v2_time import bounds

BUSINESS_TABLES = {
    "vehicles",
    "inspections",
    "auction_lots",
    "deals",
    "makes",
    "sellers",
    "regions",
    "body_types",
}


def unique_index(items, kind):
    if not (isinstance(items, list) and items):
        raise ValueError(f"{kind}: nonempty list required")
    result = {}
    for item in items:
        if not (isinstance(item, dict)
            and isinstance(item.get("name"), str)
            and item["name"]):
            raise ValueError(f"{kind}: name required")
        if not (item["name"] not in result):
            raise ValueError(f'{kind}: duplicate name {item["name"]}')
        result[item["name"]] = item
    return result


class Assembler:
    """有限装配器：只沿已声明多→一边，维度规范路径按基表正向可达路径适配。"""

    def __init__(self, dataset, layer, columns, *, meta=None, dimension_types=None):
        self.meta = dict(meta or {})
        self.dimension_types = dict(dimension_types or {})
        if not (set(layer) == {
            "tables",
            "relationships",
            "time_fields",
            "metrics",
            "dimensions",
            "time_ranges",
        }):
            raise ValueError("语义定义无效")
        self.tables = unique_index(layer["tables"], "tables")
        self.relationships = unique_index(layer["relationships"], "relationships")
        self.times = unique_index(layer["time_fields"], "time_fields")
        self.metrics = unique_index(layer["metrics"], "metrics")
        self.dimensions = unique_index(layer["dimensions"], "dimensions")
        self.ranges = unique_index(layer["time_ranges"], "time_ranges")
        definitions = [*self.metrics, *self.dimensions, *self.times]
        if not (len(definitions) == len(set(definitions))):
            raise ValueError("duplicate definition name")
        if not (set(self.tables) == BUSINESS_TABLES):
            raise ValueError("语义定义无效")
        if not (set(dataset["db_tables_allowed"]) == BUSINESS_TABLES
            and len(dataset["db_tables_allowed"]) == 8):
            raise ValueError("语义定义无效")
        if not (dataset["name"] == "v2"):
            raise ValueError("语义定义无效")
        for key in [
            "data_background",
            "execute_entry",
            "time_anchor_text",
            "schema_header",
            "conventions",
            "gold_time_column",
        ]:
            if not (dataset.get(key)):
                raise ValueError(f"dataset: missing {key}")
        self.aliases = {table["alias"]: name for name, table in self.tables.items()}
        if not (len(self.aliases) == len(self.tables)):
            raise ValueError("duplicate table alias")
        self.column_docs = unique_index(columns["tables"], "column tables")
        if not (set(self.column_docs) == BUSINESS_TABLES | {"meta"}):
            raise ValueError("语义定义无效")
        self.columns = {
            name: unique_index(item["columns"], f"{name} columns")
            for name, item in self.column_docs.items()
        }
        for docs in self.columns.values():
            for item in docs.values():
                if not (isinstance(item.get("description"), str)
                    and item["description"].strip()):
                    raise ValueError("语义定义无效")
        for name, table in self.tables.items():
            if not (table["primary_key"] and set(table["primary_key"]) <= set(
                self.columns[name]
            )):
                raise ValueError("语义定义无效")
            for key in ["label", "grain", "notes"]:
                if not (table.get(key)):
                    raise ValueError(f"table: missing {key}")
        for rel in self.relationships.values():
            if not (rel["cardinality"] in [
                "many_to_one",
                "one_to_one",
            ]):
                raise ValueError("reverse fanout edge forbidden")
            if not (rel["join"] in ["inner", "left"]):
                raise ValueError("语义定义无效")
            for key in ["left", "right"]:
                table, column = rel[key].split(".")
                if not (table in self.tables and column in self.columns[table]):
                    raise ValueError("relationship endpoint missing")
        for items in [self.metrics, self.dimensions, self.times]:
            for item in items.values():
                if not (isinstance(item.get("synonyms"), list)):
                    raise ValueError("语义定义无效")
                if not (item.get("label") and item.get("notes")):
                    raise ValueError("语义定义无效")
        seen = set()
        for item in [
            *self.metrics.values(),
            *self.dimensions.values(),
            *self.times.values(),
        ]:
            # 同义词合并全局去重；标签不要求与该条同义词区分。
            for synonym in item["synonyms"]:
                if not (isinstance(synonym, str) and synonym and synonym not in seen):
                    raise ValueError("duplicate global synonym")
                seen.add(synonym)
        self.expression_tables(dataset["gold_time_column"])
        for time in self.times.values():
            self.expression_tables(time["column"])
        for metric in self.metrics.values():
            if not (metric["base_table"] in self.tables):
                raise ValueError("unknown base_table")
            if not (metric["time_field"] in self.times):
                raise ValueError("unknown time_field")
            if not (metric["default_time_range"] in self.ranges):
                raise ValueError("unknown default_time_range")
            if not (isinstance(metric["filters"], list)):
                raise ValueError("语义定义无效")
            self.check_declared_path(metric["join_path"])
            self.metric_edges(metric)
        for dim in self.dimensions.values():
            if not (dim["table"] in self.tables):
                raise ValueError("unknown dimension table")
            self.expression_tables(dim["column"])
            self.check_declared_path(dim["join_path"])
        if not (self.relationships["lot_inspection"]["join"] == "left"):
            raise ValueError("语义定义无效")
        if not (self.relationships["lot_inspection"].get("fanout_warning")):
            raise ValueError("语义定义无效")
        if not (self.relationships["inspection_vehicle"]["condition"]
            == "LOWER(i.vin) = v.vin"):
            raise ValueError("语义定义无效")

    def expression_tables(self, expression):
        result = set()
        for alias, column in re.findall(r"\b([a-z_]+)\.([a-z_]+)\b", expression):
            if not (alias in self.aliases):
                raise ValueError(f"unknown SQL alias {alias}")
            name = self.aliases[alias]
            if not (column in self.columns[name]):
                raise ValueError(f"unknown SQL column {alias}.{column}")
            result.add(name)
        return result

    def check_declared_path(self, path):
        if not (isinstance(path, list) and len(path) == len(
            set(path)
        )):
            raise ValueError("invalid join_path")
        available = set()
        for index, name in enumerate(path):
            if not (name in self.relationships):
                raise ValueError("unknown relationship in join_path")
            rel = self.relationships[name]
            left, right = rel["left"].split(".")[0], rel["right"].split(".")[0]
            if index == 0:
                available.add(left)
            if not (left in available):
                raise ValueError("disconnected join_path")
            available.add(right)

    def path(self, base, target):
        queue = deque([(base, [])])
        visited = {base}
        while queue:
            table, path = queue.popleft()
            if table == target:
                return path
            for name, rel in self.relationships.items():
                left, right = rel["left"].split(".")[0], rel["right"].split(".")[0]
                if left == table and right not in visited:
                    visited.add(right)
                    queue.append((right, path + [name]))
        return None

    def merge_paths(self, base, paths):
        available = {base}
        selected = []
        for path in paths:
            for name in path:
                rel = self.relationships[name]
                left, right = rel["left"].split(".")[0], rel["right"].split(".")[0]
                if not (left in available):
                    raise ValueError("join path not reachable from base")
                if right not in available:
                    selected.append(name)
                    available.add(right)
        return selected

    def metric_edges(self, metric):
        base = metric["base_table"]
        declared = metric["join_path"]
        paths = [declared]
        expressions = [
            metric["sql"],
            *metric["filters"],
            self.times[metric["time_field"]]["column"],
        ]
        for expression in expressions:
            for target in sorted(self.expression_tables(expression)):
                path = self.path(base, target)
                if not (path is not None):
                    raise ValueError("metric expression unreachable from base")
                paths.append(path)
        edges = self.merge_paths(base, paths)
        if not (set(edges) == set(
            declared
        )):
            raise ValueError("metric join_path omits expression dependencies")
        return edges

    def dimension_edges(self, base, dim):
        targets = self.expression_tables(dim["column"]) | {dim["table"]}
        paths = []
        for target in sorted(targets):
            path = self.path(base, target)
            if path is None:
                return None
            paths.append(path)
        # 文件维度路径以规范上拍入口表示；其他基表通过同一正向关系图补前缀或替换入口。
        return self.merge_paths(base, paths)

    def from_sql(self, base, edges):
        sql = f'{base} {self.tables[base]["alias"]}'
        for name in edges:
            rel = self.relationships[name]
            left, leftcol = rel["left"].split(".")
            right, rightcol = rel["right"].split(".")
            condition = rel.get(
                "condition",
                f'{self.tables[left]["alias"]}.{leftcol} = {self.tables[right]["alias"]}.{rightcol}',
            )
            sql += f' {rel["join"].upper()} JOIN {right} {self.tables[right]["alias"]} ON {condition}'
        return sql

    def bounds(self, name, meta, time_field):
        return bounds(name, meta, time_field)

    def bind_dimension_types(self, connection):
        source = ", ".join(f'{name} {table["alias"]}' for name, table in self.tables.items())
        self.dimension_types = {
            name: str(connection.execute(f'SELECT {dim["column"]} FROM {source} LIMIT 0').description[0][1])
            for name, dim in self.dimensions.items()
        }
        return self

    def validate_filter_value(self, dimension, value):
        if value is None:
            return
        sql_type = self.dimension_types.get(dimension)
        if sql_type is None:
            raise ValueError(f"维度 {dimension} 缺少可靠列类型；请先绑定数据库类型，实际值 {value!r}")
        numeric = {"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
                   "UINTEGER", "UBIGINT", "UHUGEINT", "FLOAT", "DOUBLE", "REAL"}
        if sql_type in {"VARCHAR", "CHAR", "TEXT"}:
            expected, valid = "字符串 (str)", isinstance(value, str)
        elif sql_type in numeric or sql_type.startswith("DECIMAL("):
            expected = "数值 (int/float，排除 bool；有限值)"
            valid = (isinstance(value, (int, float)) and not isinstance(value, bool)
                     and (not isinstance(value, float) or math.isfinite(value)))
        elif sql_type == "BOOLEAN":
            expected, valid = "布尔值 (bool)", isinstance(value, bool)
        elif sql_type == "DATE":
            self.date_value(dimension, value)
            return
        else:
            expected, valid = f"{sql_type}（当前仅支持空值过滤）", False
        if not valid:
            raise ValueError(f"维度 {dimension} 期望类型 {expected}，实际值 {value!r} ({type(value).__name__})")

    @staticmethod
    def date_value(dimension, value):
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        if isinstance(value, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
            try:
                return date.fromisoformat(value)
            except ValueError:
                pass
        raise ValueError(f'维度 {dimension} 期望类型 date 或 ISO 日期字符串，实际值 {value!r} ({type(value).__name__})')

    def filter_literal(self, dimension, value):
        self.validate_filter_value(dimension, value)
        if value is not None and self.dimension_types.get(dimension) == 'DATE':
            return "DATE '" + self.date_value(dimension, value).isoformat() + "'"
        return self.literal(value)

    @staticmethod
    def literal(value):
        if value is None:
            return "NULL"
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        if isinstance(value, int):
            return str(value)
        if isinstance(value, float) and math.isfinite(value):
            return repr(value)
        if isinstance(value, str):
            return "'" + value.replace("'", "''") + "'"
        raise ValueError("过滤取值必须为字符串、有限数字、布尔值或空值")

    def compile_query(self, metric, dimension=None, time_range=None, start=None, end=None, filters=None):
        if metric not in self.metrics:
            raise ValueError(f"未知指标：{metric}")
        definition = self.metrics[metric]
        if dimension is not None and dimension not in self.dimensions:
            raise ValueError(f"未知维度：{dimension}")
        dim = self.dimensions.get(dimension)
        if filters is not None and not isinstance(filters, dict):
            raise ValueError("filters 必须为维度名到取值的映射")
        if (start is None) != (end is None):
            raise ValueError("start 与 end 必须同时提供")
        base = definition["base_table"]
        paths = [self.metric_edges(definition)]
        for name in [*([dimension] if dimension is not None else []), *(filters or {})]:
            if name not in self.dimensions:
                raise ValueError(f"未知过滤维度：{name}")
            edges = self.dimension_edges(base, self.dimensions[name])
            if edges is None:
                return {"sql": None, "explain": {"base_table": base, "joins": [], "filters": [],
                        "time_field": definition["time_field"]}, "unreachable": {
                        "dimension": name, "reason": f"基表 {base} 沿已声明正向关系无法到达维度 {name}"}}
            paths.append(edges)
        edges = self.merge_paths(base, paths)
        if start is None:
            start, end = self.bounds(time_range or definition["default_time_range"], self.meta, definition["time_field"])
        else:
            try:
                start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
            except (TypeError, ValueError) as exc:
                raise ValueError("时间边界必须为有效日期") from exc
            if pd.isna(start) or pd.isna(end) or start > end:
                raise ValueError("时间边界无效或开始日期晚于结束日期")
        col = self.times[definition["time_field"]]["column"]
        conditions = [*definition["filters"],
                      f"CAST({col} AS DATE) BETWEEN DATE '{start.date()}' AND DATE '{end.date()}'"]
        for name, value in (filters or {}).items():
            column = self.dimensions[name]["column"]
            if isinstance(value, list):
                if not value:
                    raise ValueError("IN 取值列表不能为空")
                for item in value:
                    self.validate_filter_value(name, item)
                nonnull = [self.filter_literal(name, item) for item in value if item is not None]
                parts = [f"{column} IN ({', '.join(nonnull)})"] if nonnull else []
                if None in value:
                    parts.append(f"{column} IS NULL")
                conditions.append(" OR ".join(parts))
            else:
                self.validate_filter_value(name, value)
                conditions.append(f"{column} IS NULL" if value is None else f"{column} = {self.filter_literal(name, value)}")
        selected = definition["sql"] + " AS value"
        group = ""
        if dim is not None:
            selected = dim["column"] + " AS label, " + selected + ", COUNT(*) AS group_rows"
            group = " GROUP BY " + dim["column"]
        sql = "SELECT " + selected + " FROM " + self.from_sql(base, edges) + " WHERE " + " AND ".join(
            f"({condition})" for condition in conditions) + group
        return {"sql": sql, "explain": {"base_table": base, "joins": edges, "filters": conditions,
                "time_field": definition["time_field"], "time_column": col}, "unreachable": None}

    def sql(self, metric, meta, dimension=None, time_range=None, *, count=False):
        base = metric["base_table"]
        paths = [self.metric_edges(metric)]
        if dimension is not None:
            dim_edges = self.dimension_edges(base, dimension)
            if not (dim_edges is not None):
                raise ValueError("不可达")
            paths.append(dim_edges)
        edges = self.merge_paths(base, paths)
        start, end = self.bounds(
            time_range or metric["default_time_range"], meta, metric["time_field"]
        )
        col = self.times[metric["time_field"]]["column"]
        filters = [
            *metric["filters"],
            f"CAST({col} AS DATE) BETWEEN DATE '{start.date()}' AND DATE '{end.date()}'",
        ]
        expression = "COUNT(*)" if count else metric["sql"]
        selected = expression + " AS value"
        group = ""
        if dimension is not None:
            selected = (
                dimension["column"]
                + " AS label, "
                + selected
                + ", COUNT(*) AS group_rows"
            )
            group = " GROUP BY " + dimension["column"]
        return (
            "SELECT "
            + selected
            + " FROM "
            + self.from_sql(base, edges)
            + " WHERE "
            + " AND ".join(f"({x})" for x in filters)
            + group
        )
