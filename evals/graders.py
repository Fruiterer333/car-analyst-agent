"""五种参考答案判分，只读取公开 Answer。"""
import re
from evals.schema import JudgeError, Scores


def answer(result):
    return result.state.get('answer') or {}


TRANSFORMS = ('none', 'x100', 'div100')


def candidates(value):
    """v1.19：每个回答值同时尝试原值、×100、÷100（百分数与小数双向换算，不论 unit）；顺序与 TRANSFORMS 对应。"""
    return [value, value * 100, value / 100]


def limit(expected, tolerance=0.01, abs_tolerance=None):
    """有 abs_tolerance 时用绝对误差；否则 |gold| < 0.05 用绝对误差 0.0005，其余用相对误差 tolerance。"""
    if abs_tolerance is not None:
        return abs_tolerance
    return 0.0005 if abs(expected) < 0.05 else abs(expected) * tolerance


def error(expected, number, tolerance=0.01, compare_abs=False, abs_tolerance=None):
    """返回 (误差 / 允许误差, 匹配方式 none / x100 / div100)；不在容差内时返回 None。误差相同时优先原值。"""
    value = number['value']
    if compare_abs:
        expected, value = abs(expected), abs(value)
    allowed = limit(expected, tolerance, abs_tolerance)
    scored = [(abs(v - expected) / allowed if allowed else 0.0, name)
              for v, name in zip(candidates(value), TRANSFORMS) if abs(v - expected) <= allowed + 1e-12]
    return min(scored, key=lambda s: s[0], default=None)


def matches(expected, number, tolerance=0.01, compare_abs=False, abs_tolerance=None):
    return error(expected, number, tolerance, compare_abs, abs_tolerance) is not None


def grade_value(gold, result):
    found = [e for n in answer(result).get('key_numbers', [])
             if (e := error(gold.value, n, gold.tolerance, gold.compare_abs, gold.abs_tolerance)) is not None]
    best = min(found, key=lambda e: e[0], default=None)
    # match_transform（契约 6.4 v1.20）：判对时记录误差最小的那个匹配用的换算方式，判错为 null。
    return Scores(correct=best is not None, match_ratio=float(best is not None),
                  match_transform=best[1] if best else None)


