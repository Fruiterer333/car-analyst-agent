"""仅预标已明确的失败类型，第一条规则优先；只标注答错的运行（契约 6.4 v1.18）。"""
def classify(task, result, scores):
    # 答对（True）与 Judge 失败（None）都不预标；答对但违反轨迹约束的情况由约束违反率单独统计。
    if scores.correct is not False:
        return None, None
    if not task.expect_clarify and result.status == 'clarification_needed':
        return '误澄清', 'heuristic'
    if result.status in ('budget_exceeded', 'error'):
        return '未完成', 'heuristic'
    if any(k.startswith('must_use_metric:') and not v for k, v in scores.constraints.items()):
        return '口径错', 'heuristic'
    if any(s['phase'] == 'execute' and not s['ok'] for s in result.state.get('steps', [])):
        return '工具调用错', 'heuristic'
    return None, None
