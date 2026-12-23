"""参考答案的额外检查与人工核对表（T07）。只读执行 SQL，不修改题目文件。

检查项：
- ranked_list：查出最终 ORDER BY 的排序指标，检查第 N 与第 N+1 名是否并列；ordered=true 时检查前 N 名内部并列；
  同时取每组的 COUNT(*)，标出样本量 < MIN_SAMPLE 的名次（最终查询不是分组聚合时无法取得，给出提示）。
- value：gold 为 0、NULL 或绝对值 < 0.001。
- 稀疏区间：识别 sale_date 的 BETWEEN 或 >=/> 与 <=/< 配对，开端点换算为自然日；
  与 meta.sparse_periods 重叠仅提示、不算错误，无法可靠配对时提示人工核对。
- 消歧配对：notes 含「消歧」的 L1 题，留给 AMB 生成后配对核对。
"""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import re
import duckdb
from evals.build_gold import query
from evals.schema import Task, read_jsonl

CATEGORY_ORDER = ['L1', 'L2', 'L3', 'AMB', 'SYN']
ORDER_TAIL = re.compile(r'ORDER\s+BY\s+(?P<metric>.+?)\s+(?P<dir>DESC|ASC)\s*,\s*[\w.]+(?:\s+ASC)?'
                        r'(?:\s+LIMIT\s+(?P<limit>\d+))?\s*;?\s*', re.IGNORECASE | re.DOTALL)
NEAR_TIE = 0.005   # 相对差距小于 0.5% 时提示「接近并列」
MIN_SAMPLE = 30    # ranked_list 名次的最小样本量


def parts(gold):
    return gold['parts'] if gold['type'] == 'composite' else [gold]


def final_select_from(sql):
    """最后一个顶层 SELECT 之后、括号深度为 0 的第一个 FROM 的位置。"""
    start = max(m.start() for m in re.finditer(r'\bSELECT\b', sql, re.IGNORECASE))
    depth = 0
    for index in range(start, len(sql)):
        char = sql[index]
        depth += char == '('
        depth -= char == ')'
        if depth == 0 and re.match(r'\sFROM\s', sql[index:index + 6], re.IGNORECASE):
            return index
    raise ValueError('找不到最终 SELECT 的 FROM')


def rank_query(sql, with_count=False):
    """把最终 ORDER BY 的排序指标作为额外列 __rank_metric 查出（with_count 时再加每组 COUNT(*) 列 __rank_n）；
    有 LIMIT N 时改为 LIMIT N+1。
    返回 (改写后的 SQL, N 或 None, 方向)；不符合「ORDER BY 指标, 并列键 [LIMIT N]」形式时返回 None。"""
    # 只看最后一个顶层 ORDER BY（CTE 里的 ORDER BY 在括号内，不算）。
    tops = [m.start() for m in re.finditer(r'\bORDER\s+BY\b', sql, re.IGNORECASE)
            if sql[:m.start()].count('(') == sql[:m.start()].count(')')]
    tail = ORDER_TAIL.fullmatch(sql, tops[-1]) if tops else None
    if not tail:
        return None
    limit = int(tail['limit']) if tail['limit'] else None
    body = sql[:tail.start()]
    position = final_select_from(body)
    order = sql[tail.start():tail.end()]
    if limit is not None:
        order = re.sub(r'LIMIT\s+\d+', f'LIMIT {limit + 1}', order, flags=re.IGNORECASE)
    extra = f", ({tail['metric']}) AS __rank_metric" + (', COUNT(*) AS __rank_n' if with_count else '')
    rewritten = f"{body[:position]}{extra}{body[position:]}{order}"
    return rewritten, limit, tail['dir'].upper()


def close(a, b):
    return a == b or (a is not None and b is not None and abs(a - b) <= NEAR_TIE * max(abs(a), abs(b)))


