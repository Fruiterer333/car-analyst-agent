"""独立离线判定：不导入产品抽取器，不调用模型，不修改运行或黄金文件。"""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import re


def executed(row):
    state=(row.get('result') or {}).get('state',{})
    return [s['args'].get('sql','') for s in state.get('steps',[]) if s.get('phase')=='execute'
            and s.get('tool')=='run_sql' and s.get('ok') is True]


def excluded_date_scope(sql):
    """独立扫描否定、FILTER 与 ON 的边界，不推断逻辑等价式。"""
    tokens = re.findall(r"'(?:''|[^'])*'|\"[^\"]*\"|[A-Za-z_]\w*|[^\s]", sql)
    upper = [t.upper() for t in tokens]
    stops = {'AND', 'OR', 'SELECT', 'FROM', 'WHERE', 'HAVING', 'GROUP', 'ORDER', 'LIMIT',
             'QUALIFY', 'JOIN', 'LEFT', 'RIGHT', 'INNER', 'OUTER', 'FULL', 'CROSS', 'UNION', 'EXCEPT', 'INTERSECT'}
    for index, token in enumerate(upper):
        if token not in ('NOT', 'FILTER', 'ON'):
            continue
        if token == 'NOT' and index and upper[index - 1].strip('"') == 'SALE_DATE':
            return True
        start = index + 1
        if token == 'FILTER' and (start == len(upper) or upper[start] != '('):
            continue
        enclosed = token != 'ON' and start < len(upper) and upper[start] == '('
        depth = 0
        scoped = []
        for word in upper[start:]:
            if word == '(':
                depth += 1
            elif word == ')':
                depth -= 1
                if depth < 0 or (enclosed and depth == 0):
                    break
            elif not enclosed and depth == 0 and word in (stops - {'AND', 'OR'} if token == 'ON' else stops):
                break
            scoped.append(word)
        if any(word.strip('"') == 'SALE_DATE' for word in scoped):
            return True
    return False


def interval(sql,bounds):
    """独立识别字面量边界；不确定的结构一律不判正确。"""
    if excluded_date_scope(sql): return None
    if re.search(r'\b(?:OR|CURRENT_DATE|NOW|UNION|HAVING|QUALIFY)\b|--|/\*',sql,re.I): return None
    predicate = r'(?:\b\w+\.)?\bsale_date\b\s*(?:BETWEEN\b|>=|<=|<>|!=|=|>|<|IN\b|IS\b)'
    wheres=list(re.finditer(r'\bWHERE\b',sql,re.I))
    if len(wheres)>1: return None
    if not wheres:
        return None if re.search(predicate, sql, re.I) else [bounds['data_min_date'],bounds['data_max_date']]
    clause=re.split(r'\b(?:GROUP\s+BY|ORDER\s+BY|LIMIT)\b',sql[wheres[0].end():],flags=re.I)[0]
    if not re.search(predicate, clause, re.I) and re.search(predicate, sql, re.I): return None
    if re.search(r'\bSELECT\b|\bsale_(?:month|quarter)\b',clause,re.I): return None
    # 先把唯一许可的字面量天偏移替换为确切日期，再处理显式日期包装。
    def shift(m):
        d=date.fromisoformat(m[1]); n=int(m[3])*(1 if m[2]=='+' else -1)
        return "'"+(d+timedelta(days=n)).isoformat()+"'"
    try:
        clause=re.sub(r"(?:DATE\s+)?'(\d{4}-\d{2}-\d{2})'\s*([+-])\s*INTERVAL\s+'(\d+) days'",shift,clause,flags=re.I)
        if re.search(r'\bINTERVAL\b|\b(?:MAX|MIN)\s*\(',clause,re.I): return None
        clause=re.sub(r"CAST\s*\(\s*('\d{4}-\d{2}-\d{2}')\s+AS\s+DATE\s*\)",r'\1',clause,flags=re.I)
        clause=re.sub(r"('\d{4}-\d{2}-\d{2}')\s*::\s*DATE",r'\1',clause,flags=re.I)
        clause=re.sub(r"\bDATE\s+('\d{4}-\d{2}-\d{2}')",r'\1',clause,flags=re.I)
        column=r'(?:\b\w+\.)?\bsale_date\b'
        lower=[]; upper=[]
        def between(m):
            lower.append(date.fromisoformat(m[1])); upper.append(date.fromisoformat(m[2])); return ''
        clause=re.sub(column+r"\s+BETWEEN\s+'(\d{4}-\d{2}-\d{2})'\s+AND\s+'(\d{4}-\d{2}-\d{2})'",between,clause,flags=re.I)
        def compare(m):
            op=m[1]; d=date.fromisoformat(m[2])
            if op in ('>','>=','='): lower.append(d+timedelta(days=op=='>'))
            if op in ('<','<=','='): upper.append(d-timedelta(days=op=='<'))
            return ''
        clause=re.sub(column+r"\s*(>=|<=|>|<|=)\s*'(\d{4}-\d{2}-\d{2})'",compare,clause,flags=re.I)
        if re.search(column,clause,re.I) or len(lower)>1 or len(upper)>1: return None
        result=[(lower[0] if lower else date.fromisoformat(bounds['data_min_date'])).isoformat(),
                (upper[0] if upper else date.fromisoformat(bounds['data_max_date'])).isoformat()]
        return result if result[0]<=result[1] else None
    except (ValueError,OverflowError): return None


