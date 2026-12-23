"""构造小型上下文，完整工具结果不进入模型历史。"""
import json
from agent.followup import context_block


def truncate(text, limit=2000):
    marker = '\n[已截断]'
    return text if len(text) <= limit else text[:limit-len(marker)] + marker


def tool_summary(result, *, profile=None):
    if getattr(profile, 'name', profile) == 'v2':
        selected = {key: result[key] for key in ('guard_warnings', 'ok', 'error', 'sql', 'explain', 'warnings',
                    'unreachable', 'result_ref', 'row_count', 'columns', 'preview', 'stdout', 'result_preview',
                    'chart_path', 'warning', 'storage_capped', 'message') if key in result}
        if result.get('error') and not result['error'].get('retryable'):
            selected = {'retry_note': 'retryable=false，不应重复调用此失败操作', **selected}
        text = json.dumps(selected, ensure_ascii=False, default=str)
        if len(text) > 2000:
            for key in ('preview', 'stdout', 'result_preview', 'explain'):
                selected.pop(key, None)
            selected['message'] = '较长工具结果已省略部分内容'
            text = json.dumps(selected, ensure_ascii=False, default=str)
        return truncate(text)
    fields = ['result_ref', 'ok', 'error', 'row_count', 'columns', 'preview', 'stdout',
              'result_preview', 'chart_path', 'warning', 'storage_capped', 'message']
    selected = {key: result[key] for key in fields if key in result}
    if result.get('error') and not result['error'].get('retryable'):
        selected = {'retry_note': 'retryable=false，不应重复调用此失败操作', **selected}
    return truncate(json.dumps(selected, ensure_ascii=False, default=str))


def schema_summary(result):
    if result.get('ok') and 'tables' in result:
        return json.dumps({key: result[key] for key in ('tables', 'relationships', 'time_fields', 'conventions')},
                          ensure_ascii=False, default=str)
    if not result.get('ok'):
        return tool_summary(result)
    lines = []
    for c in result['columns']:
        line = f"{c['name']}（{c['type']}）：{c.get('description', '')}"
        if c.get('values'):
            # 类别列附上全部取值和中文名，例如 body_type 的 Sedan=轿车。
            line += '；取值：' + '、'.join(f'{k}={v}' for k, v in c['values'].items())
        lines.append(line)
    return '\n'.join(lines)


def question_text(state):
    text = state['question']
    if state.get('clarification_answer'):
        text += '\n用户补充说明：' + state['clarification_answer']
    block = context_block(state)
    return text + ('\n' + block if block else '')


def planning_context(state, schema, data_context):
    return json.dumps({'question': question_text(state), 'schema': schema,
                       'resolved_metrics': state['resolved_metrics'], 'data_context': data_context,
                       'plan': state['plan'], 'history': [s.summary for s in state['steps']]}, ensure_ascii=False)


def assistant_message(reply):
    message = {'role': 'assistant', 'content': reply.content}
    if reply.tool_calls:
        message['tool_calls'] = [{'id': c['id'], 'type': 'function', 'function': {
            'name': c['name'], 'arguments': json.dumps(c['args'], ensure_ascii=False)}} for c in reply.tool_calls]
    return message


def clarify_text(state):
    block = context_block(state)
    return state['question'] + ('\n' + block if block else '')


def metric_query(state):
    metric = (state.get('followup_context') or {}).get('metric')
    return state['question'] + (' ' + metric['label'] if metric else '')