def assign(items, numbers, tolerance, compare_abs, abs_tolerance=None):
    """一一匹配，先最大数量，再最小误差；平局优先不匹配及较小下标。

    零误差边可达到全部边的最大匹配数时，用可行性检查逐项选择。
    其他情况精确最小化二进制边误差之和；仅浮点求和近似平局可能区别于后缀递推。
    """
    options = [[(j, e[0]) for j, n in enumerate(numbers)
                if (e := error(item.value, n, tolerance, compare_abs, abs_tolerance)) is not None] for item in items]
    zero = [[j for j, cost in row if cost == 0.0] for row in options]

    def cardinality(edges, start=0, used=0, target=None):
        """增广路只判断可行数量，不参与误差或平局选择。"""
        owners = {}
        for item in range(start, len(edges)):
            queue, seen, parents = [item], set(), {}
            found = None
            for left in queue:
                for right in edges[left]:
                    if used >> right & 1 or right in seen:
                        continue
                    seen.add(right)
                    parents[right] = left
                    if right not in owners:
                        found = right
                        break
                    queue.append(owners[right])
                if found is not None:
                    break
            if found is not None:
                previous = {left: right for right, left in owners.items()}
                while found is not None:
                    left = parents[found]
                    owners[found], found = left, previous.get(left)
            if target is not None and len(owners) >= target:
                return len(owners)
        return len(owners)

    maximum = cardinality([[j for j, _ in row] for row in options])
    if cardinality(zero, target=maximum) == maximum:
        chosen, used, remaining = [], 0, maximum
        for index, row in enumerate(zero):
            # None 排在所有下标之前；只接受仍能完成最大数量的分支。
            if cardinality(zero, index + 1, used, remaining) >= remaining:
                chosen.append(None)
                continue
            for j in row:
                if not used >> j & 1 and cardinality(zero, index + 1, used | 1 << j, remaining - 1) >= remaining - 1:
                    chosen.append(j)
                    used |= 1 << j
                    remaining -= 1
                    break
        return chosen

    # 逐次最短增广路：流量决定匹配数，费用只比较误差及确定性平局。
    # 浮点边误差转为同分母整数，精确保留其二进制值，不舍入答案。
    # 第二费用独立比较下标序列（None 为零），不与误差混合。
    from heapq import heappop, heappush

    ratios = [cost.as_integer_ratio() for row in options for _, cost in row]
    denominator = max((d for _, d in ratios), default=1)
    left_count, right_count = len(items), len(numbers)
    source, sink = left_count + right_count, left_count + right_count + 1
    graph = [[] for _ in range(sink + 1)]

    def edge(left, right, cost):
        forward = [right, len(graph[right]), 1, cost]
        reverse = [left, len(graph[left]), 0, (-cost[0], -cost[1])]
        graph[left].append(forward)
        graph[right].append(reverse)
        return forward

    weights = [(right_count + 1) ** (left_count - i - 1) for i in range(left_count)]
    candidates_by_item = []
    for i, row in enumerate(options):
        edge(source, i, (0, 0))
        references = []
        for j, cost in row:
            numerator, divisor = cost.as_integer_ratio()
            link = edge(i, left_count + j, (numerator * (denominator // divisor), (j + 1) * weights[i]))
            references.append((j, link))
        candidates_by_item.append(references)
    for j in range(right_count):
        edge(left_count + j, sink, (0, 0))

    potentials = [(0, 0)] * len(graph)
    for _ in range(maximum):
        distances, previous = [None] * len(graph), [None] * len(graph)
        distances[source] = (0, 0)
        queue = [(0, 0, source)]
        while queue:
            primary, tie, node = heappop(queue)
            distance = (primary, tie)
            if distances[node] != distance:
                continue
            for index, link in enumerate(graph[node]):
                target, _, capacity, cost = link
                if not capacity:
                    continue
                candidate = (primary + cost[0] + potentials[node][0] - potentials[target][0],
                             tie + cost[1] + potentials[node][1] - potentials[target][1])
                if distances[target] is None or candidate < distances[target]:
                    distances[target] = candidate
                    previous[target] = (node, index)
                    heappush(queue, (*candidate, target))
        if distances[sink] is None:
            raise RuntimeError('最大匹配数与增广路径不一致')
        for node, distance in enumerate(distances):
            if distance is not None:
                potentials[node] = (potentials[node][0] + distance[0], potentials[node][1] + distance[1])
        node = sink
        while node != source:
            parent, index = previous[node]
            link = graph[parent][index]
            link[2] = 0
            graph[node][link[1]][2] = 1
            node = parent
    return [next((j for j, link in row if not link[2]), None) for row in candidates_by_item]


def grade_values(g, result):
    chosen = assign(g.items, answer(result).get('key_numbers', []), g.tolerance, g.compare_abs, g.abs_tolerance)
    numbers = answer(result).get('key_numbers', [])
    matched = sum(j is not None for j in chosen)
    ok = matched == len(g.items)
    # 各 item 都用原值匹配记 none，否则记第一个用到的换算方式（实际中不会同时出现 x100 与 div100）。
    used = [error(i.value, numbers[j], g.tolerance, g.compare_abs, g.abs_tolerance)[1] for i, j in zip(g.items, chosen) if j is not None]
    transform = next((t for t in used if t != 'none'), 'none') if ok else None
    return Scores(correct=ok, match_ratio=matched / len(g.items), match_transform=transform)


def find(text, label):
    """在已 casefold 的结论中定位首次满足名称边界的匹配，保留原文位置。"""
    pattern = re.escape(label)
    if re.search('[a-z]', label):
        pattern = rf'(?<![a-z0-9]){pattern}(?![a-z0-9])'
    elif label == '其他':
        # 仅限制常见泛指搭配，保留“第二名是其他”等自然表述。
        pattern += r'(?!\s*(?:类型|品牌|类别|车型|卖家|卖方|车辆))'
    else:
        if label == '11+':
            pattern = r'(?:11\+|11\s*年(?:及)?以上)'
        if label and label[0].isdigit():
            pattern = rf'(?<![\d.\-–]){pattern}'
        if label and label[-1].isdigit():
            pattern += r'(?![\d.%％])'
        if re.fullmatch(r'\d+[-–]\d+', label):
            # ISO 日期左侧的连字符已由数字边界处理。
            pattern = rf'(?<!年){pattern}(?!\s*(?:[月日]|[-–]\d))'
    found = re.search(pattern, text)
    return found.start() if found else -1


def grade_ranked_list(gold, result):
    text = answer(result).get('conclusion', '').casefold()
    positions = []
    for item in gold.items:
        hits = [find(text, label.casefold()) for label in [item.label, *item.aliases] if label]
        positions.append(min((p for p in hits if p >= 0), default=-1))
    ok = bool(positions) and all(p >= 0 for p in positions)
    if gold.ordered:
        ok = ok and all(a < b for a, b in zip(positions, positions[1:]))
    return Scores(correct=ok)


PART_GRADERS = {'value': grade_value, 'values': grade_values, 'ranked_list': grade_ranked_list}


def grade_composite(gold, result):
    """v1.19：所有 part 都正确才算正确；match_ratio 为各 part 的平均（ranked_list 按对错记 1 / 0）。"""
    parts = [PART_GRADERS[part.type](part, result) for part in gold.parts]
    ratios = [p.match_ratio if p.match_ratio is not None else float(p.correct) for p in parts]
    ok = all(p.correct for p in parts)
    # 判对时记录各 part 的匹配方式（ranked_list 为 null）；判错时整体为 null。
    return Scores(correct=ok, match_ratio=sum(ratios) / len(ratios),
                  match_transform=[p.match_transform for p in parts] if ok else None)


def grade_clarify(task, result):
    request = result.state.get('clarification') or {}
    return Scores(correct=task.expect_clarify and result.status == 'clarification_needed'
                  and request.get('ambiguity_type') in task.gold.acceptable_types)


JUDGE_ATTEMPTS = 3   # 首次 + 重试 2 次（契约 6.4 v1.18）


def grade_rubric(task, result, llm, judge_model):
    from evals.judge import judge
    from evals.judge_audit import current_audit
    audit = current_audit.get()
    if llm is None or not judge_model:
        raise ValueError('rubric 需要显式指定 Judge')
    for attempt in range(JUDGE_ATTEMPTS):
        if audit is not None:
            audit.begin()
        try:
            rubric = judge(task, result, llm, judge_model)
            if audit is not None:
                audit.write(event='validated')
            return Scores(correct=rubric.passed, rubric=rubric)
        except Exception as exc:
            if audit is not None:
                audit.failed(exc)
            reason = f'{type(exc).__name__}: {exc}'[:500]
    # 仍失败：不伪造分数；correct 为 null，保留 agent 原本的 status（由调用方保持不变）。
    return Scores(correct=None, rubric=JudgeError(judge_error=f'重试 {JUDGE_ATTEMPTS - 1} 次后仍失败：{reason}',
                                                 judge_model=judge_model))


def grade(task, result, llm=None, judge_model=None):
    if task.gold.type == 'clarify':
        return grade_clarify(task, result)
    if result.status != 'answered':
        return Scores(correct=False)
    if task.gold.type == 'rubric':
        return grade_rubric(task, result, llm, judge_model)
    return {**PART_GRADERS, 'composite': grade_composite}[task.gold.type](task.gold, result)