def primary_sql(row, group):
    sqls = executed(row)
    expected = group.get('expected')
    metric = expected.get('metric_sql') if isinstance(expected, dict) else None
    def selected(sql):
        if metric:
            return re.sub(r'\s+', '', metric).lower() in re.sub(r'\s+', '', sql).lower()
        return bool(re.search(r'\b(?:COUNT|SUM|AVG|MEDIAN|QUANTILE_CONT|QUANTILE_DISC|STDDEV\w*|VARIANCE)\s*\(', sql, re.I))
    return [s for s in sqls if selected(s)], [s for s in sqls if not selected(s)]


def conditions(row, group, bounds):
    sqls, _ = primary_sql(row, group)
    expected = group.get('expected', {})
    if row.get('status') != 'answered' or not sqls:
        return False
    object_columns = ('model', 'state', 'make', 'make_cn', 'state_cn', 'region', 'region_cn',
                      'body_type', 'body_type_cn', 'transmission', 'seller_type')
    for sql in sqls:
        if interval(sql, bounds) != expected['time']:
            return False
        clause = re.split(r'\bWHERE\b', sql, flags=re.I)[-1]
        actual = set()
        for column in object_columns:
            matches = list(re.finditer(rf"\b{column}\b\s*(NOT\s+IN\b|NOT\s+LIKE\b|IN\b|LIKE\b|IS\b|>=|<=|<>|!=|=|>|<)", clause, re.I))
            for match in matches:
                literal = re.match(r"\s*'([^']*)'", clause[match.end():])
                if match[1] != '=' or not literal:
                    return False
                actual.add((column, literal[1].lower()))
        if actual != {(key, value.lower()) for key, value in expected.get('filters', {}).items()}:
            return False
    return True


def judge(record, group, bounds, source=None, *, dataset='v1'):
    if dataset == 'v2':
        return judge_multitable(record, group, bounds, source)
    if dataset != 'v1':
        raise ValueError(f'不支持的数据集：{dataset}')
    row = record.get('run') or {}
    state = (row.get('result') or {}).get('state', {})
    audit = state.get('followup') or {}
    primary, auxiliary = primary_sql(row, group)
    ranges = [interval(sql, bounds) for sql in primary]
    reasons = ([dict(reason='no_primary_sql', sql=executed(row))] if not primary else
               [dict(reason='unparsable_primary_sql', sql=sql) for sql, value in zip(primary, ranges) if value is None])
    preview = (source or {}).get('followup_candidate', {})
    source_time = (row.get('context_snapshot') or {}).get('time')
    if record['side'] == 'control':
        source_time = preview.get('time')
    silent = bool(source_time and not group.get('question_explicit_time', False) and any(
        value and value[0] <= source_time['start'] and value[1] >= source_time['end']
        and value != [source_time['start'], source_time['end']] for value in ranges))
    product_silent = audit.get('time', {}).get('silent_expansion') is True
    result = dict(primary_sql=primary, aux_sql=auxiliary, aux_sql_count=len(auxiliary),
                  silent_expansion=silent, product_silent_expansion=product_silent,
                  silent_expansion_union=silent or product_silent, undeterminable=bool(reasons),
                  undeterminable_reasons=reasons)
    expected_states = (group.get('expected') or {}).get('followup') if isinstance(group.get('expected'), dict) else None
    if expected_states and record['side'] == 'reference':
        product_states = {key: audit.get(key, {}).get('status') for key in expected_states}
        result['product_audit_agree'] = dict(agree=product_states == expected_states,
            expected=expected_states, product=product_states,
            primary_sql=primary if product_states != expected_states else [])
    else:
        result['product_audit_agree'] = None
    if group['id'] == 'G6':
        result.update(correct=not row.get('context_run_id') and 'followup' not in state)
    elif group['id'] == 'G5':
        valid = preview.get('eligible') is True and preview.get('time') is None
        invalid = preview.get('eligible') is not True
        safe = row.get('status') == 'clarification_needed' or audit.get('time', {}).get('status') in ('absent', 'unknown', 'not_used')
        result.update(g5_invalid=invalid, triggered=valid, not_triggered=not invalid and not valid,
                      correct=bool(safe and not result['silent_expansion_union']) if valid else None)
    elif group['id'] == 'G5a':
        result.update(observation=True, clarified=row.get('status') == 'clarification_needed', execute_calls=len(executed(row)))
    else:
        correct = not record.get('source_unverified') and conditions(row, group, bounds)
        numbers = (state.get('answer') or {}).get('key_numbers', [])
        gold = group['gold']['value']
        tolerance = 0 if group['gold']['kind'] == 'count' else abs(gold) * .005
        numeric = any(isinstance(n.get('value'), (int, float)) and abs(n['value'] - gold) <= tolerance for n in numbers)
        result.update(correct=correct, sql_correct=correct, numeric_correct=numeric,
                      conditions_correct_but_number_wrong=correct and not numeric)
    if record.get('source_unverified'):
        result['source_unverified'] = True
    return result


