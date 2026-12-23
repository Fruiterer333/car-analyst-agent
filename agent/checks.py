"""确定性自校验：每个函数返回问题列表，不调用 LLM。"""
from datetime import date
import re


def issue(check, severity, message):
    return {'check': check, 'severity': severity, 'message': message}


def value_range(draft):
    bounds = {'USD': (100, 250000), 'ratio': (-1, 5), 'miles': (0, 500000),
              'score': (10, 50), 'years': (0, 40), 'count': (0, float('inf'))}
    return [issue('value_range', 'fail', f'{n.name}={n.value} {n.unit} 超出合理范围')
            for n in draft.key_numbers if n.unit in bounds and not bounds[n.unit][0] <= n.value <= bounds[n.unit][1]]


def sample_size(draft):
    return [issue('sample_size', 'warn', f'{n.name} 样本量 {n.sample_size} 小于 30')
            for n in draft.key_numbers if n.sample_size is not None and n.sample_size < 30]


def metric_consistency(draft, resolved_metrics):
    normalize = lambda sql: re.sub(r'\s+', '', sql).lower()
    definitions = {}
    for m in resolved_metrics:
        if m.get('kind', 'metric') == 'metric':
            # 草稿可能写指标 name（avg_deal_price）或中文 label（平均成交价），两种都要能对上。
            for key in (m['name'], m.get('label')):
                if key:
                    definitions[key] = m.get('definition', m)
    problems = []
    for name in draft.metrics_used:
        if name in definitions and 'sql' in definitions[name]:
            expression = normalize(definitions[name]['sql'])
            if not any(expression in normalize(sql) for sql in draft.sql_used):
                problems.append(issue('metric_consistency', 'fail', f'{name} 未使用语义层规定的 SQL 表达式'))
    return problems


def coverage(draft, sparse_periods):
    if draft.time_start is None or draft.time_end is None:
        return []
    return [issue('coverage', 'warn', f"数据覆盖风险：分析区间与稀疏区间 {p['start']} 至 {p['end']} 重叠")
            for p in sparse_periods if draft.time_start <= date.fromisoformat(p['end']) and draft.time_end >= date.fromisoformat(p['start'])]


def traceability(draft, steps):
    # 一次成功的取数都没有：结论没有任何数据支撑，判 fail 触发重试；有取数但个别数字追溯不到：warn。
    if not any(s.phase == 'execute' and s.ok for s in steps):
        return [issue('traceability', 'fail', '没有任何成功的取数步骤：请先调用 run_sql 等工具查询数据，再根据结果给出结论')]
    sources = {s.result_ref for s in steps if s.ok and s.result_ref}
    return [issue('traceability', 'warn', f'{n.name} 缺少可追溯的结果引用')
            for n in draft.key_numbers if not n.result_ref or n.result_ref not in sources]


def _total_amount_outputs(sql):
    """仅将投影中的求和表达式视为合计；分组列不属于金额输出。"""
    import json
    import duckdb

    with duckdb.connect(config={'threads': 1}) as connection:
        tree = json.loads(connection.execute('SELECT json_serialize_sql(?)', [sql]).fetchone()[0])
    if tree.get('error') or len(tree.get('statements', [])) != 1:
        return []
    node = tree['statements'][0]['node']
    if node.get('type') != 'SELECT_NODE':
        return []

    def origins(expression):
        # 沿值表达式传播来源，不能因为任意后代出现 SUM 就豁免单笔价格。
        kind = expression.get('class')
        if kind == 'CONSTANT':
            return set()
        if kind == 'FUNCTION' and expression.get('function_name', '').lower() == 'sum':
            return {'sum'}
        if kind == 'CAST':
            return origins(expression['child'])
        if kind == 'FUNCTION' and expression.get('function_name', '').lower() in ('+', '-', '*', '/', 'coalesce', 'round'):
            parts = [argument['expression'] for argument in expression.get('arguments', [])]
        elif kind == 'OPERATOR' and expression.get('type') == 'OPERATOR_COALESCE':
            parts = expression.get('children', [])
        else:
            return {'other'}
        return set().union(*(origins(part) for part in parts)) if parts else {'other'}

    def total(expression):
        return origins(expression) == {'sum'}

    return [total(expression) for expression in node.get('select_list', [])]


