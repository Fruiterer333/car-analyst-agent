"""会话内结果引用：表存 Parquet，标量及字典存 JSON。"""
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import re
import uuid

import numpy as np
import pandas as pd

from tools.errors import ToolError


def json_safe(value):
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    # DuckDB 的 LIST 列在 pandas 中是 numpy 数组，逐项转换，不能交给 pd.isna 判断。
    if isinstance(value, (list, tuple, np.ndarray)):
        return [json_safe(v) for v in value]
    if isinstance(value, np.generic):
        return json_safe(value.item())
    if value is None or value is pd.NaT or value is pd.NA:
        return None
    if isinstance(value, float):
        return value if np.isfinite(value) else None
    if isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, (date, datetime)):
        return value.strftime('%Y-%m-%d')
    if isinstance(value, Decimal):
        return float(value)
    # INTERVAL、UUID、BLOB 等没有 JSON 对应类型，转成文本，保证预览和日志都能序列化。
    return str(value)


def as_frame(value):
    if isinstance(value, pd.DataFrame):
        return value
    if isinstance(value, dict):
        try:
            return pd.DataFrame(value)
        except ValueError:
            return pd.DataFrame([value])
    return pd.DataFrame({'value': [value]})


def preview(value, max_rows=50):
    return json_safe(as_frame(value).head(max_rows).to_dict(orient='records'))


class ResultStore:
    def __init__(self, session_id, runs_dir='runs'):
        if not isinstance(session_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', session_id):
            raise ValueError('session_id 只能包含字母、数字、下划线和连字符')
        self.directory = Path(runs_dir).resolve() / session_id
        self.results = self.directory / 'results'
        self.charts = self.directory / 'charts'
        self.results.mkdir(parents=True, exist_ok=True)
        self.charts.mkdir(parents=True, exist_ok=True)

    def save(self, value):
        while True:
            ref = 'r_' + uuid.uuid4().hex[:8]
            if not any((self.results / (ref + suffix)).exists() for suffix in ['.parquet', '.json']):
                break
        if isinstance(value, pd.DataFrame):
            value.to_parquet(self.results / f'{ref}.parquet', index=False)
        else:
            (self.results / f'{ref}.json').write_text(json.dumps(json_safe(value), ensure_ascii=False, allow_nan=False), encoding='utf-8')
        return ref

    def read(self, ref):
        if not isinstance(ref, str) or not re.fullmatch(r'r_[0-9a-f]{8}', ref):
            raise ToolError('not_found', '不存在的 result_ref')
        path = self.results / f'{ref}.parquet'
        if path.exists():
            return pd.read_parquet(path)
        path = self.results / f'{ref}.json'
        if path.exists():
            return json.loads(path.read_text(encoding='utf-8'))
        raise ToolError('not_found', f'不存在的 result_ref: {ref}')
