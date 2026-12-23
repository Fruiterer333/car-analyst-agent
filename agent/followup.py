"""显式追问的保守证据抽取与沿用审计；不读取旧结论作为证据。"""
from copy import deepcopy
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
import re

import yaml
from dataset import resolve_agent_profile
from semantic.time_ranges import resolve_time_range

MAX_CONTEXT_CHARS = 1000
COLUMN = r'(?<![\w])(?:[A-Za-z_]\w*\s*\.\s*)?"?sale_date"?(?![\w])'
ISO = r"'\d{4}-\d{2}-\d{2}'"
BASE = rf'(?:DATE\s+{ISO}|{ISO})'
LITERAL = rf'(?:{BASE}\s*[+-]\s*INTERVAL\s+\x27\d+ days\x27|CAST\s*\(\s*{ISO}\s+AS\s+DATE\s*\)|{ISO}\s*::\s*DATE\b|{BASE})'
PREDICATE = re.compile(COLUMN + r'\s*(BETWEEN\b|>=|<=|<>|!=|=|>|<|IN\b|IS\b)', re.I)
COMPARISON = re.compile(rf'{COLUMN}\s*(BETWEEN\s+({LITERAL})\s+AND\s+({LITERAL})|(?:>=|<=|=|>|<)\s*({LITERAL}))', re.I)
TOKENS = re.compile(r"'(?:''|[^'])*'|\"[^\"]*\"|[A-Za-z_]\w*|\(|\)|[^\s]", re.S)
AMBIGUOUS_TIME = re.compile(r'去年同期|同期|去年|前年|往年|更早|之前|以前|之后|那段时间|上一阶段')
EXPLICIT_TIME = re.compile(r'最近\s*\d+\s*(?:天|日|周|个?月)|\d{4}\s*年|\d{4}-\d{2}-\d{2}|\d{1,2}\s*月|[一二三四1-4]\s*季度|Q[1-4]|上个季度|本季度|今年|全部数据|所有时间|全部时间|整体', re.I)


@lru_cache(maxsize=4)
def definitions(profile=None):
    if profile is not None and resolve_agent_profile(profile).name == 'v2':
        selected = resolve_agent_profile(profile)
        return yaml.safe_load(selected.semantic_path.read_text(encoding='utf-8'))
    return yaml.safe_load((Path(__file__).resolve().parents[1] / 'semantic/metrics.yaml').read_text())


def plain(value):
    return value.model_dump(mode='json') if hasattr(value, 'model_dump') else value


def sql_steps(state):
    return [s for item in state.get('steps', []) if (s := plain(item)).get('phase') == 'execute'
            and s.get('ok') is True and s.get('tool') == 'run_sql']


def unsafe_date_scope(sql):
    """按机械作用域拒绝否定、聚合过滤及连接条件中的日期。"""
    tokens = list(TOKENS.finditer(sql))
    words = [t.group().upper() for t in tokens]
    boundaries = {'AND', 'OR', 'SELECT', 'FROM', 'WHERE', 'HAVING', 'GROUP', 'ORDER',
                  'LIMIT', 'QUALIFY', 'JOIN', 'LEFT', 'RIGHT', 'INNER', 'OUTER',
                  'FULL', 'CROSS', 'UNION', 'EXCEPT', 'INTERSECT'}

    def contains_date(start, end):
        return any(word.strip('"') == 'SALE_DATE' for word in words[start:end])

    def scope_end(start, stops, whole_condition=False):
        depth = 0
        parenthesized = not whole_condition and start < len(words) and words[start] == '('
        for index in range(start, len(words)):
            word = words[index]
            if word == '(':
                depth += 1
            elif word == ')':
                depth -= 1
                if depth < 0 or (parenthesized and depth == 0):
                    return index + (1 if parenthesized else 0)
            elif not parenthesized and depth == 0 and word in stops:
                return index
        return len(words)

    for index, word in enumerate(words):
        if word == 'NOT':
            if index and words[index - 1].strip('"') == 'SALE_DATE':
                return True
            if contains_date(index + 1, scope_end(index + 1, boundaries)):
                return True
        elif word == 'FILTER' and index + 1 < len(words) and words[index + 1] == '(':
            if contains_date(index + 1, scope_end(index + 1, set())):
                return True
        elif word == 'ON':
            # AND/OR 属于连接条件本身，不能提前结束 ON 的作用域。
            if contains_date(index + 1, scope_end(index + 1, boundaries - {'AND', 'OR'}, whole_condition=True)):
                return True
    return False


