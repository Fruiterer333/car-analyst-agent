"""v1.19 题目、评分和运行记录；草稿允许尚未计算参考数值。"""
import json
from pathlib import Path
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from agent.models import ClarifyRequest, KeyNumber


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Reference(Model):
    reference_sql: str | None = None
    reference_py: str | None = None


class ValueGold(Reference):
    type: Literal['value']
    value: float | None = None
    tolerance: float = Field(default=0.01, ge=0)
    abs_tolerance: float | None = Field(default=None, ge=0)   # v1.19：有值时改用绝对误差
    compare_abs: bool = False


class ValueItem(Model):
    label: str
    value: float | None = None


class ValuesGold(Reference):
    type: Literal['values']
    items: list[ValueItem] = Field(min_length=1)
    tolerance: float = Field(default=0.01, ge=0)
    abs_tolerance: float | None = Field(default=None, ge=0)
    compare_abs: bool = False


class RankedItem(Model):
    label: str
    aliases: list[str] = Field(default_factory=list)


class RankedGold(Reference):
    type: Literal['ranked_list']
    items: list[RankedItem] = Field(default_factory=list)
    ordered: bool


class ClarifyGold(Model):
    type: Literal['clarify']
    acceptable_types: list[Literal['time_range', 'metric_definition', 'object_scope', 'other']] = Field(min_length=1)


class Criterion(Model):
    id: str
    description: str
    weight: float = Field(gt=0)


class RubricGold(Model):
    type: Literal['rubric']
    criteria: list[Criterion] = Field(min_length=1)
    must_mention: list[str]
    must_not: list[str]

    @model_validator(mode='after')
    def unique_ids(self):
        if len({c.id for c in self.criteria}) != len(self.criteria):
            raise ValueError('criterion id 重复')
        return self


Part = Annotated[ValueGold | ValuesGold | RankedGold, Field(discriminator='type')]


class CompositeGold(Model):
    """v1.19：既要说出名称又要给出数值的题；每个 part 各自带参考 SQL，全部正确才算正确。"""
    type: Literal['composite']
    parts: list[Part] = Field(min_length=1)


Gold = Annotated[ValueGold | ValuesGold | RankedGold | ClarifyGold | RubricGold | CompositeGold, Field(discriminator='type')]


class Task(Model):
    task_id: str = Field(min_length=1)
    category: Literal['L1', 'L2', 'L3', 'AMB', 'SYN']
    question: str = Field(min_length=1)
    group_id: str | None
    expect_clarify: bool
    gold: Gold
    constraints: list[str]
    tags: list[str]
    source: Literal['m0', 'llm_assisted', 'manual']
    verified: bool
    notes: str

    @model_validator(mode='after')
    def validate_category(self):
        if (self.category == 'L3') != (self.gold.type == 'rubric'):
            raise ValueError('L3 必须且仅使用 rubric')
        for constraint in self.constraints:
            kind, separator, arg = constraint.partition(':')
            if not separator or not arg or kind not in ('must_call', 'must_not_call', 'must_use_metric', 'max_execute_calls'):
                raise ValueError(f'非法轨迹约束: {constraint}')
            if kind == 'max_execute_calls' and not arg.isdigit():
                raise ValueError('max_execute_calls 需要非负整数')
        if self.category == 'SYN' and not self.group_id:
            raise ValueError('SYN 需要 group_id')
        return self

    def ready(self):
        for gold in self.gold.parts if self.gold.type == 'composite' else [self.gold]:
            if gold.type == 'value' and gold.value is None:
                raise ValueError(f'{self.task_id}: 缺少 gold.value，请先 build_gold')
            if gold.type == 'values' and any(i.value is None for i in gold.items):
                raise ValueError(f'{self.task_id}: 缺少 gold.items.value')
            if gold.type == 'ranked_list' and not gold.items:
                raise ValueError(f'{self.task_id}: 排名为空')
        return self


