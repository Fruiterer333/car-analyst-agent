"""本机演示入口。Fake 模式使用只读销售库与真实工具。"""
import argparse
from datetime import date, timedelta
import json
import re
import time

from agent.llm import LLMReply, Usage
from agent.models import ClarifyDecision, Plan
from server.main import ROOT, create_app


class DemoLLM:
    """脚本仅分析成交量排名；用工具实际返回的 ref、列与数值生成后续回复。"""
    usage = Usage(input_tokens=24, output_tokens=12)

    def __init__(self, model):
        self.sql = ''
        self.rows = []
        self.ref = None

    def complete_json(self, system, user, schema):
        if '基表 deals' in system or getattr(self, 'multitable', False):
            self.multitable = True
            return self.complete_multitable(system, user, schema)
        if schema is ClarifyDecision:
            ambiguous = '最近' in user and not re.search(r'\d+\s*天', user)
            request = dict(ambiguity_type='time_range', question='你想查看多长时间内的成交量？',
                           options=['最近 90 天', '最近 30 天']) if ambiguous else None
            value = dict(needs_clarification=ambiguous, request=request)
        elif schema is Plan:
            context = json.loads(user)
            question = context['question']
            if '错误' in question or '失败' in question:
                raise ValueError('演示错误场景')
            days = re.findall(r'(\d+)\s*天', question)
            self.end = date(2015, 7, 21)
            self.start = self.end - timedelta(days=min(365, max(1, int(days[-1]) if days else 90)) - 1)
            self.sql = (f"SELECT model, COUNT(*) AS deals FROM sales_enriched "
                        f"WHERE sale_date BETWEEN '{self.start}' AND '{self.end}' AND model IS NOT NULL "
                        "GROUP BY model ORDER BY deals DESC, model LIMIT 5")
            value = dict(tasks=['按成交日期筛选样本', '统计成交量前五的车型', '绘制成交量对比图'], lookup_terms=['成交量'])
        else:
            top = self.rows[0]
            value = dict(conclusion=f"所选区间内，{top['model']} 的成交量最高，共 {top['deals']:,} 笔。",
                         key_numbers=[dict(name=r['model'], value=r['deals'], unit='count', sample_size=r['deals'],
                                           result_ref=self.ref) for r in self.rows],
                         metrics_used=self.metrics, time_start=self.start, time_end=self.end, sql_used=[self.sql])
        return schema.model_validate(value), self.usage

    def complete_multitable(self, system, user, schema):
        if schema is ClarifyDecision:
            value = dict(needs_clarification=False, request=None)
        elif schema is Plan:
            value = dict(tasks=['按指标编译查询并计算有效成交量'], lookup_terms=['deal_count'])
        else:
            value = dict(conclusion=f"有效成交量为 {self.rows[0]['value']} 笔。",
                         key_numbers=[dict(name='成交量', value=self.rows[0]['value'], unit='count',
                                           sample_size=self.rows[0]['value'], result_ref=self.ref)],
                         metrics_used=['deal_count'], time_start=self.start, time_end=self.end, sql_used=[self.sql])
        return schema.model_validate(value), self.usage

    def chat_with_tools(self, messages, tools):
        if any(item['function']['name'] == 'compile_metric_sql' for item in tools):
            self.multitable = True
            replies = [json.loads(m['content']) for m in messages if m['role'] == 'tool']
            calls = []
            if not replies:
                calls = [dict(id='compile', name='compile_metric_sql', args={'metric': 'deal_count'})]
            elif len(replies) == 1:
                self.sql = replies[0]['sql']
                dates = re.findall(r"DATE '([0-9-]+)'", self.sql)
                self.start, self.end = dates[0], dates[1]
                calls = [dict(id='query', name='run_sql', args={'sql': self.sql})]
            else:
                self.rows, self.ref = replies[-1]['preview'], replies[-1]['result_ref']
            return LLMReply(content='', tool_calls=calls), self.usage
        time.sleep(.25)  # 给工作台留出观察实时进度的窗口
        replies = [json.loads(m['content']) for m in messages if m['role'] == 'tool']
        self.metrics = ['deal_count'] if any(t['function']['name'] == 'metrics_lookup' for t in tools) else []
        calls = []
        if not replies:
            calls = [dict(id='sql', name='run_sql', args={'sql': self.sql})]
        elif len(replies) == 1:
            self.rows, self.ref = replies[0]['preview'], replies[0]['result_ref']
            spec = dict(type='bar', x='model', y='deals', series=None, title='成交量前五车型')
            calls = [dict(id='chart', name='make_chart', args=dict(result_ref=self.ref, chart_spec=spec))]
        return LLMReply(content='', tool_calls=calls), self.usage


def fake_app(root=ROOT):
    return create_app(root=root, llm_factory=DemoLLM, fake=True)


if __name__ == '__main__':
    import uvicorn
    parser = argparse.ArgumentParser()
    parser.add_argument('--fake', action='store_true')
    parser.add_argument('--port', type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run(fake_app() if args.fake else create_app(), host='127.0.0.1', port=args.port)