def predicates(sql):
    """保留 WHERE/HAVING，识别 SELECT 列表；不尝试推导子查询等价性。"""
    if not isinstance(sql, str) or len(sql) > 100000 or re.search(r'--|/\*', sql):
        return None
    if unsafe_date_scope(sql):
        return None
    regions, starts, clauses = [], [], ['']
    for token in TOKENS.finditer(sql):
        word = token.group().upper()
        if word in ('OR', 'CURRENT_DATE', 'NOW'):
            return None
        if word == '(':
            clauses.append(clauses[-1])
        elif word == ')':
            if len(clauses) == 1:
                return None
            if starts and starts[-1][1] == len(clauses):
                regions.append(sql[starts.pop()[0]:token.start()])
            clauses.pop()
        elif word in ('SELECT', 'FROM', 'WHERE', 'HAVING', 'GROUP', 'ORDER', 'LIMIT', 'UNION', 'EXCEPT', 'INTERSECT', 'QUALIFY'):
            if word in ('UNION', 'EXCEPT', 'INTERSECT', 'QUALIFY'):
                return None
            if word == 'SELECT' and any(c in ('WHERE', 'HAVING') for c in clauses):
                return None
            if starts and starts[-1][1] == len(clauses):
                regions.append(sql[starts.pop()[0]:token.start()])
            clauses[-1] = word
            if word in ('WHERE', 'HAVING'):
                starts.append((token.end(), len(clauses)))
        elif word in ('MIN', 'MAX', 'AVG', 'SUM', 'COUNT') and re.match(r'\s*\(\s*'+COLUMN+r'\s*\)', sql[token.end():], re.I):
            if clauses[-1] != 'SELECT':
                return None
    if len(clauses) != 1:
        return None
    regions.extend(sql[start:] for start, _ in starts)
    return regions


def literal_date(text):
    value = date.fromisoformat(re.search(ISO, text).group()[1:-1])
    offset = re.search(r"([+-])\s*INTERVAL\s+'(\d+) days'", text, re.I)
    if offset:
        value += timedelta(days=int(offset[2]) * (1 if offset[1] == '+' else -1))
    return value


def parse_time(sql, bounds, *, profile=None):
    if profile is not None and resolve_agent_profile(profile).name == 'v2':
        return parse_time_multitable(sql, bounds)
    """返回包含两端的区间、原因、是否有日期过滤。"""
    regions = predicates(sql)
    if regions is None:
        return None, 'unparsable_sql', True
    text = ' AND '.join(regions)
    if re.search(r'\bsale_(?:month|quarter)\b', text, re.I):
        return None, 'unparsable_sql', True
    if not PREDICATE.search(text) and PREDICATE.search(sql):
        return None, 'unparsable_sql', True
    matches = list(COMPARISON.finditer(text))
    has_date = bool(re.search(COLUMN, text, re.I))
    if len(matches) != len(list(PREDICATE.finditer(text))):
        return None, 'unparsable_sql', has_date
    remaining = COMPARISON.sub('', text)
    if re.search(COLUMN + r'|\bINTERVAL\b', remaining, re.I):
        return None, 'unparsable_sql', has_date
    lower, upper = [], []
    try:
        for match in matches:
            tail = text[match.end():].lstrip()
            if tail and not re.match(r'^(?:\)|;|AND\b)', tail, re.I):
                return None, 'unparsable_sql', True
            op = PREDICATE.match(match.group())[1].upper()
            if op == 'BETWEEN':
                lower.append(literal_date(match[2])); upper.append(literal_date(match[3]))
            else:
                value = literal_date(match[4])
                if op in ('>=', '>', '='):
                    lower.append(value + timedelta(days=op == '>'))
                if op in ('<=', '<', '='):
                    upper.append(value - timedelta(days=op == '<'))
        if len(lower) > 1 or len(upper) > 1:
            return None, 'multiple_ranges', True
        start = lower[0] if lower else date.fromisoformat(str(bounds['data_min_date']))
        end = upper[0] if upper else date.fromisoformat(str(bounds['data_max_date']))
        if start > end:
            return None, 'unparsable_sql', has_date
    except (ValueError, KeyError, TypeError, OverflowError):
        return None, 'unparsable_sql', has_date
    return dict(start=start.isoformat(), end=end.isoformat()), None, has_date