class CriterionScore(Model):
    id: str
    score: Literal[0, 1, 2]
    reason: str


class MentionEvidence(Model):
    item: str
    mentioned: bool
    quotes: list[str]
    verified: bool | None = None


class CriterionEvidence(Model):
    id: str
    quotes: list[str]
    verified: bool | None = None


class CitationFailure(Model):
    scope: Literal['must_mention', 'criteria']
    item: str
    quote: str
    reason: Literal['missing_quote', 'not_found']


class GlobalViolation(Model):
    check: Literal['numeric_consistency', 'unsupported_facts']
    reason: str
    quotes: list[str]


class RubricScore(Model):
    score: float = Field(ge=0, le=1)
    passed: bool
    judge_model: str
    criteria: list[CriterionScore]
    score_ok: bool
    must_mention_ok: bool
    missing_mentions: list[str]
    must_not_ok: bool
    violations: list[str]
    mention_evidence: list[MentionEvidence] | None = None
    criterion_evidence: list[CriterionEvidence] | None = None
    citation_failures: list[CitationFailure] | None = None
    global_violations: list[GlobalViolation] | None = None
    global_ok: bool | None = None


class JudgeError(Model):
    """Judge 重试后仍无法得到合法输出（契约 6.4 v1.18）；此时 Scores.correct 为 null。"""
    judge_error: str
    judge_model: str


class Scores(Model):
    # correct 为 None 只用于 Judge 失败：不计入准确率分母。
    correct: bool | None
    match_ratio: float | None = None
    # v1.20：判对时的数值匹配方式；判错或非数值类型为 null；composite 为各 part 的列表。
    match_transform: Literal['none', 'x100', 'div100'] | list[Literal['none', 'x100', 'div100'] | None] | None = None
    rubric: RubricScore | JudgeError | None = None
    constraints: dict[str, bool] = Field(default_factory=dict)


class Final(Model):
    conclusion: str = ''
    key_numbers: list[KeyNumber] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


class Tokens(Model):
    input: int = Field(default=0, ge=0)
    output: int = Field(default=0, ge=0)
    cache_hit: int = Field(default=0, ge=0)
    total: int = Field(default=0, ge=0)


class StepsSummary(Model):
    prepare: int = 0
    execute: int = 0
    check: int = 0
    errors: int = 0


class RunConfig(Model):
    model: str
    semantic_layer: bool
    clarify: bool
    self_check: bool
    max_tool_calls: int | None = None


class RunRecord(Model):
    task_id: str
    run_id: str
    repeat: int = Field(ge=1)
    eval_run: str
    config_name: str
    config: RunConfig
    status: Literal['answered', 'clarification_needed', 'budget_exceeded', 'error']
    confidence: Literal['high', 'medium', 'low'] | None
    clarified: bool
    final: Final
    scores: Scores
    failure_type: Literal['理解错', '口径错', '取数错', '计算错', '工具调用错', '结论过度推断', '误澄清', '未完成'] | None
    failure_type_source: Literal['heuristic', 'human'] | None
    trace_id: str | None
    latency_s: float
    tokens: Tokens
    steps_summary: StepsSummary
    # 运行时 HEAD 的 commit（契约 6.4 v1.18）；旧记录没有这个字段时读为 None。
    git_commit: str | None = None
    error_category: Literal["network", "budget", "agent", "eval"] | None = None
    error_type: str | None = None
    lookup_terms_raw_count: int | None = Field(default=None, ge=1)
    clarification: ClarifyRequest | None = None


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]


def task_files(path):
    path = Path(path)
    return sorted(path.glob('*.jsonl')) if path.is_dir() else [path]


def load_tasks(path):
    tasks = [Task.model_validate(row) for file in task_files(path) for row in read_jsonl(file)]
    if len({t.task_id for t in tasks}) != len(tasks):
        raise ValueError('task_id 重复')
    return tasks
