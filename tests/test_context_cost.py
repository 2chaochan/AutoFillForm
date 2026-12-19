import json
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from openpyxl import Workbook
from openpyxl.worksheet.formula import ArrayFormula

from fill_agent.agent import FillAgent
from fill_agent.config import Settings
from fill_agent.context_compact import ContextCompactor
from fill_agent.model_view import scoped_schemas
from fill_agent.tools import TOOL_SCHEMAS
from fill_agent.workbook_reader import WorkbookReader


def workbook(value):
    book = Workbook()
    book.active["A1"] = value
    book.active["B1"] = ArrayFormula("B1:B2", "=A1:A2*2")
    data = BytesIO()
    book.save(data)
    return data.getvalue()


@pytest.mark.parametrize("cache", [True, False])
def test_snapshot_cache_isolation(cache):
    reader = WorkbookReader(cache=cache)
    one, two = reader.register(workbook(1)), reader.register(workbook(2))

    def value(key):
        return json.loads(reader.read(key, "Sheet", "A1:B1"))["values"][0]

    assert value(one) == [1, {"formula": "=A1:A2*2", "ref": "B1:B2"}]
    assert value(one) == value(one)
    assert reader.loads == (1 if cache else 3)
    assert reader.hits == (2 if cache else 0)
    assert value(two)[0] == 2 and value(one)[0] == 1
    reader.reset()
    assert not reader.snapshots and reader._book is None
    assert reader.register(workbook(3)) == one and value(one)[0] == 3


def test_large_range_hints_and_sparse_cache():
    reader = WorkbookReader()
    key = reader.register(workbook(1))
    assert "B3:K22" in reader.read(key, "Sheet", "B3:K99")
    assert "A3:GR3" in reader.read(key, "Sheet", "A3:XFD10")
    assert reader.loads == 0
    reader.read(key, "Sheet", "XFD1048500:XFD1048576")
    assert len(reader._book.active._cells) == 2


def history():
    messages = [dict(role="system", content="rules"), dict(role="user", content="current task")]
    for i in range(6):
        content = json.dumps(
            dict(sheet="S", region="A1:A10", merged=[], values=[["text" * 20]] * 10)
        )
        messages.extend(
            [
                dict(
                    role="assistant",
                    tool_calls=[dict(id=str(i), function=dict(name="read_range", arguments="{}"))],
                ),
                dict(role="tool", tool_call_id=str(i), content=content),
            ]
        )
    return messages


def test_read_budget_preserves_ids_errors_and_recent_data():
    messages = history()
    messages[5]["content"] = "错误: unknown sheet"
    original = deepcopy(messages)
    view = ContextCompactor(60, 30000, read_history_chars=30).compact(messages, None)
    assert messages == original and len(messages) == len(view)
    assert json.loads(view[3]["content"])["row_count"] == 10
    assert view[5] == original[5]
    for i in [9, 11, 13]:
        assert json.loads(view[i]["content"]) == json.loads(messages[i]["content"])
    for a, b in zip(view, messages):
        assert a.get("tool_call_id") == b.get("tool_call_id")
    assert ContextCompactor(60, 30000, read_history_chars=None).compact(messages, None) == messages


@pytest.mark.parametrize("reactive", [True, False])
def test_task_survives_compression_once(reactive):
    messages = history()
    compactor = ContextCompactor(5, 30000)
    compactor.task_index = 1
    llm = Mock()
    llm.chat.return_value = {"content": "summary", "total_tokens": 23}
    method = compactor.reactive_compact if reactive else compactor.compact
    result = method(messages, llm)
    assert result.count(messages[1]) == 1 and result[0] == messages[0]
    assert compactor.summary_tokens == (23 if reactive else 0)
    assert result[-1]["tool_call_id"] == result[-2]["tool_calls"][0]["id"]


def test_tool_scope_mixed_and_unavailable():
    paths = {Path("a.xlsx"): {}, Path("b.csv"): {}}
    assert scoped_schemas(TOOL_SCHEMAS, paths) == TOOL_SCHEMAS
    view = scoped_schemas(TOOL_SCHEMAS, {Path("out.xlsx"): {}}, {"task"})
    hidden = {s["function"]["name"] for s in TOOL_SCHEMAS if s not in view}
    assert hidden == {"task", "export_result", "export_merged"}


def test_summary_charged_before_retry(tmp_path, monkeypatch):
    llm = Mock()
    llm.chat.side_effect = [
        RuntimeError("context limit exceeded"),
        {"content": "summary", "total_tokens": 31},
    ]
    monkeypatch.setattr("fill_agent.agent.time.sleep", lambda _: None)
    settings = Settings(memory_dir=str(tmp_path / "mem"), max_task_tokens=30)
    agent = FillAgent(
        "test",
        "https://example.org",
        "test",
        str(tmp_path / "db"),
        2,
        "system",
        settings=settings,
        llm_client=llm,
    )
    agent.messages = history()
    agent.run("current task")
    assert agent.guard.tokens == 31 and llm.chat.call_count == 2


def test_cost_settings(monkeypatch):
    for name in ("SCOPE_WORKBOOK_TOOLS", "CACHE_WORKBOOK_READS", "COMPACT_READ_HISTORY"):
        monkeypatch.setenv("FILL_AGENT_" + name, "false")
    monkeypatch.setenv("FILL_AGENT_READ_HISTORY_CHARS", "0")
    monkeypatch.setenv("FILL_AGENT_API_KEY", "test")
    settings = Settings.from_env()
    assert not (
        settings.scope_workbook_tools
        or settings.cache_workbook_reads
        or settings.compact_read_history
    )
    with pytest.raises(ValueError, match="READ_HISTORY_CHARS"):
        settings.validate()


def test_per_run_tool_scope_and_transient_reminders(tmp_path, monkeypatch):
    llm = Mock()
    llm.chat.return_value = dict(content="done", finish_reason="stop", tool_calls=[])
    monkeypatch.setattr("fill_agent.agent.time.sleep", lambda _: None)
    settings = Settings(memory_dir=str(tmp_path / "mem"), max_export_repairs=0)
    agent = FillAgent(
        "test",
        "https://example.org",
        "test",
        str(tmp_path / "db"),
        2,
        "system",
        settings=settings,
        llm_client=llm,
    )
    agent._extract_memories = Mock()
    agent.run("fill", outputs={"out.xlsx": {}})
    messages, tools, _ = llm.chat.call_args.args
    assert "剩余" in messages[-1]["content"]
    assert not any("剩余" in m.get("content", "") for m in agent.messages)
    assert not any(t["function"]["name"] == "export_result" for t in tools)
    agent.run("another")
    assert any(t["function"]["name"] == "export_result" for t in llm.chat.call_args.args[1])