def _dimension_probe(sql, profile):
    import json
    import duckdb
    from dataset.v2_guard import walk

    catalog = definitions(profile)
    normalized = normalize(sql)
    if any(metric_matches(metric, normalized, profile) for metric in catalog['metrics']):
        return False
    with duckdb.connect(config={'threads': 1}) as connection:
        tree = json.loads(connection.execute('SELECT json_serialize_sql(?)', [sql]).fetchone()[0])
    if len(tree.get('statements', [])) != 1:
        return False
    node = tree['statements'][0]['node']
    if node['type'] != 'SELECT_NODE' or node['from_table']['type'] != 'BASE_TABLE' or node['cte_map']['map']:
        return False
    if any(item.get('class') in ('SUBQUERY', 'WINDOW') or
           ('function_name' in item and item['function_name'] not in ('lower', 'upper', 'trim', '~~', '~~*'))
           for item in walk(node)):
        return False
    table = node['from_table']['table_name'].lower()
    code_table = table in ('makes', 'sellers', 'regions', 'body_types')
    dimensions = {dim['column'].split('.')[-1].lower() for dim in catalog['dimensions'] if dim['table'] == table}
    if not code_table and any(part['column_names'][-1].lower() not in dimensions for part in walk(node)
                              if part.get('class') == 'COLUMN_REF'):
        return False
    return all(part['class'] == 'COLUMN_REF' or (part['class'] == 'STAR' and code_table and not part.get('replace_list'))
               for part in node['select_list'])


def _time_evidence(state, bounds, *, source, profile):
    parsed = [(step, *parse_time(step.get('args', {}).get('sql', ''), bounds, profile=profile)) for step in sql_steps(state)]
    if not parsed:
        return None, 'no_sql_evidence', []
    v2_source = source and resolve_agent_profile(profile).name == 'v2'
    has_time_filter = any(filtered and not reason for _, _, reason, filtered in parsed)
    if v2_source and has_time_filter:
        parsed = [(step, interval, reason, filtered) for step, interval, reason, filtered in parsed
                  if filtered or reason not in (None, 'no_time_evidence') or not _dimension_probe(step['args']['sql'], profile)]
    draft = plain(state.get('draft')) or {}
    for _, interval, reason, filtered in parsed:
        if reason:
            return None, reason, []
        if source and not filtered:
            if not draft.get('time_start') or not draft.get('time_end'):
                return None, 'no_time_evidence', []
            if (str(draft['time_start']), str(draft['time_end'])) != (interval['start'], interval['end']):
                return None, 'mismatch_with_draft', []
    interval = parsed[0][1]
    if any(other != interval for _, other, _, _ in parsed):
        return None, 'multiple_ranges', []
    if source:
        if v2_source and not has_time_filter:
            return None, 'no_time_evidence', []
        if v2_source and (str(draft.get('time_start')), str(draft.get('time_end'))) != (interval['start'], interval['end']):
            return None, 'mismatch_with_draft', []
        expected = f"{interval['start']} 至 {interval['end']}（含两端）"
        if (plain(state.get('answer')) or {}).get('time_range_used') != expected:
            return None, 'mismatch_with_draft', []
    return interval, None, [step for step, _, _, _ in parsed]


def time_evidence(state, bounds, *, source=False, profile=None):
    interval, reason, _ = _time_evidence(state, bounds, source=source, profile=profile)
    return interval, reason


def normalize(text):
    return re.sub(r'\s+', '', text).lower()


def matched_metrics(state, *, profile=None):
    sql = [normalize(s.get('args', {}).get('sql', '')) for s in sql_steps(state)]
    found = [m for m in definitions(profile)['metrics'] if any(metric_matches(m, s, profile) for s in sql)]
    return [m for m in found if not any(m != other and normalize(m['sql']) in normalize(other['sql']) for other in found)]


def _names_metric(text, metric):
    return any(term.lower() in text.lower() for term in [metric['name'], metric['label'], *metric.get('synonyms', [])])


