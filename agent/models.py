"""契约中的公共模型，以及节点的结构化输出模型。"""
from datetime import date
from typing import Literal, Optional, TypedDict, NotRequired

from pydantic import BaseModel, Field, PrivateAttr, TypeAdapter, model_validator


MIN_ATTEMPT_SECONDS = 1


class AgentConfig(BaseModel):
    model: str
    semantic_layer: bool = True
    clarify: bool = True
    self_check: bool = True
    max_tool_calls: int = Field(default=30, ge=0)
    max_llm_calls: int = Field(default=20, ge=0)
    max_seconds: int = Field(default=120, ge=0)
    max_retries_per_error: int = Field(default=2, ge=0)
    llm_timeout_s: float = Field(default=60, gt=0)   # 单次 LLM 请求超时，实际取 min(它, 剩余时间预算)
    llm_max_retries: int = Field(default=1, ge=0)    # 传给 ChatOpenAI 的 max_retries


class ClarifyRequest(BaseModel):
    ambiguity_type: Literal['time_range', 'metric_definition', 'object_scope', 'other']
    question: str
    options: list[str] = Field(min_length=2, max_length=4)


class StepResult(BaseModel):
    phase: Literal['prepare', 'execute', 'check']
    index: int
    tool: str
    args: dict
    ok: bool
    error_type: Optional[str]
    result_ref: Optional[str]
    summary: str = Field(max_length=2000)
    elapsed_s: float


class CheckResult(BaseModel):
    passed: bool
    issues: list[dict]
    action: Literal['pass', 'retry', 'low_confidence']


class KeyNumber(BaseModel):
    """直接回答问题所需的一个数字；不放中间值或辅助统计（契约 5.4 草稿数字规则）。"""
    name: str
    value: float = Field(allow_inf_nan=False,
                         description='数值；unit 为 ratio 时一律填 0–1 之间的小数（25.99% 填 0.2599，溢价率 2% 填 0.02）')
    unit: Literal['count', 'USD', 'miles', 'score', 'years', 'ratio', 'other']
    sample_size: Optional[int]
    result_ref: Optional[str]


class Answer(BaseModel):
    key_numbers: list[KeyNumber] = Field(default_factory=list)
    conclusion: str
    evidence: list[dict]
    confidence: Literal['high', 'medium', 'low']
    caveats: list[str]
    time_range_used: Optional[str]
    metrics_used: list[str]


class Budget(BaseModel):
    tool_calls: int = 0
    llm_calls: int = 0
    tokens: int = 0
    elapsed_s: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_hit_tokens: int = 0




class AgentResult(BaseModel):
    status: Literal['answered', 'clarification_needed', 'budget_exceeded', 'error']
    state: dict
    latency_s: float
    tokens: int
    trace_id: Optional[str] = None   # 开启 Langfuse 时为该次运行的 trace id（契约 5.3，v1.11）


class DraftAnswer(BaseModel):
    conclusion: str
    key_numbers: list[KeyNumber] = Field(description='只放直接回答问题所需的数字，不放中间值或辅助统计')
    time_start: Optional[date]
    time_end: Optional[date]
    metrics_used: list[str]
    sql_used: list[str]


class ClarifyDecision(BaseModel):
    needs_clarification: bool
    request: Optional[ClarifyRequest]

    @model_validator(mode='after')
    def request_matches_decision(self):
        if self.needs_clarification != (self.request is not None):
            raise ValueError('需要澄清时必须提供 request，否则 request 必须为空')
        return self


class Plan(BaseModel):
    tasks: list[str] = Field(min_length=1, max_length=6)
    lookup_terms: list[str] = Field(min_length=1, max_length=4)  # 发给模型的约束保持不变
    _lookup_terms_raw_count: int | None = PrivateAttr(default=None)

    @model_validator(mode='wrap')
    @classmethod
    def truncate_lookup_terms(cls, data, handler):
        # complete_json 由 LangChain 先校验 Plan，必须在此容错，不能等到 graph 收到结果。
        if isinstance(data, cls):
            return handler(data)  # 适配器再次 model_validate 时保留原始数量
        terms = data.get('lookup_terms') if isinstance(data, dict) else None
        if isinstance(terms, (list, tuple)) and len(terms) > 4:
            # 只放宽长度；被截掉的项也必须符合原有字符串类型规则，不修改输入对象。
            terms = TypeAdapter(list[str]).validate_python(terms)
            data = {**data, 'lookup_terms': terms[:4]}
        plan = handler(data)
        plan._lookup_terms_raw_count = len(terms) if isinstance(terms, (list, tuple)) else len(plan.lookup_terms)
        return plan

    @property
    def lookup_terms_raw_count(self) -> int | None:
        return self._lookup_terms_raw_count


class AgentState(TypedDict):
    followup_context: NotRequired[dict]
    followup: NotRequired[dict]
    followup_time_disabled: NotRequired[bool]
    question: str
    clarification_answer: Optional[str]
    clarification: Optional[ClarifyRequest]
    resolved_metrics: list[dict]
    plan: list[str]
    steps: list[StepResult]
    check: Optional[CheckResult]
    answer: Optional[Answer]
    budget: Budget

    draft: Optional[DraftAnswer]
    data_context: dict
    schema_text: str
    messages: list[dict]
    status: str
    stop_reason: Optional[str]
    check_retries: int
    last_failed_tool: Optional[str]
    consecutive_errors: int
    visited_nodes: list[str]
    lookup_terms_raw_count: Optional[int]
