"""车辆拍卖领域确定性错误口径与离线自校验探针。"""

import json
import re
from types import SimpleNamespace

from agent.checks import metric_consistency_v2
from agent.models_v2 import DraftAnswerV2
from dataset.v2_guard import SQLGuard
from dataset.v2_layer import load_layer
from evals.build_gold import query
from evals.graders import grade


def mutation(task):
    """错误变换只由题目预先声明的陷阱类别决定。"""
    kind = next(tag.split(':', 1)[1] for tag in task.tags if tag.startswith('trap:'))
    sql = task.gold.reference_sql
    if kind == 'vin_fanout':
        sql = sql.replace('l.inspection_id = i.inspection_id', 'l.vin = LOWER(i.vin)')
    elif kind == 'missing_completed':
        sql = sql.replace("(d.status = 'completed') AND ", '')
    elif kind == 'wrong_time_field':
        sql = sql.replace('FROM deals d', 'FROM deals d JOIN auction_lots l ON d.lot_id = l.lot_id')
        sql = sql.replace('CAST(d.deal_date AS DATE)', 'CAST(l.auction_date AS DATE)')
    elif kind == 'legacy_score':
        sql = sql.replace("CASE WHEN i.grade_scale = '50pt' THEN i.condition_grade / 10 ELSE i.condition_grade END",
                          'i.condition_grade')
    elif kind == 'null_make':
        sql = sql.replace(' WHERE ', ' JOIN makes m ON v.make = m.make WHERE ', 1)
    elif kind == 'seller_deal_count':
        # 错把卖方维表的历史累计量当成当前期间成交量。
        spec = json.loads(task.notes)['compile']
        if spec.get('dimension') == 'seller_type':
            sql = 'SELECT se.seller_type AS label, SUM(se.deal_count) AS value FROM sellers se GROUP BY se.seller_type ORDER BY label'
        else:
            value = spec['filters']['seller_type'].replace("'", "''")
            sql = f"SELECT SUM(se.deal_count) AS value FROM sellers se WHERE se.seller_type = '{value}'"
    elif kind == 'cancel_denominator':
        sql = sql.replace(' WHERE ', " WHERE (d.status = 'completed') AND ", 1)
    else:
        raise ValueError(f'未知错误变换：{kind}')
    if sql == task.gold.reference_sql:
        raise ValueError(f'{task.task_id} 未发生预定变换')
    return kind, sql


def result_from_rows(task, rows):
    """使用公开回答字典调用现有评分器，不创建运行归档模型。"""
    details = json.loads(task.notes)
    grouped = task.gold.type in ('values', 'ranked_list')
    numbers = [dict(name=str(row[0]) if grouped else details['compile']['metric'],
                    value=float(row[1] if grouped else row[0]), unit=details['unit'])
               for row in rows if (row[1] if grouped else row[0]) is not None]
    return SimpleNamespace(status='answered', state={'answer': {
        'conclusion': '\n'.join(str(row[0]) for row in rows) if grouped else '已计算。',
        'key_numbers': numbers, 'caveats': []}})


def trap_report(tasks, database):
    guard = SQLGuard()
    output = []
    try:
        for task in tasks:
            if not any(tag.startswith('trap:') for tag in task.tags):
                continue
            kind, sql = mutation(task)
            rows = query(sql, database, dataset='v2')
            result = result_from_rows(task, rows)
            scores = grade(task, result)
            issues = guard.check(sql)
            output.append(dict(task_id=task.task_id, category=kind, question=task.question,
                               reference_sql=task.gold.reference_sql, mutant_sql=sql,
                               reference=task.gold.model_dump(), mutant_rows=rows,
                               scores=scores.model_dump(), exceeds_tolerance=scores.correct is False,
                               guard_issues=issues, requires_join_detection=kind == 'vin_fanout',
                               join_detected=any(i['rule'] in ('R2', 'R3') for i in issues)))
    finally:
        guard.close()
    return output


def self_check_report(assembly):
    sql = assembly.compile_query('deal_count', time_range='last_90_days')['sql']
    no_time = re.sub(r" AND \(CAST\(d\.deal_date AS DATE\) BETWEEN DATE '[^']+' AND DATE '[^']+'\)", '', sql)
    wrong_time = sql.replace('FROM deals d', 'FROM deals d JOIN auction_lots l ON d.lot_id = l.lot_id').replace('d.deal_date', 'l.auction_date')
    select_only = no_time.replace('COUNT(*) AS value', 'COUNT(*) AS value, MAX(d.deal_date) AS latest_date')
    result = []
    for name, altered in [('control', sql), ('missing_time_filter', no_time),
                          ('auction_time', wrong_time), ('time_only_in_select', select_only)]:
        draft = DraftAnswerV2(conclusion='已计算。', key_numbers=[], metrics_used=['deal_count'],
                              sql_used=[altered], time_start='2015-04-23', time_end='2015-07-21')
        issues = metric_consistency_v2(draft, [], load_layer())
        result.append(dict(name=name, sql=altered, rejected=any(i['severity'] == 'fail' for i in issues), issues=issues))
    return result
