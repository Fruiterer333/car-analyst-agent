"""车辆拍卖领域多表语义文件的严格加载器。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError
import yaml

from dataset.v2_assembler import Assembler

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Dataset(StrictModel):
    name: Literal["v2"]
    label: Text
    db_tables_allowed: list[Text]
    data_background: Text
    execute_entry: Text
    time_anchor_text: Text
    schema_header: Text
    conventions: list[Text]
    gold_time_column: Text


class Table(StrictModel):
    name: Text
    label: Text
    grain: Text
    primary_key: list[Text]
    alias: Text
    notes: Text


class Relationship(StrictModel):
    name: Text
    left: Text
    right: Text
    cardinality: Literal["many_to_one", "one_to_one"]
    join: Literal["inner", "left"]
    condition: Text | None = None
    fanout_warning: Text | None = None


class Definition(StrictModel):
    name: Text
    label: Text
    synonyms: list[Text]
    notes: Text


class TimeField(Definition):
    column: Text


class Metric(Definition):
    base_table: Text
    sql: Text
    filters: list[Text]
    time_field: Text
    join_path: list[Text]
    unit: Text
    default_time_range: Text
    requires_group_by: bool


class Dimension(Definition):
    column: Text
    table: Text
    join_path: list[Text]


class TimeRange(StrictModel):
    name: Text
    label: Text
    definition: Text


class Metrics(StrictModel):
    tables: list[Table]
    relationships: list[Relationship]
    time_fields: list[TimeField]
    metrics: list[Metric]
    dimensions: list[Dimension]
    time_ranges: list[TimeRange]


class Column(StrictModel):
    name: Text
    description: Text


class ColumnTable(StrictModel):
    name: Text
    columns: list[Column]


class Columns(StrictModel):
    tables: list[ColumnTable]


@dataclass(frozen=True)
class SemanticLayer:
    dataset: Dataset
    metrics: Metrics
    columns: Columns

    def assembler(self, meta=None, *, connection=None):
        assembly = Assembler(self.dataset.model_dump(exclude_none=True),
                             self.metrics.model_dump(exclude_none=True),
                             self.columns.model_dump(exclude_none=True), meta=meta)
        return assembly.bind_dimension_types(connection) if connection is not None else assembly


def validate_layer(dataset, metrics, columns):
    try:
        layer = SemanticLayer(Dataset.model_validate(dataset), Metrics.model_validate(metrics),
                              Columns.model_validate(columns))
        layer.assembler()
        return layer
    except (ValidationError, KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError(f"语义层校验失败：{exc}") from exc


class UniqueKeyLoader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node, deep=False):
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise ValueError(f"YAML 字段重复：{key}")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def load_layer(directory=None):
    directory = Path(directory) if directory is not None else Path(__file__).resolve().parents[1] / "semantic_v2"
    try:
        documents = [yaml.load((directory / name).read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
                     for name in ("dataset.yaml", "metrics.yaml", "columns.yaml")]
    except (OSError, yaml.YAMLError, TypeError, ValueError) as exc:
        raise ValueError(f"语义层加载失败：{exc}") from exc
    return validate_layer(*documents)
