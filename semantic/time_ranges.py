"""所有时间窗口使用数据库最大有效日期，区间包含两端。"""
from datetime import date, timedelta


def resolve_time_range(name: str, meta: dict) -> tuple[date, date]:
    start = date.fromisoformat(str(meta['data_min_date']))
    end = date.fromisoformat(str(meta['data_max_date']))
    if start > end:
        raise ValueError('data_min_date 晚于 data_max_date')
    quarter_start = date(end.year, ((end.month - 1) // 3) * 3 + 1, 1)
    next_quarter = date(end.year + 1, 1, 1) if quarter_start.month == 10 else date(end.year, quarter_start.month + 3, 1)
    quarter_end = next_quarter - timedelta(days=1)
    if name == 'all':
        return start, end
    if name in ('last_30_days', 'last_90_days'):
        days = 29 if name == 'last_30_days' else 89
        return end - timedelta(days=days), end
    if name == 'quarter_to_date':
        return quarter_start, end
    if name == 'last_quarter':
        if end == quarter_end:
            return quarter_start, end
        previous_end = quarter_start - timedelta(days=1)
        return date(previous_end.year, ((previous_end.month - 1) // 3) * 3 + 1, 1), previous_end
    raise ValueError(f'未知时间范围: {name}')
