"""用 pydantic 校验统一语义层，不合法文件直接报错。"""
from pathlib import Path

from pydantic import BaseModel, ConfigDict, model_validator
import yaml


class Definition(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str
    label: str
    synonyms: list[str]
    notes: str


class Metric(Definition):
    sql: str
    unit: str
    default_time_range: str
    requires_group_by: bool = False


class Dimension(Definition):
    column: str


class TimeRange(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str
    label: str
    definition: str


class SemanticLayer(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    metrics: list[Metric]
    dimensions: list[Dimension]
    time_ranges: list[TimeRange]

    @model_validator(mode='after')
    def validate_references(self):
        definitions = [*self.metrics, *self.dimensions, *self.time_ranges]
        names = [item.name for item in definitions]
        if len(names) != len(set(names)):
            raise ValueError('name 不得重复')
        synonyms = [word.strip().casefold() for item in [*self.metrics, *self.dimensions] for word in item.synonyms]
        if any(not word for word in synonyms) or len(synonyms) != len(set(synonyms)):
            raise ValueError('同义词必须非空且全局不重复')
        ranges = {item.name for item in self.time_ranges}
        for metric in self.metrics:
            if metric.default_time_range not in ranges:
                raise ValueError(f'{metric.name} 引用了不存在的时间口径')
        return self


def load_semantic(path) -> SemanticLayer:
    with Path(path).open(encoding='utf-8') as handle:
        return SemanticLayer.model_validate(yaml.safe_load(handle))


class ColumnDoc(BaseModel):
    """sales_enriched 一列的说明（契约 3.5）；hidden 列不由 describe_schema 返回，但 SQL 仍可查询。"""
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str
    description: str
    values: dict[str, str] | None = None
    hidden: bool = False

    @model_validator(mode='after')
    def description_not_empty(self):
        if not self.description.strip():
            raise ValueError(f'{self.name} 的 description 不能为空')
        return self


class ColumnDocs(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    columns: list[ColumnDoc]

    @model_validator(mode='after')
    def unique_names(self):
        names = [c.name for c in self.columns]
        if len(names) != len(set(names)):
            raise ValueError('columns.yaml 中列名不得重复')
        return self


def load_columns(path) -> dict[str, ColumnDoc]:
    with Path(path).open(encoding='utf-8') as handle:
        return {c.name: c for c in ColumnDocs.model_validate(yaml.safe_load(handle)).columns}
