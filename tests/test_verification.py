"""Delivery gates must preserve old files even when a model claims success."""

import csv
import json
import sqlite3
from unittest.mock import Mock

import pytest

from fill_agent.agent import FillAgent
from fill_agent.config import Settings
from fill_agent.tools import ToolManager
from fill_agent.verification import Delivery


@pytest.mark.parametrize(
    "contract",
    [
        {"x": {"columns": []}},
        {"x": {"columns": ["id", "ID"]}},
        {"x": {"columns": [2]}},
        {"x": {"row_count": True}},
        {"x": {"row_count": -1}},
        {"x": {"unexpected": 1}},
        {"x": []},
        {"": {}},
        ["x"],
    ],
)
def test_invalid_contract(contract):
    with pytest.raises(ValueError):
        Delivery(contract)


@pytest.mark.parametrize(
    "header, rows, code",
    [
        (["id", " ID "], [], "DUPLICATE_COLUMN"),
        (["  "], [], "EMPTY_COLUMN"),
        (["name", "id"], [], "HEADER_MISMATCH"),
        (["id", "name"], [["1"]], "ROW_WIDTH"),
        (["id", "name"], [], "ROW_COUNT"),
    ],
)
def test_invalid_candidate_preserves_target(tmp_path, header, rows, code):
    target = tmp_path / "target.csv"
    target.write_bytes(b"original")
    d = Delivery({str(target): {"columns": ["id", "name"], "row_count": 1}})
    err = json.loads(d.publish(target, header, rows))
    assert err["error_code"] == code and err["retryable"]
    assert target.read_bytes() == b"original" and not list(tmp_path.glob("*.tmp"))
    assert d.pending == {target}


def test_atomic_replace_failure(tmp_path, monkeypatch):
    target = tmp_path / "target.csv"
    target.write_bytes(b"original")
    monkeypatch.setattr("fill_agent.verification.os.replace", Mock(side_effect=PermissionError))
    d = Delivery()
    assert json.loads(d.publish(target, ["id"], []))["error_code"] == "CSV_IO"
    assert target.read_bytes() == b"original" and not list(tmp_path.glob("*.tmp"))


