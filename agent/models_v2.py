"""车辆拍卖领域多表分析的结构化回答。"""

from typing import Literal

from pydantic import Field

from agent.models import Answer, DraftAnswer, KeyNumber


class KeyNumberV2(KeyNumber):
    unit: Literal['count', 'USD', 'miles', 'score', 'score_5', 'years', 'ratio', 'other']


class DraftAnswerV2(DraftAnswer):
    key_numbers: list[KeyNumberV2] = Field(description='只放直接回答问题所需的数字，不放中间值或辅助统计')


class AnswerV2(Answer):
    key_numbers: list[KeyNumberV2] = Field(default_factory=list)