def check_ranked(part, db):
    rewritten = rank_query(part['reference_sql'])
    if rewritten is None:
        return [('提示', '排序子句不是「ORDER BY 指标, 并列键 [LIMIT N]」形式，未自动检查并列')]
    sql, limit, direction = rewritten
    counted = True
    try:
        # 最终查询是分组聚合时，COUNT(*) 就是每组样本量；否则（如从 CTE 直接选取）会报错，退回只取排序指标。
        rows, columns = query(rank_query(part['reference_sql'], with_count=True)[0], db, columns=True)
    except Exception:
        rows, columns = query(sql, db, columns=True)
        counted = False
    label_at = columns.index('label') if 'label' in columns else 0
    metric_at = columns.index('__rank_metric')
    sizes = [r[columns.index('__rank_n')] if counted else None for r in rows]
    ranked = [(str(r[label_at]), None if r[metric_at] is None else float(r[metric_at])) for r in rows]
    top = ranked if limit is None else ranked[:limit]
    show = '；'.join((f'{i}. {label} = {metric:.6g}' if metric is not None else f'{i}. {label} = NULL')
                    + (f'（n={n}）' if n is not None else '')
                    for i, ((label, metric), n) in enumerate(zip(ranked, sizes), 1))
    notes = [('信息', f"排序指标（{direction}{'' if limit is None else f'，取前 {limit} 名并多查 1 名'}）：{show}")]
    if not counted:
        notes.append(('提示', '最终查询不是分组聚合，未能自动取得每组样本量，请人工确认'))
    small = [f'第 {i} 名 {label}（n={n}）' for i, ((label, _), n) in enumerate(zip(top, sizes), 1)
             if n is not None and n < MIN_SAMPLE]
    if small:
        notes.append(('样本', f"样本量 < {MIN_SAMPLE}：{'；'.join(small)}"))
    if limit is not None and len(ranked) > limit:
        (a, x), (b, y) = ranked[limit - 1], ranked[limit]
        if x == y:
            notes.append(('警告', f'第 {limit} 名 {a} 与第 {limit + 1} 名 {b} 并列（{x:.6g}），名单取决于并列键'))
        elif close(x, y):
            notes.append(('提示', f'第 {limit} 名 {a}（{x:.6g}）与第 {limit + 1} 名 {b}（{y:.6g}）接近并列'))
    if part.get('ordered'):
        for i, ((a, x), (b, y)) in enumerate(zip(top, top[1:]), 1):
            if x == y:
                notes.append(('警告', f'ordered=true，但第 {i} 名 {a} 与第 {i + 1} 名 {b} 并列（{x:.6g}）'))
            elif close(x, y):
                notes.append(('提示', f'ordered=true，第 {i} 名 {a}（{x:.6g}）与第 {i + 1} 名 {b}（{y:.6g}）接近并列'))
    if any(metric is None for _, metric in top):
        notes.append(('警告', '前 N 名中有排序指标为 NULL 的项'))
    return notes


def check_value(value, abs_tolerance=None):
    if value is None:
        return [('警告', 'gold 为 NULL')]
    if value == 0:
        rule = f'abs_tolerance={abs_tolerance:g}' if abs_tolerance is not None else '默认绝对误差 0.0005'
        return [('警告', f'gold 为 0：相对误差不适用，按 {rule} 判分')]
    if abs(value) < 0.001:
        if abs_tolerance is None:
            return [('警告', f'gold 绝对值极小（{value:.6g}）：确认单位，并考虑设置 abs_tolerance')]
        if abs_tolerance >= abs(value):
            return [('警告', f'gold 绝对值极小（{value:.6g}），abs_tolerance={abs_tolerance:g} 不小于 |gold|：回答 0 也会判对')]
        return [('提示', f'gold 绝对值极小（{value:.6g}），已设置 abs_tolerance={abs_tolerance:g}')]
    return []