def snapshot(source_run_id, question, state, bounds=None, *, profile=None):
    bounds = deepcopy(bounds or state.get('data_context') or {})
    selected = resolve_agent_profile(profile)
    keys = ('data_min_date', 'data_max_date', 'time_fields') if selected.name == 'v2' else ('data_min_date', 'data_max_date')
    bounds = {k: bounds.get(k) for k in keys if k in bounds or k != 'time_fields'}
    time, reason, time_steps = _time_evidence(state, bounds, source=True, profile=profile)
    unverified = []
    steps = sql_steps(state)
    if time:
        label = None
        for item in definitions(profile)['time_ranges']:
            try:
                if selected.name == 'v2':
                    from dataset.v2_time import bounds as metric_bounds
                    start, end = metric_bounds(item['name'], time_bounds(bounds, time.get('field')), time.get('field'))
                    start, end = start.date(), end.date()
                else:
                    start, end = resolve_time_range(item['name'], bounds)
                if (start.isoformat(), end.isoformat()) == (time['start'], time['end']):
                    label = item['label']
            except (ValueError, TypeError, KeyError):
                pass
        time = dict(**time, label=label, steps=[s['index'] for s in time_steps])
    else:
        unverified.append(dict(item='time', reason=reason))
    used = (plain(state.get('answer')) or {}).get('metrics_used', [])
    metrics = [m for m in matched_metrics(state, profile=profile) if m['name'] in used or m['label'] in used]
    if selected.name == 'v2' and len(metrics) > 1:
        metrics = [metric for metric in metrics if _names_metric(question, metric)]
    metric = None
    if len(metrics) == 1:
        m = metrics[0]
        metric = dict(id=m['name'], label=m['label'], steps=[s['index'] for s in steps
                      if metric_matches(m, normalize(s.get('args', {}).get('sql', '')), profile)])
    else:
        unverified.append(dict(item='metric', reason='ambiguous_metric' if steps else 'no_sql_evidence'))
    result = dict(version=1, source_run_id=source_run_id, source_question=question[:160],
                  bounds=bounds, time=time, metric=metric, unverified=unverified)
    if selected.name == 'v2':
        result['dataset'] = selected.name
    return result


def explicit_time(text, *, profile=None):
    return bool(EXPLICIT_TIME.search(text) or any(t['label'] in text for t in definitions(profile)['time_ranges']))


def unsafe_time(state, *, profile=None):
    validate_source_dataset(state, profile)
    text = state['question'] + ' ' + (state.get('clarification_answer') or '')
    return not state['followup_context'].get('time') or (bool(AMBIGUOUS_TIME.search(text)) and not explicit_time(text, profile=profile))


def context_block(state):
    snap = state.get('followup_context')
    if not snap:
        return ''
    profile = snap.get('dataset')
    lines = ['[追问上下文｜来自用户选定的上一条已完成分析，条件已由系统核验]']
    time = snap.get('time')
    if time and not state.get('followup_time_disabled'):
        text = state.get('question', '') + ' ' + (state.get('clarification_answer') or '')
        prefix = '上一轮时间范围（仅供参考，本次问题已另给时间）' if explicit_time(text, profile=profile) else '沿用时间范围'
        lines.append(f"{prefix}：{time['start']} 至 {time['end']}（含两端）")
    else:
        lines.append('时间范围：未核实或存在冲突，未沿用；本次问题需要时间范围而未说明时请先澄清。')
    metric = snap.get('metric')
    known = next((m for m in definitions(profile)['metrics'] if metric and m['name'] == metric.get('id')), None)
    lines.append(f"沿用指标：{known['label']}（{known['name']}）" if known else '指标：上一条分析中无法核实，未沿用；需要指标而未说明时请先澄清。')
    projection = ('只查询本次所求指标本身，优先使用 compile_metric_sql 生成单指标主查询，不要额外附加未要求的样本量/计数/最值列，'
                  '用户未要求按时间趋势分组时不要额外按日 GROUP BY。' if profile == 'v2' else '需要样本量时在同一条 SQL 里一并取出。')
    lines.append('规则：本次问题明确给出新的时间或指标时，只按本次条件作答。不要另查旧区间、其他对象或整体作对比，除非用户明确要求对比；'
                 + projection + '本次时间表述含糊或存在冲突时先澄清；车型、地区等筛选条件不继承。旧结论、数字与 SQL 不能作为本次证据；本次所需数字仅在本次条件下取得，不必复查旧区间。')
    return '\n'.join(lines)[:MAX_CONTEXT_CHARS]