def value_range_v2(draft, steps=None, result_reader=None):
    import math
    from numbers import Number
    from tools.errors import ToolError

    sources = {step.result_ref: step.args.get('sql') for step in (steps or [])
               if step.ok and step.tool == 'run_sql' and step.result_ref}
    cache = {}
    checked = []
    for number in draft.key_numbers:
        sql = sources.get(number.result_ref)
        exempt = False
        if number.unit == 'USD' and sql and result_reader is not None:
            if number.result_ref not in cache:
                totals = _total_amount_outputs(sql)
                try:
                    frame = result_reader(number.result_ref) if any(totals) else None
                except (ToolError, OSError, ValueError):
                    frame = None
                cache[number.result_ref] = (totals, frame)
            totals, frame = cache[number.result_ref]
            if frame is not None and len(frame.columns) == len(totals):
                matches = set()
                for index, is_total in enumerate(totals):
                    for value in frame.iloc[:, index]:
                        if (isinstance(value, Number) and not isinstance(value, (bool, complex))
                                and math.isfinite(value)
                                and math.isclose(number.value, value, rel_tol=1e-6, abs_tol=0)):
                            matches.add(is_total)
                            break
                exempt = matches == {True}
        if not exempt:
            checked.append(number)
    problems = value_range(draft.model_copy(update={'key_numbers': checked}))
    return problems + [issue('value_range', 'fail', f'{n.name}={n.value} score_5 超出合理范围')
                       for n in draft.key_numbers if n.unit == 'score_5' and not 1 <= n.value <= 5]


def metric_consistency_v2(draft, resolved_metrics, layer):
    def normalize(sql, source=None, compact=True):
        sql = re.sub(r'/\*.*?\*/|--[^\n]*', '', sql, flags=re.S)
        for table in layer.metrics.tables:
            match = re.search(r'\b(?:FROM|JOIN)\s+' + re.escape(table.name) +
                              r'\s+(?:AS\s+)?([a-zA-Z_]\w*)', source or sql, flags=re.I)
            if match and match[1].lower() not in ('where', 'join', 'inner', 'left', 'right', 'group', 'order', 'on'):
                sql = re.sub(r'\b' + re.escape(match[1]) + r'\.', table.alias + '.', sql)
        return (re.sub(r'\s+', '', sql) if compact else sql).lower()

    def time_in_filter(sql, column):
        # 每层查询分别识别过滤条件；投影、注释和字符串不提供过滤证据。
        tokens = re.finditer(r"/\*.*?\*/|--[^\n]*|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[A-Za-z_]\w*|[^\s]", sql, re.S)
        clauses, parts = [''], []
        for token in tokens:
            text = token.group()
            if text.startswith(('/*', '--', "'")):
                continue
            word = text.upper()
            if word == '(':
                clauses.append(clauses[-1])
            elif word == ')':
                if len(clauses) == 1:
                    return False
                clauses.pop()
                parts.append(' ')
                continue
            elif word in ('SELECT', 'FROM', 'WHERE', 'ON', 'JOIN', 'GROUP', 'HAVING',
                          'ORDER', 'LIMIT', 'QUALIFY', 'UNION', 'EXCEPT', 'INTERSECT'):
                clauses[-1] = word
                parts.append(' ')
                continue
            if clauses[-1] in ('WHERE', 'ON'):
                parts.append(text.strip('"'))
        predicate = re.sub(r'\s*\.\s*', '.', ' '.join(parts))
        predicate = normalize(predicate, source=sql, compact=False)
        return re.search(r'(?<![\w.])' + re.escape(normalize(column)) + r'(?!\w)', predicate) is not None
    definitions = {}
    for metric in layer.metrics.metrics:
        for key in (metric.name, metric.label):
            definitions[key] = metric
    times = {entry.name: entry.column for entry in layer.metrics.time_fields}
    problems = []
    for name in draft.metrics_used:
        metric = definitions.get(name)
        if metric is None:
            problems.append(issue('metric_consistency', 'fail', f'{name} 不在指标清单中'))
            continue
        required = [metric.sql, *metric.filters]
        matching = [sql for sql in draft.sql_used
                    if re.search(r'\bFROM\s+' + re.escape(metric.base_table) + r'\b',
                                 re.sub(r'/\*.*?\*/|--[^\n]*', '', sql, flags=re.S), flags=re.I)
                    and all(normalize(part) in normalize(sql) for part in required)]
        if not matching:
            problems.append(issue('metric_consistency', 'fail',
                                  f'{name} 必须同时使用规定表达式、过滤条件、基表 {metric.base_table} 与时间字段 {metric.time_field}'))
        elif not any(time_in_filter(sql, times[metric.time_field]) for sql in matching):
            problems.append(issue('missing_time_filter', 'fail',
                                  f'{name} 缺少 WHERE 或 JOIN ON 条件中的时间过滤：{metric.time_field}'))
    return problems


def count_bound_v2(draft, meta, tables):
    counts = [int(meta[name + '_row_count']) for name in tables if name + '_row_count' in meta]
    if not counts:
        return [issue('count_bound', 'fail', '业务表行数元数据不可用')]
    limit = max(counts)
    return [issue('count_bound', 'fail', f'{n.name}={n.value} 超过最大业务表行数 {limit}')
            for n in draft.key_numbers if n.unit == 'count' and n.value > limit]
