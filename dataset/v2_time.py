"""车辆拍卖领域指标时间口径。"""

import json

import pandas as pd


def bounds(name, meta, time_field):
    t = pd.Timestamp(meta["data_max_date"]).normalize()
    if name == "all":
        return (
            pd.Timestamp(
                json.loads(meta["time_fields"])[time_field]["min"]
            ).normalize(),
            t,
        )
    if name in ["last_30_days", "last_90_days"]:
        return t - pd.Timedelta(days=29 if name == "last_30_days" else 89), t
    quarter = t.to_period("Q")
    if name == "quarter_to_date":
        return quarter.start_time.normalize(), t
    if name == "last_quarter":
        if quarter.end_time.normalize() <= t:
            target = quarter
        else:
            target = quarter - 1
        return target.start_time.normalize(), target.end_time.normalize()
    raise ValueError("unsupported time range")
