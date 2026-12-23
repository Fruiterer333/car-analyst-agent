"""车辆拍卖领域默认数据集的字节快照。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid

import pytest

from agent import prompts
from agent.llm import FakeLLM
from agent.models import AgentConfig
from agent.run import run_agent
from test_agent import complete, plan, draft
from test_tools import config as tool_config
from tools.client import ToolClient
from tools.result_store import ResultStore
from tools.schemas import ALL_TOOLS, function_schemas

FIXTURES = Path(__file__).parent / "fixtures/v1_snapshot"


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def capture(tmp_path, monkeypatch, **options):
    monkeypatch.setattr(time, "perf_counter", lambda: 0.0)
    for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    original_save = ResultStore.save
    counter = iter(range(1, 100))

    def save(store, value):
        with monkeypatch.context() as local:
            local.setattr(uuid, "uuid4", lambda: uuid.UUID(int=next(counter) << 96))
            return original_save(store, value)

    monkeypatch.setattr(ResultStore, "save", save)
    sql = "SELECT AVG(selling_price) AS avg_price FROM sales_enriched"
    reply = dict(content="继续", tool_calls=[dict(id="call_1", name="run_sql", args={"sql": sql})])
    script = [complete(dict(needs_clarification=False, request=None)), plan(),
              ("chat_with_tools", reply, {"input_tokens": 4, "output_tokens": 1}),
              ("chat_with_tools", dict(content="证据已足够", tool_calls=[]), {"input_tokens": 4, "output_tokens": 1}),
              complete(draft(conclusion="平均成交价为 1450 美元。", key_numbers=[dict(
                  name="均价", value=1450, unit="USD", sample_size=30, result_ref="r_00000001")],
                  time_start="2015-01-01", time_end="2015-07-21", sql_used=[sql]).model_dump())]

    class RecordingLLM(FakeLLM):
        def __init__(self, script):
            super().__init__(script)
            self.requests = []
            self.responses = []

        def complete_json(self, system, user, schema):
            self.requests.append(dict(method="complete_json", messages=[
                dict(role="system", content=system), dict(role="user", content=user)], schema=schema.__name__))
            value, usage = super().complete_json(system, user, schema)
            self.responses.append(dict(method="complete_json", value=value.model_dump(mode="json")))
            return value, usage

        def chat_with_tools(self, messages, tools):
            self.requests.append(deepcopy(dict(method="chat_with_tools", messages=messages, tools=tools)))
            value, usage = super().chat_with_tools(messages, tools)
            self.responses.append(value.model_dump(mode="json"))
            return value, usage

    llm = RecordingLLM(script)
    with ToolClient(**tool_config.__wrapped__(tmp_path)) as client:
        result = run_agent("全部数据的平均成交价是多少？", AgentConfig(model="x"), client.call, llm,
                           tool_schemas=client.tool_schemas(), **options)
    assert result.status == "answered" and not llm.script
    return dict(requests=llm.requests, responses=llm.responses, result_json=result.model_dump_json())


def snapshots(tmp_path, monkeypatch):
    return {
        "schemas.json": function_schemas(ALL_TOOLS),
        "prompts.json": {name: hashlib.sha256(value.encode("utf-8")).hexdigest()
                         for name, value in vars(prompts).items() if name.isupper() and isinstance(value, str)},
        "config.json": AgentConfig(model="x").model_dump(),
        "flow.json": capture(tmp_path, monkeypatch),
    }


@pytest.mark.parametrize("name", ["schemas.json", "prompts.json", "config.json", "flow.json"])
def test_snapshot_bytes(name, tmp_path, monkeypatch):
    assert encoded(snapshots(tmp_path, monkeypatch)[name]) == (FIXTURES / name).read_bytes()


def test_explicit_profile_flow_bytes(tmp_path, monkeypatch):
    from dataset import V1_PROFILE

    assert encoded(capture(tmp_path, monkeypatch, profile=V1_PROFILE)) == (FIXTURES / "flow.json").read_bytes()


def test_default_and_explicit_tool_profile(tmp_path, monkeypatch):
    from dataset import V1_PROFILE

    settings = tool_config.__wrapped__(tmp_path)
    monkeypatch.setattr(time, "perf_counter", lambda: 0.0)
    with ToolClient(**settings) as default, ToolClient.for_profile(V1_PROFILE, **{**settings, "session_id": "explicit"}) as explicit:
        assert default.tool_schemas() == explicit.tool_schemas()
        for name, args in [("describe_schema", {}), ("metrics_lookup", {"query": "*"})]:
            assert encoded(default.call(name, args)) == encoded(explicit.call(name, args))
        assert default.profile is explicit.profile is V1_PROFILE


@pytest.mark.parametrize("module,args", [
    ("agent.run", ["均价？", "--model", "x", "--db", "missing.duckdb"]),
    ("tools.server", ["--db", "missing.duckdb", "--session", "unit"]),
])
def test_cli_rejects_unavailable_dataset(module, args):
    result = subprocess.run([sys.executable, "-m", module, *args, "--dataset", "v2"],
                            capture_output=True, text=True, encoding="utf-8")
    expected = "v2 库缺失"
    assert result.returncode == 2 and expected in result.stderr
    assert "python -m data.v2.generate" in result.stderr


@pytest.mark.parametrize("setting", [None, "v1", "v2", "unknown"])
def test_server_dataset_setting(tmp_path, monkeypatch, setting):
    from fastapi.testclient import TestClient
    from server.main import create_app
    from test_server import setup_root

    setup_root(tmp_path)
    if setting is None:
        monkeypatch.delenv("DATASET", raising=False)
    else:
        monkeypatch.setenv("DATASET", setting)
    app = create_app(root=tmp_path, fake=True)
    if setting in (None, "v1"):
        with TestClient(app):
            assert app.state.dataset_profile.name == "v1"
    elif setting == "v2":
        with pytest.raises(ValueError, match="v2 库缺失") as error:
            with TestClient(app):
                pass
        assert "python -m data.v2.generate" in str(error.value)
    else:
        with pytest.raises(ValueError, match="v2 尚未接入" if setting == "v2" else "不支持的数据集"):
            with TestClient(app):
                pass