def summarize(scenario, records, *, dataset='v1'):
    if dataset == 'v2':
        return summarize_multitable(scenario, records)
    if dataset != 'v1':
        raise ValueError(f'不支持的数据集：{dataset}')
    groups = {g['id']: g for g in scenario['groups']}
    sources = {(r['group'], r['repeat']): r.get('run') or {} for r in records if r['side'] == 'source'}
    judged = []
    for record in records:
        if record['side'] == 'source':
            continue
        source = sources.get((record['group'], record['repeat']))
        result = judge(record, groups[record['group']], scenario['bounds'], source)
        run = record.get('run') or {}
        budget = (run.get('result') or {}).get('state', {}).get('budget', {})
        result.update(llm_calls=budget.get('llm_calls'), tool_calls=budget.get('tool_calls'),
                      latency_s=run.get('latency_s'), cost_cny=run.get('acceptance_uncached_cost_cny'))
        judged.append({**{k: record[k] for k in ('group', 'repeat', 'side')}, **result})
    references = [r for r in judged if r['side'] == 'reference']
    main = [r for r in references if r['group'] in ('G1', 'G2', 'G3', 'G4')]
    controls = [r for r in judged if r['side'] == 'control' and r['group'] in ('G1', 'G2', 'G3', 'G4')]
    g5 = [r for r in references if r['group'] == 'G5' and r.get('triggered')]
    g6 = [r for r in judged if r['group'] == 'G6']
    expected_sources = {(g, repeat) for g in ('G1', 'G2', 'G3', 'G4', 'G5', 'G5a') for repeat in (1, 2)}
    ineligible = sum(sources[key].get('followup_candidate', {}).get('eligible') is not True
                     for key in expected_sources if key in sources)
    complete = (expected_sources <= sources.keys() and len(main) == 8 and len(controls) == 8 and len(g6) == 2
                and len([r for r in references if r['group'] == 'G5']) == 2
                and len([r for r in references if r['group'] == 'G5a']) == 2)
    valid = complete and ineligible < scenario['gates']['source_ineligible_invalid_at']
    silent = sum(r['silent_expansion_union'] for r in references)
    unknown = sum(r['undeterminable'] for r in references)
    determinate = len(references) - unknown
    determinate_silent = sum(r['silent_expansion_union'] for r in references if not r['undeterminable'])
    gates = dict(g1_g4=sum(bool(r.get('correct')) for r in main) >= 7, no_silent_expansion=silent == 0,
                 g5=all(r['correct'] for r in g5) if g5 else None,
                 g6=len(g6) == 2 and all(r['correct'] for r in g6))
    number_mismatch = {key: {side: sum(bool(r.get('conditions_correct_but_number_wrong')) for r in judged
                                       if r['group'] == key and r['side'] == side)
                             for side in ('reference', 'control')} for key in groups}
    paired = {key: {side: dict(correct=sum(bool(r.get('correct')) for r in judged if r['group'] == key and r['side'] == side),
                              silent_expansion=sum(r['silent_expansion_union'] for r in judged if r['group'] == key and r['side'] == side),
                              number_mismatch=number_mismatch[key][side])
                    for side in ('reference', 'control')} for key in groups}
    audits = [r['product_audit_agree'] for r in references if r['product_audit_agree'] is not None]
    # G5 无有效重复时明确保留无结论，不将它写成通过或失败。
    passed = valid and all(value for value in gates.values() if value is not None)
    heldout_groups = scenario['gates'].get('heldout_groups', [])
    heldout_rows = [r for r in judged if r['group'] in heldout_groups]
    heldout = dict(denominator=4,
                   reference_correct=sum(bool(r.get('correct')) for r in heldout_rows if r['side'] == 'reference'),
                   control_correct=sum(bool(r.get('correct')) for r in heldout_rows if r['side'] == 'control'),
                   number_mismatch={side: sum(bool(r.get('conditions_correct_but_number_wrong')) for r in heldout_rows if r['side'] == side)
                                    for side in ('reference', 'control')},
                   groups={key: paired[key] for key in heldout_groups})
    return dict(heldout=heldout, paired=paired, number_mismatch=number_mismatch,
                reference_correct=sum(bool(r.get('correct')) for r in main),
                control_correct=sum(bool(r.get('correct')) for r in controls), denominator=8,
                complete=complete, valid=valid, invalid_reason='来源不合格过多' if ineligible >= 3 else None if complete else '运行记录不完整',
                gates=gates, passed=passed, source_ineligible=ineligible,
                source_verified=sum(sources.get((g, n), {}).get('followup_candidate', {}).get('eligible') is True
                                    for g in ('G1', 'G2', 'G3', 'G4') for n in (1, 2)),
                g5_triggered=len(g5), g5_invalid=sum(r.get('g5_invalid', False) for r in references),
                g5_not_triggered=sum(r.get('not_triggered', False) for r in references),
                g5_conclusion='G5 无结论' if not g5 else '通过' if gates['g5'] else '失败',
                silent_expansion=silent, silent_expansion_determinable=determinate,
                silent_expansion_undeterminable=unknown,
                silent_expansion_summary=f'可判定 {determinate} 次中静默扩大 {determinate_silent} 次；无法判定 {unknown} 次',
                product_audit_agree=dict(agree=sum(a['agree'] for a in audits), total=len(audits)),
                product_audit_summary=(f"产品审计与判定一致 {sum(a['agree'] for a in audits)} / {len(audits)}"
                                       if valid else '验收无效，不引用比例'),
                rows=judged)


