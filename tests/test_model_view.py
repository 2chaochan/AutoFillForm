"""Regression checks for main-loop request pacing and the model's tool view."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fill_agent.agent import FillAgent
from fill_agent.config import Settings
from fill_agent.model_view import compact_schemas
from fill_agent.tools import TOOL_SCHEMAS


def without_docs(node):
    if isinstance(node, list):
        return [without_docs(item) for item in node]
    if isinstance(node, dict):
        return {
            k: without_docs(v)
            for k, v in node.items()
            if k != "description" or not isinstance(v, str)
        }
    return node


def test_model_view_retains_contract_and_custom_tools():
    extension = {"function": {"name": "custom", "description": "keep", "parameters": {}}}
    original = deepcopy(TOOL_SCHEMAS)
    schemas = [*TOOL_SCHEMAS, extension]
    view = compact_schemas(schemas)
    assert without_docs(view) == without_docs(schemas)
    assert view[-1] == extension
    assert len(str(view)) < len(str(schemas))
    view[0]["function"]["parameters"]["required"].clear()
    assert TOOL_SCHEMAS == original


@pytest.mark.parametrize(
    "value, enabled", [("TRUE", True), ("0", False), ("1", True), ("false", False)]
)
def test_switches(monkeypatch, value, enabled):
    monkeypatch.setenv("FILL_AGENT_PACE_REQUESTS", value)
    monkeypatch.setenv("FILL_AGENT_COMPACT_TOOL_SCHEMAS", value)
    settings = Settings.from_env()
    assert settings.pace_requests is enabled
    assert settings.compact_tool_schemas is enabled


def test_invalid_switch(monkeypatch):
    monkeypatch.setenv("FILL_AGENT_PACE_REQUESTS", "maybe")
    with pytest.raises(ValueError, match="PACE_REQUESTS"):
        Settings.from_env()


@pytest.mark.parametrize("pace", [True, False])
@pytest.mark.parametrize("compact", [True, False])
def test_loop_modes(tmp_path, monkeypatch, pace, compact):
    elapsed = 0.0
    pauses = []

    def sleep(seconds):
        nonlocal elapsed
        pauses.append(seconds)
        elapsed += seconds

    monkeypatch.setattr(
        "fill_agent.agent.time", SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep)
    )
    llm = Mock()
    llm.chat.return_value = {"finish_reason": "stop", "tool_calls": [], "content": "ok"}
    agent = FillAgent(
        "test",
        "https://example.org",
        "test",
        str(tmp_path / "db"),
        2,
        "system",
        llm_client=llm,
        settings=Settings(
            memory_dir=str(tmp_path / "memory"), pace_requests=pace, compact_tool_schemas=compact
        ),
    )
    monkeypatch.setattr(agent, "_extract_memories", lambda: None)
    agent.run("hello")
    assert pauses == ([] if pace else [1])
    assert llm.chat.call_args.args[1] == (
        compact_schemas(TOOL_SCHEMAS) if compact else TOOL_SCHEMAS
    )
    elapsed += 0.25
    agent.run("again")
    elapsed += 1.5
    agent.run("last")
    assert pauses == ([0.75] if pace else [1, 1, 1])