# 有限词法扫描：先匹配完整日期条件，再跳过字符串/注释；不跨 OR、子查询或括号配对。
DATE_COLUMN = r"\b(?:[a-z_]\w*\.)?sale_date\b"
DATE_LITERAL = r"\bDATE\s*'[^']*'"
DATE_OP = r">=|<=|>|<"
DATE_TOKEN = re.compile(
    r"(?P<comment>--[^\n]*|/\*.*?\*/)|"
    rf"(?P<range>{DATE_COLUMN}\s+(?P<negated>NOT\s+)?BETWEEN\s+{DATE_LITERAL}\s+AND\s+{DATE_LITERAL})|"
    rf"(?P<bound>(?P<column>{DATE_COLUMN})\s*(?P<op>{DATE_OP})\s*(?P<literal>{DATE_LITERAL}))|"
    rf"(?P<reverse>(?P<left>{DATE_LITERAL})\s*(?P<reverse_op>{DATE_OP})\s*(?P<right>{DATE_COLUMN}))|"
    r"(?P<neg_open>\bNOT\s*\()|"
    r"(?P<quoted>'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")|"
    r"(?P<open>\()|(?P<close>\))|(?P<barrier>\b(?:SELECT|WHERE|HAVING|ON|UNION|OR|NOT|CASE|WHEN|THEN|ELSE|END)\b|;)",
    re.IGNORECASE | re.DOTALL)


def date_intervals(sql):
    """返回可确认的闭区间和无法确认的原因；按表达式作用域分组。"""
    ranges, warnings, groups = set(), [], {}
    scope, serial, segment = [], 0, 0
    negation_depth = None
    for token in DATE_TOKEN.finditer(sql):
        kind = token.lastgroup
        if kind in ('open', 'neg_open'):
            serial += 1
            scope.append(serial)
            if kind == 'neg_open' and negation_depth is None:
                negation_depth = len(scope)
        elif kind == 'close':
            if len(scope) == negation_depth:
                negation_depth = None
            if scope:
                scope.pop()
        elif kind == 'barrier':
            segment += 1
        elif kind in ('range', 'bound', 'reverse') and (negation_depth is not None or token['negated']):
            warnings.append('NOT 日期条件无法配对为包含区间，请人工核对：' + token.group())
        elif kind in ('range', 'bound') and re.match(r'\s*[+-]', sql[token.end():]):
            warnings.append('日期端点含算术表达式（如 INTERVAL），无法配对，请人工核对：' + token.group())
        elif kind == 'range':
            values = re.findall(r"'([^']*)'", token.group())
            try:
                a, b = map(date.fromisoformat, values)
                if a > b:
                    raise ValueError('下界晚于上界')
                ranges.add((a, b))
            except ValueError:
                warnings.append('日期 BETWEEN 非法或为空，请人工核对：' + token.group())
        elif kind in ('bound', 'reverse'):
            if kind == 'reverse':
                column, literal = token['right'], token['left']
                op = {'<': '>', '<=': '>=', '>': '<', '>=': '<='}[token['reverse_op']]
            else:
                column, literal, op = token['column'], token['literal'], token['op']
            key = (tuple(scope), segment, column.lower())
            groups.setdefault(key, []).append((op, literal.split("'")[1]))
    for bounds in groups.values():
        lows = [(op, value) for op, value in bounds if op.startswith('>')]
        highs = [(op, value) for op, value in bounds if op.startswith('<')]
        try:
            if len(lows) != 1 or len(highs) != 1:
                raise ValueError('上下界缺失或存在多个候选')
            lo, hi = lows[0], highs[0]
            a = date.fromisoformat(lo[1]) + timedelta(days=lo[0] == '>')
            b = date.fromisoformat(hi[1]) - timedelta(days=hi[0] == '<')
            if a > b:
                raise ValueError('日期区间为空')
            ranges.add((a, b))
        except (ValueError, OverflowError) as exc:
            warnings.append(f'日期上下界无法可靠配对，请人工核对：{bounds}（{exc}）')
    return sorted(ranges), warnings


def sparse_overlaps(sql, sparse, db):
    found = []
    ranges, _ = date_intervals(sql)
    for a, b in ranges:
        start, end = a.isoformat(), b.isoformat()
        for period in sparse:
            s, e = date.fromisoformat(period['start']), date.fromisoformat(period['end'])
            if a <= e and s <= b:
                overlap = (min(b, e) - max(a, s)).days + 1
                rows = query(f"SELECT COUNT(*) FROM sales_enriched WHERE sale_date BETWEEN DATE '{start}' AND DATE '{end}'", db)[0][0]
                found.append(f'{start}～{end}（{rows} 行）与稀疏区间 {s}～{e} 重叠 {overlap} 天')
    return found