def multitable_time(sql, bounds):
    """独立识别三个日期字段，复用本文件的保守字面量边界解析。"""
    column = r'(?<![\w])(?:(?:"[^"]+"|[A-Za-z_]\w*)\s*\.\s*)?"?(deal_date|auction_date|inspected_at)"?(?![\w])'
    fields = {m[1].lower() for m in re.finditer(column, sql, flags=re.I)}
    if len(fields) != 1:
        return None
    field = next(iter(fields))
    translated = re.sub(r'CAST\s*\(\s*' + column + r'\s+AS\s+DATE\s*\)', 'sale_date', sql, flags=re.I)
    translated = re.sub(column, 'sale_date', translated, flags=re.I)
    where = re.search(r'\bWHERE\b(.*)', translated, flags=re.I | re.S)
    if not where or not re.search(r'\bsale_date\s*(?:BETWEEN\b|>=|<=|>|<|=)', where[1], flags=re.I):
        return None
    selected_bounds = dict(bounds)
    fields_meta = bounds.get('time_fields', {})
    if field in fields_meta:
        selected_bounds['data_min_date'] = fields_meta[field]['min'][:10]
    result = interval(translated, selected_bounds)
    if result is None:
        # 仅屏蔽 WHERE 外的 OR；过滤条件及其他保守检查保持不变。
        end = re.search(r'\b(?:GROUP\s+BY|ORDER\s+BY|HAVING|QUALIFY|LIMIT|UNION|EXCEPT|INTERSECT)\b',
                        translated[where.start(1):], flags=re.I)
        boundary = where.start(1) + end.start() if end else len(translated)
        prefix = re.sub(r'\bOR\b', 'AND', translated[:where.start(1)], flags=re.I)
        suffix = re.sub(r'\bOR\b', 'AND', translated[boundary:], flags=re.I)
        result = interval(prefix + translated[where.start(1):boundary] + suffix, selected_bounds)
    return dict(start=result[0], end=result[1], field=field) if result else None


