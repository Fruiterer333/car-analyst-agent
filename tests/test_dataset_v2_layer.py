"""车辆拍卖领域语义层的严格输入校验。"""

import copy

import pytest

from dataset.v2_layer import load_layer, validate_layer
from test_v2_semantic import read_yaml


def test_load_existing_layer():
    layer = load_layer()
    assert len(layer.metrics.metrics) == 16 and len(layer.metrics.dimensions) == 15
    assert layer.assembler().path("inspections", "deals") is None


@pytest.mark.parametrize("kind", [
    "duplicate_metric", "duplicate_table", "duplicate_alias", "duplicate_column",
    "duplicate_dimension", "duplicate_relationship", "duplicate_time", "duplicate_range",
    "cross_definition_name", "global_synonym", "dataset_unknown", "metrics_unknown",
    "columns_unknown", "table_unknown", "relationship_unknown", "metric_unknown",
    "dimension_unknown", "time_unknown", "range_unknown", "column_unknown",
    "missing_endpoint", "missing_column", "disconnected_path", "unreachable_expression",
    "omitted_path", "unknown_time", "unknown_range", "reverse_edge", "strict_bool",
    "strict_string", "missing_dataset_field", "empty_description",
])
def test_invalid_layer(kind):
    dataset, metrics, columns = copy.deepcopy(read_yaml())
    if kind.startswith("duplicate_") and kind != "duplicate_alias":
        groups = {"metric": metrics["metrics"], "table": metrics["tables"],
                  "dimension": metrics["dimensions"], "relationship": metrics["relationships"],
                  "time": metrics["time_fields"], "range": metrics["time_ranges"],
                  "column": columns["tables"][0]["columns"]}
        values = groups[kind.removeprefix("duplicate_")]
        values.append(copy.deepcopy(values[0]))
    elif kind == "duplicate_alias":
        metrics["tables"][1]["alias"] = metrics["tables"][0]["alias"]
    elif kind == "cross_definition_name":
        metrics["dimensions"][0]["name"] = metrics["metrics"][0]["name"]
    elif kind == "global_synonym":
        metrics["time_fields"][0]["synonyms"].append(metrics["metrics"][0]["synonyms"][0])
    elif kind.endswith("_unknown"):
        targets = {"dataset": dataset, "metrics": metrics, "columns": columns,
                   "table": metrics["tables"][0], "relationship": metrics["relationships"][0],
                   "metric": metrics["metrics"][0], "dimension": metrics["dimensions"][0],
                   "time": metrics["time_fields"][0], "range": metrics["time_ranges"][0],
                   "column": columns["tables"][0]["columns"][0]}
        targets[kind.removesuffix("_unknown")]["unexpected"] = "value"
    elif kind == "missing_endpoint":
        metrics["relationships"][0]["right"] = "missing.id"
    elif kind == "missing_column":
        metrics["relationships"][0]["right"] = "auction_lots.missing"
    elif kind == "disconnected_path":
        metrics["dimensions"][0]["join_path"] = ["vehicle_make", "lot_region"]
    elif kind == "unreachable_expression":
        metrics["metrics"][-1]["sql"] = "AVG(d.hammer_price)"
    elif kind == "omitted_path":
        next(item for item in metrics["metrics"] if item["name"] == "avg_mmr")["join_path"] = []
    elif kind == "unknown_time":
        metrics["metrics"][0]["time_field"] = "missing"
    elif kind == "unknown_range":
        metrics["metrics"][0]["default_time_range"] = "missing"
    elif kind == "reverse_edge":
        metrics["relationships"][0]["cardinality"] = "one_to_many"
    elif kind == "strict_bool":
        metrics["metrics"][0]["requires_group_by"] = "false"
    elif kind == "strict_string":
        metrics["metrics"][0]["name"] = 123
    elif kind == "missing_dataset_field":
        del dataset["gold_time_column"]
    elif kind == "empty_description":
        columns["tables"][0]["columns"][0]["description"] = ""
    with pytest.raises(ValueError, match="语义层校验失败"):
        validate_layer(dataset, metrics, columns)


@pytest.mark.parametrize("text", ["name: v2\nname: v2\n", "name: [broken\n"])
def test_invalid_yaml(tmp_path, text):
    (tmp_path / "dataset.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="语义层加载失败"):
        load_layer(tmp_path)


def test_missing_files(tmp_path):
    with pytest.raises(ValueError, match="语义层加载失败"):
        load_layer(tmp_path)
