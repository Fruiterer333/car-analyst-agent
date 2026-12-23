"""车辆拍卖领域多表评测记录。"""
from pydantic import Field

from agent.models_v2 import KeyNumberV2
from evals.schema import Final, RunRecord


class FinalV2(Final):
    key_numbers: list[KeyNumberV2] = Field(default_factory=list)


class RunRecordV2(RunRecord):
    final: FinalV2