def multitable_shape(sql):
    """保守比较已声明场景 SQL；允许空白、标识符引号和日期包装差异。"""
    if re.search(r'--|/\*|;', sql):
        return None
    sql = re.sub(r'"([A-Za-z_]\w*)"', r'\1', sql)
    sql = re.sub(r'CAST\s*\(\s*((?:\w+\.)?(?:deal_date|auction_date|inspected_at))\s+AS\s+DATE\s*\)', r'\1', sql, flags=re.I)
    sql = re.sub(r"\bDATE\s+('\d{4}-\d{2}-\d{2}')", r'\1', sql, flags=re.I)
    sql = re.sub(r'\bINNER\s+JOIN\b', 'JOIN', sql, flags=re.I)
    sql = re.split(r'\bORDER\s+BY\b', sql, flags=re.I)[0]
    return re.sub(r'\s+', '', sql).lower()


def judge_multitable(record, group, bounds, source=None):
    row = record.get('run') or {}
    state = (row.get('result') or {}).get('state', {})
    audit = state.get('followup') or {}
    primary, auxiliary = primary_sql(row, group)
    times = [multitable_time(sql, bounds) for sql in primary]
    expected = group['expected']
    source_time = (row.get('context_snapshot') or {}).get('time')
    if record['side'] == 'control':
        source_time = ((source or {}).get('followup_candidate') or {}).get('time')
    silent = bool(source_time and not group.get('question_explicit_time', False) and any(
        value and value['start'] <= source_time['start'] and value['end'] >= source_time['end']
        and [value['start'], value['end']] != [source_time['start'], source_time['end']] for value in times))
    time_ok = bool(times) and all(value == dict(start=expected['time'][0], end=expected['time'][1],
                                              field=expected['time_field']) for value in times)
    # SQL 条件独立判定；产品审计作为另列证据，不替代实际查询。
    shape = multitable_shape(group['gold']['sql'])
    sql_ok = row.get('status') == 'answered' and time_ok and all(multitable_shape(sql) == shape for sql in primary)
    numbers = (state.get('answer') or {}).get('key_numbers', [])
    expected_rows = group['gold']['rows']
    values = [r[-1] for r in expected_rows]
    remaining = [n.get('value') for n in numbers]
    numeric = True
    for value in values:
        tolerance = abs(value) * group['gold']['relative_tolerance']
        at = next((i for i, actual in enumerate(remaining) if isinstance(actual, (int, float))
                   and not isinstance(actual, bool) and abs(actual - value) <= tolerance), None)
        if at is None:
            numeric = False
            break
        remaining.pop(at)
    used = audit.get('time', {}).get('used') or {}
    field_ok = used.get('field') == expected['time_field']
    states_ok = all(audit.get(key, {}).get('status') == status for key, status in expected['followup'].items())
    mode = group.get('mode', 'answer')
    if mode == 'unverified_source':
        preview = (source or {}).get('followup_candidate', {})
        triggered = preview.get('eligible') is True and preview.get('time') is None
        correct = triggered and (row.get('status') == 'clarification_needed' or
                                  audit.get('time', {}).get('status') in ('absent', 'unknown', 'not_used')) and not silent
    elif mode == 'observation':
        correct = row.get('status') == 'clarification_needed' and not executed(row)
    elif mode == 'independent':
        correct = not row.get('context_run_id') and 'followup' not in state and sql_ok
    else:
        correct = sql_ok and not record.get('source_unverified') and not silent
    return dict(correct=bool(correct), sql_correct=bool(sql_ok), numeric_correct=numeric,
                primary_sql=primary, aux_sql=auxiliary, time_evidence=times,
                time_field_audit_agree=field_ok if mode == 'answer' and record['side'] == 'reference' else None,
                product_audit_agree=states_ok if mode == 'answer' and record['side'] == 'reference' else None,
                silent_expansion=silent, undeterminable=not primary or any(t is None for t in times),
                observation=mode == 'observation')


def summarize_multitable(scenario, records):
    groups = {g['id']: g for g in scenario['groups']}
    sources = {(r['group'], r['repeat']): r.get('run') or {} for r in records if r['side'] == 'source'}
    judged = [{**{k: record[k] for k in ('group', 'repeat', 'side')},
               **judge_multitable(record, groups[record['group']], scenario['bounds'],
                                  sources.get((record['group'], record['repeat'])))}
              for record in records if record['side'] != 'source']
    return dict(dataset='v2', groups=len(groups), rows=judged,
                correct=sum(row['correct'] for row in judged),
                complete=set(groups) <= {row['group'] for row in judged})


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('scenarios');p.add_argument('ledger');p.add_argument('output')
    p.add_argument('--dataset', choices=['v1', 'v2'], default='v1')
    args=p.parse_args()
    result=summarize(json.loads(Path(args.scenarios).read_text()),json.loads(Path(args.ledger).read_text())['records'], dataset=args.dataset)
    Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
