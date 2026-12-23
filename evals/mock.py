"""车辆拍卖领域批量评测的离线脚本模型。"""
import json
import re

from agent.llm import LLMReply, Usage
from agent.models import ClarifyDecision, Plan


class MockLLM:
    usage = Usage(input_tokens=24, output_tokens=12, cache_hit_tokens=8)

    def __init__(self, task, read_result=None):
        self.expect_clarify = task.expect_clarify
        self.read_result = read_result
        self.details = json.loads(task.notes or '{}')
        self.spec = self.details.get('compile', {'metric': 'deal_count'})
        self.sql, self.ref, self.rows = '', None, []

    def complete_json(self, system, user, schema):
        if schema.__name__ == 'JudgeReply':
            payload = json.loads(user)
            value = dict(criteria=[dict(id=item['id'], score=0, reason='离线演练评分', quotes=[])
                                   for item in payload['criteria']],
                         missing_mentions=payload['must_mention'], violations=[],
                         mention_evidence=[], global_violations=[])
        elif schema is ClarifyDecision:
            value = dict(needs_clarification=self.expect_clarify, request=None)
            if self.expect_clarify:
                value['request'] = dict(ambiguity_type='time_range',
                                       question='请明确分析口径。', options=['确认时间范围', '确认指标'])
        elif schema is Plan:
            value = dict(tasks=['编译指标并读取实际工具结果'], lookup_terms=[self.spec['metric']])
        else:
            dates = re.findall(r"DATE '([0-9-]+)'", self.sql)
            unit = self.details.get('unit', 'count')
            numbers = [dict(name=str(row.get('label', self.spec['metric'])), value=row['value'], unit=unit,
                            sample_size=30, result_ref=self.ref) for row in self.rows if row.get('value') is not None]
            value = dict(conclusion='离线演练；工具完整结果：' + '、'.join(n['name'] for n in numbers),
                         key_numbers=numbers, metrics_used=[self.spec['metric']], sql_used=[self.sql],
                         time_start=dates[0], time_end=dates[1])
        if schema.__name__ == 'JudgeReply':
            from evals.judge_audit import record_raw
            record_raw(value)
        return schema.model_validate(value), self.usage

    def chat_with_tools(self, messages, tools):
        replies = [json.loads(message['content']) for message in messages if message['role'] == 'tool']
        if not replies:
            calls = [dict(id='compile', name='compile_metric_sql', args=self.spec)]
        elif len(replies) == 1:
            self.sql = replies[0]['sql']
            if 'rank_limit' in self.details:
                self.sql += f" ORDER BY value DESC, label ASC NULLS LAST LIMIT {self.details['rank_limit']}"
            calls = [dict(id='query', name='run_sql', args=dict(sql=self.sql, max_rows=200))]
        else:
            self.ref = replies[-1]['result_ref']
            self.rows = self.read_result(self.ref)
            calls = []
        return LLMReply(content='离线演练', tool_calls=calls), self.usage