def test_multiple_outputs_and_unexpected_target(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    d = Delivery({str(a): {"row_count": 0}, str(b): {"row_count": 1}})
    other = tmp_path / "other.csv"
    assert "UNEXPECTED_OUTPUT" in d.publish(other, ["id"], [])
    assert not other.exists()
    assert d.publish(a, ["id"], []) is None
    assert d.pending == {b}
    assert "MISSING_OUTPUT" in d.before_stop()
    assert d.publish(b, ["id"], [['a,b\n"c"']]) is None
    assert d.before_stop() is None
    with b.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [["id"], ['a,b\n"c"']]


@pytest.mark.parametrize(
    "fields,queries,code",
    [
        (["竞赛名称", "id"], ["SELECT 1 AS id"], "DUPLICATE_COLUMN"),
        (["id"], ["SELECT 1 AS id", "SELECT 2 AS other WHERE 0"], "MISSING_ALIAS"),
        (["id"], [], "EMPTY_SOURCES"),
        (["id"], ["SELECT 1 AS id, 2 AS id"], "DUPLICATE_COLUMN"),
        (["id"], ["SELECT nope FROM missing_table"], "EXPORT_QUERY"),
    ],
)
def test_merge_errors(tmp_path, fields, queries, code):
    db = tmp_path / "test.db"
    sqlite3.connect(db).close()
    tools = ToolManager(str(db))
    target = tmp_path / "out.csv"
    result = tools.execute(
        "export_merged",
        {
            "file_path": str(target),
            "output_fields": fields,
            "tables_queries": [{"table_name": "t", "sql": q} for q in queries],
        },
    )
    assert json.loads(result)["error_code"] == code
    assert not target.exists()


def response(*queries):
    return {
        "content": None if queries else "claimed success",
        "finish_reason": "stop",
        "tool_calls": [
            {
                "id": str(i),
                "type": "function",
                "function": {
                    "name": "export_result",
                    "arguments": json.dumps({"sql": sql, "file_path": "out.csv"}),
                },
            }
            for i, sql in enumerate(queries)
        ],
    }


@pytest.fixture
def make_loop(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("fill_agent.agent.time.sleep", lambda _: None)
    db = tmp_path / "data.db"
    sqlite3.connect(db).close()

    def create(replies, budget=2):
        llm = Mock()
        llm.chat.side_effect = replies
        agent = FillAgent(
            "test",
            "https://example.org",
            "test",
            str(db),
            6,
            "test",
            settings=Settings(memory_dir=str(tmp_path / "memory"), max_export_repairs=budget),
            llm_client=llm,
        )
        agent._extract_memories = Mock()
        agent.tools._todo_list = [{"status": "completed"}]
        return agent

    return create


def test_feedback_and_repair(make_loop, monkeypatch, tmp_path):
    approve = Mock(return_value="y")
    monkeypatch.setattr("builtins.input", approve)
    agent = make_loop([response("SELECT 1 AS wrong"), response("SELECT 1 AS id"), response()])
    agent.run("export", outputs={"out.csv": {"columns": ["id"]}})
    assert approve.call_count == 2
    result = agent.messages[3]
    assert (
        result["tool_call_id"] == "0"
        and json.loads(result["content"])["error_code"] == "HEADER_MISMATCH"
    )
    assert not agent.tools.delivery.pending
    assert (tmp_path / "out.csv").read_text("utf-8-sig").splitlines() == ["id", "1"]
    agent._extract_memories.assert_called_once()


def test_stop_cannot_claim_missing_file(make_loop, capsys):
    agent = make_loop([response(), response()], 1)
    agent.run("export", outputs={"out.csv": {}})
    assert agent.tools.delivery.stopped
    assert agent.tools.delivery.errors == ["MISSING_OUTPUT"] * 2
    assert "claimed success" not in capsys.readouterr().out
    agent._extract_memories.assert_not_called()


@pytest.mark.parametrize("cancel", [False, True])
def test_stop_fills_remaining_tool_ids(make_loop, monkeypatch, tmp_path, cancel):
    approve = Mock(return_value="n" if cancel else "y")
    monkeypatch.setattr("builtins.input", approve)
    agent = make_loop([response("SELECT 1 AS id, 2 AS id", "SELECT 1 AS id")], 0)
    agent.run("export")
    assert [m["tool_call_id"] for m in agent.messages if m["role"] == "tool"] == ["0", "1"]
    assert approve.call_count == 1 and agent.tools.delivery.stopped
    assert not (tmp_path / "out.csv").exists()
    agent._extract_memories.assert_not_called()


def test_subagent_shares_contract_and_budget(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    db = tmp_path / "db"
    sqlite3.connect(db).close()
    llm = Mock()
    llm.chat.return_value = response("SELECT 1 AS wrong")
    tools = ToolManager(str(db), llm_client=llm)
    tools.delivery = Delivery({"out.csv": {"columns": ["id"]}}, repairs=0)
    tools.execute("task", {"description": "export"})
    assert tools.delivery.errors == ["HEADER_MISMATCH"]
    assert tools.delivery.stopped and llm.chat.call_count == 1
    assert not (tmp_path / "out.csv").exists()


def test_cli_contract_only_applies_once(tmp_path, monkeypatch):
    from fill_agent.cli import main

    path = tmp_path / "contract.json"
    spec = {"out.csv": {"columns": ["id"]}}
    path.write_text(json.dumps(spec), encoding="utf8")
    monkeypatch.setattr("fill_agent.cli.load_dotenv", Mock())
    monkeypatch.setattr(
        Settings, "from_env", lambda: Settings(api_key="test", db_path=str(tmp_path / "db"))
    )
    factory = Mock()
    monkeypatch.setattr("fill_agent.agent.FillAgent", factory)
    monkeypatch.setattr("builtins.input", Mock(side_effect=["first", "next", "quit"]))
    main(["--outputs", str(path)])
    assert [c.kwargs["outputs"] for c in factory.return_value.run.call_args_list] == [spec, None]