def resolve(state, *, profile=None):
    validate_source_dataset(state, profile)
    snap = state['followup_context']
    text = state['question'] + ' ' + (state.get('clarification_answer') or '')
    interval, _ = time_evidence(state, snap['bounds'], profile=profile)
    steps = sql_steps(state)
    metrics = matched_metrics(state, profile=profile)
    metric_used = metrics[0]['name'] if len(metrics) == 1 else None
    named_metrics = {m['name'] for m in definitions(profile)['metrics'] if _names_metric(text, m)}
    named_executed = {m['name'] for m in definitions(profile)['metrics'] if m['name'] in named_metrics
                      and any(metric_matches(m, normalize(s.get('args', {}).get('sql', '')), profile) for s in steps)}
    explicit_metric = bool(named_metrics)
    output = dict(source_run_id=snap['source_run_id'])
    for item, used, explicit in [('time', interval, explicit_time(text, profile=profile)), ('metric', metric_used, explicit_metric)]:
        original = snap.get(item)
        status = 'unknown'
        if original is None:
            status = 'absent'
        elif state.get('status') == 'clarification_needed' and not steps:
            status = 'pending'
        elif item == 'time' and state.get('followup_time_disabled'):
            status = 'unknown'
        elif item == 'time' and interval:
            status = 'inherited' if all(interval[k] == original[k] for k in ('start', 'end')) else 'overridden' if explicit else 'not_used'
        elif item == 'metric' and steps:
            definition = next((m for m in definitions(profile)['metrics'] if m['name'] == original['id']), None)
            inherited = definition and any(metric_matches(definition, normalize(s.get('args', {}).get('sql', '')), profile) for s in steps)
            if named_executed and original['id'] not in named_metrics:
                status = 'overridden'
                used = next(iter(named_executed)) if len(named_executed) == 1 else None
            else:
                status = 'inherited' if inherited else 'overridden' if named_executed else 'not_used'
                if status == 'overridden':
                    used = next(iter(named_executed)) if len(named_executed) == 1 else None
        output[item] = dict(status=status, used=used, explicit=explicit)
        if item == 'time':
            output[item]['silent_expansion'] = bool(status == 'not_used' and interval and original
                and interval['start'] <= original['start'] and interval['end'] >= original['end']
                and (interval['start'], interval['end']) != (original['start'], original['end']))
    return output


def validate_source_dataset(state, profile=None):
    source = (state.get('followup_context') or {}).get('dataset', 'v1')
    current = resolve_agent_profile(profile).name
    if source != current:
        raise ValueError(f'追问来源数据集 {source} 与当前数据集 {current} 不一致，不能沿用')


def metric_matches(metric, normalized_sql, profile=None):
    required = [metric['sql']]
    if profile is not None and resolve_agent_profile(profile).name == 'v2':
        required += metric.get('filters', [])
    return all(normalize(part) in normalized_sql for part in required)


def time_bounds(bounds, field):
    import json
    result = dict(bounds)
    fields = result.get('time_fields')
    fields = json.loads(fields) if isinstance(fields, str) else fields
    if fields and field in fields:
        result['data_min_date'] = fields[field]['min']
        result['time_fields'] = json.dumps(fields)
    elif field:
        result['time_fields'] = json.dumps({field: {'min': bounds.get('data_min_date')}})
    return result


def parse_time_multitable(sql, bounds):
    from dataset.v2 import FOLLOWUP_TIME_FIELDS
    if not isinstance(sql, str):
        return None, 'unparsable_sql', True
    names = '|'.join(re.escape(name) for name in FOLLOWUP_TIME_FIELDS)
    column = r'(?<![\w])(?:(?:"[^"]+"|[A-Za-z_]\w*)\s*\.\s*)?"?(' + names + r')"?(?![\w])'
    field_matches = list(re.finditer(column, sql, flags=re.I))
    fields = {match[1].lower() for match in field_matches}
    if len(fields) > 1:
        return None, 'multiple_ranges', True
    field = next(iter(fields), None)
    translated = re.sub(r'CAST\s*\(\s*' + column + r'\s+AS\s+DATE\s*\)',
                        'sale_date', sql, flags=re.I)
    translated = re.sub(column, 'sale_date', translated, flags=re.I)
    interval, reason, filtered = parse_time(translated, time_bounds(bounds, field))
    if interval is None and reason == 'unparsable_sql':
        # 仅替换顶层 WHERE 之外的逻辑词；字符串和 WHERE 内嵌套条件保持原样。
        tokens = list(TOKENS.finditer(translated))
        depth, clause, replacements = 0, '', []
        for token in tokens:
            word = token.group().upper()
            if word == '(':
                depth += 1
            elif word == ')':
                depth -= 1
            elif depth == 0 and word in ('SELECT', 'FROM', 'WHERE', 'GROUP', 'ORDER', 'HAVING',
                                         'LIMIT', 'QUALIFY', 'UNION', 'EXCEPT', 'INTERSECT'):
                clause = word
            elif depth == 0 and word == 'OR' and clause in ('SELECT', 'GROUP', 'ORDER'):
                replacements.append((token.start(), token.end()))
        for start, end in reversed(replacements):
            translated = translated[:start] + 'AND' + translated[end:]
        if replacements:
            interval, reason, filtered = parse_time(translated, time_bounds(bounds, field))
    if interval is not None:
        if field is None:
            return None, 'no_time_evidence', False
        interval['field'] = field
    return interval, reason, filtered
