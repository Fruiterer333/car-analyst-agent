"""车辆拍卖领域 SQL 关联与聚合守卫。"""

import json
import threading

import duckdb

from dataset.v2_layer import load_layer
from tools.impl import CONNECTION_SETTINGS
from tools.errors import ToolError

AGGREGATES = {'count', 'count_star', 'sum', 'avg', 'min', 'max', 'median', 'stddev', 'stddev_samp', 'variance'}


class ColumnSources(dict):
    """输出列来源及其保留的重复行风险。"""

    def __init__(self, *args, copied=()):
        super().__init__(*args)
        self.copied = set(copied)


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


class SQLGuard:
    def __init__(self):
        layer = load_layer()
        self.tables = {table.name: table for table in layer.metrics.tables}
        self.columns = {table.name: {column.name for column in table.columns} for table in layer.columns.tables}
        self.relationships = layer.metrics.relationships
        self.parser = duckdb.connect(config=CONNECTION_SETTINGS)
        self.lock = threading.Lock()

    def parse(self, sql):
        with self.lock:
            return json.loads(self.parser.execute('SELECT json_serialize_sql(?)', [sql]).fetchone()[0])

    def close(self):
        self.parser.close()

    def check(self, sql):
        tree = self.parse(sql)
        if tree.get('error'):
            raise ToolError('syntax_error', tree.get('error_message', 'SQL 解析失败'))
        issues = []
        def add(rule, message):
            issue = dict(rule=rule, severity='warn' if rule in ('R4', 'R5') else 'error', message=f'{rule}：{message}')
            if issue not in issues:
                issues.append(issue)
        if len(tree.get('statements', [])) != 1:
            add('R1', '只允许一条 SELECT；请拆分查询')
        raw_tables = [item['table_name'].lower() for item in walk(tree) if item.get('type') == 'BASE_TABLE']
        if 'meta' in raw_tables and (raw_tables != ['meta'] or any(item.get('cte_map', {}).get('map') for item in walk(tree))):
            add('R1', 'meta 仅允许单表 SELECT；请单独查询元数据')

        def resolve(expression, aliases):
            if not isinstance(expression, dict):
                return None
            if expression.get('class') == 'COLUMN_REF':
                names = [name.lower() for name in expression['column_names']]
                if len(names) >= 2:
                    return aliases.get(names[-2], {}).get(names[-1])
                matches = {mapping[names[0]] for mapping in aliases.values() if names[0] in mapping}
                return next(iter(matches)) if len(matches) == 1 else None
            if expression.get('function_name', '').lower() == 'lower':
                arguments = expression.get('arguments', [])
                if len(arguments) == 1:
                    ref = resolve(arguments[0]['expression'], aliases)
                    if ref:
                        return (*ref[:2], 'lower')
            return None

        def conjunctions(condition):
            if not condition:
                return []
            if condition.get('type') == 'CONJUNCTION_AND':
                return [part for child in condition.get('children', []) for part in conjunctions(child)]
            return [condition]

        def pairs(condition, aliases):
            result = []
            for part in conjunctions(condition):
                if part.get('type') == 'COMPARE_EQUAL':
                    a, b = resolve(part.get('left'), aliases), resolve(part.get('right'), aliases)
                    if a and b:
                        result.append((a, b))
            return result

        def forbidden_vin(condition, aliases):
            for node in walk(condition):
                if node.get('type') == 'COMPARE_EQUAL':
                    a, b = resolve(node.get('left'), aliases), resolve(node.get('right'), aliases)
                    if a and b and a[1] == b[1] == 'vin' and {a[0], b[0]} in (
                        {'inspections', 'auction_lots'}, {'inspections', 'deals'}):
                        add('R3', '检测与上拍或成交不能按 vin 直连；请经 auction_lots.inspection_id 关联 inspections.inspection_id')

        def query(node, inherited):
            ctes = dict(inherited)
            for entry in node.get('cte_map', {}).get('map', []):
                ctes[entry['key'].lower()] = query(entry['value']['query_node'], ctes)
            if node.get('type') == 'SET_OPERATION_NODE':
                outputs = [query(child, ctes) for child in node.get('children', [])]
                if not outputs:
                    return ColumnSources()
                output = ColumnSources(outputs[0])
                for branch in outputs:
                    for name, ref in zip(output, branch.values()):
                        if ref in getattr(branch, 'copied', set()):
                            output.copied.add(output[name])
                return output
            if node.get('type') != 'SELECT_NODE':
                add('R1', '仅允许 SELECT；请移除写操作')
                return {}
            aliases, joins, physical = {}, [], []
            inherited_copied = set()
            def source(table):
                if not table:
                    return set()
                kind = table.get('type')
                alias = table.get('alias', '').lower()
                if kind == 'BASE_TABLE':
                    name = table['table_name'].lower()
                    if name in ctes:
                        mapping = ctes[name]
                    else:
                        physical.append(name)
                        if name not in self.tables and name != 'meta' or table.get('catalog_name') or table.get('schema_name') not in ('', 'main'):
                            add('R1', f'表 {name} 不在业务白名单；请改用八张业务表或单表 meta')
                        mapping = {column: (name, column, '') for column in self.columns.get(name, [])}
                    aliases[alias or name] = mapping
                    inherited_copied.update(getattr(mapping, 'copied', set()))
                    return {ref[0] for ref in mapping.values()}
                if kind == 'SUBQUERY':
                    mapping = query(table['subquery']['node'], ctes)
                    aliases[alias] = mapping
                    inherited_copied.update(getattr(mapping, 'copied', set()))
                    return {ref[0] for ref in mapping.values()}
                if kind == 'JOIN':
                    left, right = source(table['left']), source(table['right'])
                    joins.append((table, left, right))
                    return left | right
                if kind == 'EMPTY':
                    return set()
                add('R1', '表函数不在业务白名单；请使用业务表')
                return set()
            present = source(node.get('from_table'))
            if 'meta' in physical and (physical != ['meta'] or joins or ctes):
                add('R1', 'meta 仅允许单表 SELECT；请单独查询元数据')
            fanned = set()
            count_fanned = set()
            connections = {name: set() for name in present}
            for join, left, right in joins:
                condition = join.get('condition')
                forbidden_vin(condition, aliases)
                available_pairs = pairs(condition, aliases)
                using = join.get('using_columns', [])
                if using:
                    for column in using:
                        for a in left:
                            for b in right:
                                available_pairs.append(((a, column.lower(), ''), (b, column.lower(), '')))
                valid = False
                declared_using = set()
                for rel in self.relationships:
                    a_table, a_column = rel.left.split('.')
                    b_table, b_column = rel.right.split('.')
                    expected = ((a_table, a_column, 'lower' if rel.name == 'inspection_vehicle' else ''),
                                (b_table, b_column, ''))
                    if any((a, b) == expected or (b, a) == expected for a, b in available_pairs):
                        if (a_table in left and b_table in right) or (a_table in right and b_table in left):
                            valid = True
                            if a_column == b_column and rel.name != 'inspection_vehicle':
                                declared_using.add(a_column)
                            if rel.cardinality == 'many_to_one' and b_table in left and a_table in right:
                                count_fanned.update(left)
                            connections.setdefault(a_table, set()).add(b_table)
                            if rel.cardinality == 'one_to_one':
                                connections.setdefault(b_table, set()).add(a_table)
                if (join.get('join_type') == 'CROSS' or join.get('is_implicit') or not valid
                        or using and not set(using) <= declared_using):
                    add('R2', 'JOIN 缺少声明的等值 ON 关联；禁止逗号或 CROSS JOIN，请按语义层端点连接')
            for table in present:
                reached, pending = set(), [table]
                while pending:
                    current = pending.pop()
                    if current not in reached:
                        reached.add(current)
                        pending.extend(connections.get(current, set()) - reached)
                if present - reached:
                    fanned.add(table)
            forbidden_vin(node.get('where_clause'), aliases)
            expressions = [*node.get('select_list', []), node.get('having')]
            aggregates = [item for item in walk(expressions) if item.get('function_name', '').lower() in AGGREGATES]
            for aggregate in aggregates:
                arguments = aggregate.get('arguments', [])
                refs = [resolve(item, aliases) for item in walk(arguments) if item.get('class') == 'COLUMN_REF']
                refs = [ref for ref in refs if ref]
                distinct_key = (aggregate.get('function_name', '').lower() == 'count' and aggregate.get('distinct')
                                and len(refs) == 1 and refs[0][0] in self.tables
                                and refs[0][1] in self.tables[refs[0][0]].primary_key)
                if not distinct_key and (any(ref[0] in fanned or ref in inherited_copied for ref in refs) or not refs and count_fanned and aggregate.get('function_name') in ('count_star', 'count')):
                    add('R4', '一端连接多端后聚合一端字段可能重复计数；请先聚合多端或 COUNT(DISTINCT 主键)')
            predicates = [node.get('where_clause'), *[join.get('condition') for join, _, _ in joins], expressions]
            status = False
            for predicate in walk(predicates):
                if predicate.get('class') in ('COMPARISON', 'OPERATOR'):
                    if any((ref := resolve(item, aliases)) and ref[:2] == ('deals', 'status')
                           for item in walk(predicate) if item.get('class') == 'COLUMN_REF'):
                        status = True
            deal_aggregate = any(any((ref := resolve(item, aliases)) and ref[0] == 'deals'
                                     for item in walk(aggregate) if item.get('class') == 'COLUMN_REF')
                                 or not aggregate.get('arguments') and 'deals' in present for aggregate in aggregates)
            if deal_aggregate and not status:
                add('R5', '成交聚合未出现 status 谓词；请确认是否需要 completed 过滤')
            output = ColumnSources()
            for expression in node.get('select_list', []):
                if expression.get('class') == 'STAR':
                    relation = expression.get('relation_name', '').lower()
                    for mapping in ([aliases.get(relation, {})] if relation else aliases.values()):
                        output.update(mapping)
                elif (ref := resolve(expression, aliases)):
                    output[expression.get('alias') or ref[1]] = ref
            output.copied = {ref for ref in output.values() if ref[0] in fanned or ref in inherited_copied}
            groups = [resolve(expression, aliases) for expression in node.get('group_expressions', [])]
            distinct = any(item.get('type') == 'DISTINCT_MODIFIER' and not item.get('distinct_on_targets')
                           for item in node.get('modifiers', []))
            for table in self.tables.values():
                keys = {(table.name, key, '') for key in table.primary_key}
                same_table_output = all(ref[0] == table.name for ref in output.values())
                grouped = (keys <= set(ref for ref in groups if ref)
                           and all(ref and ref[0] == table.name for ref in groups)
                           and len(node.get('group_sets', [])) == 1)
                deduplicated = distinct and keys <= set(output.values()) and same_table_output
                if grouped or deduplicated:
                    output.copied = {ref for ref in output.copied if ref[0] != table.name}
            for item in walk(node):
                if item.get('class') == 'SUBQUERY':
                    query(item['subquery']['node'], ctes)
            return output
        for statement in tree.get('statements', []):
            query(statement['node'], {})
        return issues
