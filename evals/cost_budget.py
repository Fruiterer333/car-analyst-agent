"""车辆拍卖领域批量评测的不计缓存费用账本。"""
import json
import math
from pathlib import Path
import threading


class CostLedger:
    def __init__(self, path, prices, limit=None):
        if limit is not None and (not math.isfinite(limit) or limit < 0):
            raise ValueError('费用上限必须是有限非负数')
        for model, price in prices.items():
            if price.get('price_currency') != 'CNY':
                raise ValueError(f'{model} 必须提供人民币价格')
            for key in ('price_per_1m_input_tokens', 'price_per_1m_output_tokens'):
                value = price.get(key)
                if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    raise ValueError(f'{model} 缺少有效价格：{key}')
        self.path, self.prices, self.limit = Path(path), prices, limit
        self.lock = threading.RLock()
        self.entries = {}
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding='utf-8'))
            if saved['prices'] != prices:
                raise ValueError('续跑价格与费用账本不一致')
            self.entries = saved['entries']

    def cost(self, usage, model):
        price = self.prices[model]
        return (usage['input'] * price['price_per_1m_input_tokens'] +
                usage['output'] * price['price_per_1m_output_tokens']) / 1_000_000

    def totals(self):
        with self.lock:
            totals = {role: dict(input=0, output=0, cache_hit=0, cost_cny=0.0) for role in ('agent', 'judge')}
            for entry in self.entries.values():
                for role, usage in entry.items():
                    for key in ('input', 'output', 'cache_hit'):
                        totals[role][key] += usage[key]
                    totals[role]['cost_cny'] += self.cost(usage, usage['model'])
            return dict(**totals, cost_cny=sum(row['cost_cny'] for row in totals.values()))

    def exhausted(self):
        return self.limit is not None and self.totals()['cost_cny'] >= self.limit

    def record(self, run_id, role, model, usage):
        data = usage.model_dump() if hasattr(usage, 'model_dump') else usage
        with self.lock:
            entry = self.entries.setdefault(run_id, {}).setdefault(
                role, dict(model=model, input=0, output=0, cache_hit=0))
            for destination, source in (('input', 'input_tokens'), ('output', 'output_tokens'), ('cache_hit', 'cache_hit_tokens')):
                entry[destination] += data.get(source, 0)
            self.save()

    def save(self):
        with self.lock:
            value = dict(prices=self.prices, entries=self.entries, totals=self.totals(),
                         max_cost_cny=self.limit, pricing='uncached')
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix('.pending')
            temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
            temporary.replace(self.path)


class MeteredLLM:
    def __init__(self, inner, ledger, run_id, role, model):
        self.inner, self.ledger, self.run_id, self.role, self.model = inner, ledger, run_id, role, model

    def set_timeout(self, seconds):
        if hasattr(self.inner, 'set_timeout'):
            self.inner.set_timeout(seconds)

    def call(self, method, *args):
        try:
            reply = getattr(self.inner, method)(*args)
        except Exception as exc:
            if getattr(exc, 'usage', None) is not None:
                self.ledger.record(self.run_id, self.role, self.model, exc.usage)
            raise
        self.ledger.record(self.run_id, self.role, self.model, reply[1])
        return reply

    def complete_json(self, *args):
        return self.call('complete_json', *args)

    def chat_with_tools(self, *args):
        return self.call('chat_with_tools', *args)