def check_task(task, db, sparse):
    notes = []
    gold = task['gold']
    for index, part in enumerate(parts(gold), 1):
        prefix = f'part {index}：' if gold['type'] == 'composite' else ''
        if part['type'] == 'ranked_list':
            notes += [(level, prefix + text) for level, text in check_ranked(part, db)]
        elif part['type'] == 'value':
            notes += [(level, prefix + text) for level, text in check_value(part.get('value'), part.get('abs_tolerance'))]
        elif part['type'] == 'values':
            for item in part['items']:
                notes += [(level, f"{prefix}{item['label']}：{text}") for level, text in check_value(item.get('value'), part.get('abs_tolerance'))]
        if part.get('reference_sql'):
            notes += [('稀疏', prefix + text) for text in sparse_overlaps(part['reference_sql'], sparse, db)]
            _, warnings = date_intervals(part['reference_sql'])
            notes += [('提示', prefix + text) for text in warnings]
    if task['category'] == 'L1' and '消歧' in task.get('notes', ''):
        notes.append(('配对', f"消歧配对题：{task['notes'].strip('；')}"))
    return notes


def gold_summary(gold):
    kind = gold['type']
    if kind == 'value':
        extra = ''.join(f'，{k}={gold[k]}' for k in ('tolerance', 'abs_tolerance', 'compare_abs') if gold.get(k) not in (None, False))
        return f"value = {gold.get('value')}{extra}"
    if kind == 'values':
        items = '；'.join(f"{i['label']} = {i.get('value')}" for i in gold['items'])
        return f"values：{items}" + ('（compare_abs）' if gold.get('compare_abs') else '')
    if kind == 'ranked_list':
        items = '；'.join(f"{n}. {i['label']}" + (f"（{'、'.join(i['aliases'])}）" if i.get('aliases') else '')
                         for n, i in enumerate(gold['items'], 1))
        return f"ranked_list（ordered={str(gold['ordered']).lower()}）：{items or '（空）'}"
    if kind == 'clarify':
        return f"clarify：可接受类型 {', '.join(gold['acceptable_types'])}"
    if kind == 'rubric':
        criteria = '；'.join(f"{c['id']}（权重 {c['weight']}）{c['description']}" for c in gold['criteria'])
        return f"rubric：{criteria}｜必提：{'、'.join(gold['must_mention']) or '无'}｜禁止：{'、'.join(gold['must_not']) or '无'}"
    return 'composite：\n' + '\n'.join(f'  - part {i}：{gold_summary(p)}' for i, p in enumerate(gold['parts'], 1))


def sort_key(task):
    category = task['category']
    return CATEGORY_ORDER.index(category) if category in CATEGORY_ORDER else len(CATEGORY_ORDER), task['task_id']


def sqls(gold):
    return [(f'part {i}' if gold['type'] == 'composite' else '', p['reference_sql'])
            for i, p in enumerate(parts(gold), 1) if p.get('reference_sql')]


def run(outputs, drafts, db, checks_out, review_out, title):
    meta = dict(duckdb.connect(str(db), read_only=True).execute('SELECT key, value FROM meta').fetchall())
    sparse = json.loads(meta['sparse_periods'])
    built = {}
    for path in outputs:
        for row in read_jsonl(path):
            Task.model_validate(row).ready()
            built[row['task_id']] = dict(row, _file=Path(path).name)
    failed = {}
    for path in drafts:
        for row in read_jsonl(path):
            if row['task_id'] not in built:
                failed[row['task_id']] = dict(row, _file=Path(path).name)
    results = {tid: check_task(t, db, sparse) for tid, t in built.items()}
    ordered = sorted([*built.values(), *failed.values()], key=sort_key)

    def section(level, heading):
        rows = [(tid, text) for tid in sorted(results, key=lambda t: sort_key(built[t]))
                for lv, text in results[tid] if lv == level]
        return [f'## {heading}（{len({tid for tid, _ in rows})} 题）', ''] + ([f'- {tid}：{text}' for tid, text in rows] or ['- 无']) + ['']

    lines = [f'# {title}：参考答案额外检查', '',
             f"数据库：`{db}`；稀疏区间：{'、'.join(f'{p['start']}～{p['end']}' for p in sparse)}。",
             f'已构建 {len(built)} 题；构建失败、未参与检查 {len(failed)} 题：{", ".join(sorted(failed)) or "无"}。', '',
             '「警告」需要人工处理；「提示」供核对时参考；稀疏区间与消歧配对只列出，不算错误。', '']
    lines += section('警告', '警告：并列 / gold 取值异常')
    lines += section('提示', '提示：接近并列或无法自动检查')
    lines += section('样本', f'ranked_list 名次样本量 < {MIN_SAMPLE}')
    lines += section('稀疏', '结果依赖稀疏区间（不算错误）')
    pairs = [t for t in ordered if t['task_id'] in built and t['category'] == 'L1' and '消歧' in t.get('notes', '')]
    lines += [f'## L1 消歧配对题（{len(pairs)} 道，留给 AMB 生成后配对核对）', '', '| 题号 | 题面 | notes |', '|---|---|---|']
    lines += [f"| {t['task_id']} | {t['question']} | {t['notes'].strip('；')} |" for t in pairs] + ['']
    lines += section('信息', 'ranked_list 排序指标明细')
    Path(checks_out).parent.mkdir(parents=True, exist_ok=True)
    Path(checks_out).write_text('\n'.join(lines), encoding='utf-8')

    review = [f'# {title}：人工核对表', '',
              f'共 {len(ordered)} 题，按类别（{" → ".join(CATEGORY_ORDER)}）和题号排序。核对通过后运行：', '',
              '```bash', 'python -m evals.mark_verified --tasks <文件> --ids <题号,题号>', '```', '']
    for task in ordered:
        tid = task['task_id']
        review += [f'## {tid}', '', f"- 类别：{task['category']}" + (f"（group_id：{task['group_id']}）" if task.get('group_id') else ''),
                   f"- 文件：`{task['_file']}`", f"- 题面：{task['question']}"]
        if tid in failed:
            review += ['- **build_gold 失败，未生成 gold，见错误报告**']
        review += [f'- gold 摘要：{gold_summary(task["gold"])}']
        if task.get('constraints'):
            review += [f"- 轨迹约束：{', '.join(task['constraints'])}"]
        if task.get('notes'):
            review += [f"- notes：{task['notes']}"]
        hints = results.get(tid, [])
        review += ['- 检查提示：' + ('无' if not hints else '')] + [f'  - [{level}] {text}' for level, text in hints]
        for name, sql in sqls(task['gold']):
            review += ['', f'参考 SQL{(" " + name) if name else ""}：', '', '```sql', sql, '```']
        review += ['', '- [ ] 核对通过', '']
    Path(review_out).parent.mkdir(parents=True, exist_ok=True)
    Path(review_out).write_text('\n'.join(review), encoding='utf-8')
    return results, failed


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--outputs', nargs='+', required=True, help='build_gold 生成的题目文件')
    p.add_argument('--drafts', nargs='*', default=[], help='对应的草稿，用于列出构建失败的题')
    p.add_argument('--db', default='data/car_sales.duckdb')
    p.add_argument('--checks-out', required=True)
    p.add_argument('--review-out', required=True)
    p.add_argument('--title', default='参考答案')
    args = p.parse_args()
    results, failed = run(args.outputs, args.drafts, args.db, args.checks_out, args.review_out, args.title)
    counts = {level: sum(lv == level for notes in results.values() for lv, _ in notes) for level in ('警告', '提示', '样本', '稀疏', '配对')}
    print(json.dumps(dict(checked=len(results), failed=sorted(failed), **counts), ensure_ascii=False))


if __name__ == '__main__':
    main()
