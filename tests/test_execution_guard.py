import json

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.cell.rich_text import CellRichText

from fill_agent.config import Settings
from fill_agent.execution_guard import ExecutionGuard
from fill_agent.tools import ToolManager
from fill_agent.verification import Delivery


def test_read_cycle_and_invalidation():
    guard = ExecutionGuard(Settings())
    for key in "ABABA":
        assert guard.check("read_range", {"region": key}) is None
    assert guard.check("read_range", {"region": "B"})
    for key in ("import_excel", "list_tables", "list_tables"):
        assert guard.check(key, {}) is None
    assert guard.check("list_tables", {})
    assert guard.alerts == ["loop", "loop"]


def test_reserve_and_limits():
    guard = ExecutionGuard(Settings(max_tool_calls=5))
    assert guard.reminder(2, []) is None
    assert guard.reminder(3, ["out.xlsx"])
    assert guard.check("execute_sql", {})
    assert guard.check("write_workbook", {}) is None
    guard.tokens = 400000
    assert guard.exhausted()
    assert guard.check("write_workbook", {})


@pytest.mark.parametrize("setting", ["max_tool_calls", "max_task_tokens", "max_task_seconds"])
def test_invalid_budget(setting):
    with pytest.raises(ValueError, match=setting.upper()):
        Settings(api_key="test", **{setting: 0}).validate()


@pytest.mark.parametrize(
    "op,expected",
    [
        ("sum", 3),
        ("count", 2),
        ("unique", None),
        ("required", None),
        ("equals", 1),
        ("formula", None),
    ],
)
def test_constraints_before_replace(tmp_path, op, expected):
    tools = ToolManager(str(tmp_path / "db"))
    inp = tmp_path / "src.xlsx"
    out = tmp_path / "out.xlsx"
    out.write_bytes(b"old")
    book = Workbook()
    book.active["A1"] = 1
    book.active["A2"] = 2
    book.active["B1"] = CellRichText([""])
    book.save(inp)
    tools.execute("import_excel", dict(file_path=str(inp)))
    check = dict(sheet="Sheet", region="A1" if op == "equals" else "A1:A2", op=op)
    if expected is not None:
        check["expected"] = expected
    tools.delivery = Delivery({str(out): {"checks": [check]}})

    def attempt(kind, value, region="A1"):
        return tools.execute(
            "write_workbook",
            dict(
                workbook_id="wb1",
                file_path=str(out),
                edits=[dict(sheet="Sheet", kind=kind, value=value, region=region)],
            ),
        )

    result = attempt("clear", "") if op in ("count", "required") else attempt("number", "2")
    assert json.loads(result)["error_code"] == "WORKBOOK_CONSTRAINT"
    assert out.read_bytes() == b"old" and tools.delivery.pending
    result = attempt("formula", "=B1", "A1:A2") if op == "formula" else attempt("number", "1")
    assert "wb2" in result and not tools.delivery.pending
    saved = load_workbook(out)
    assert saved.active["B1"].value == ""
    saved.close()


def test_wrong_format_and_missing(tmp_path):
    path = tmp_path / "out.xlsx"
    delivery = Delivery({str(path): {}})
    assert "WRONG_FORMAT" in delivery.publish(path, ["x"], [])
    assert "MISSING_OUTPUT" in delivery.before_stop()
    assert not path.exists()
    with pytest.raises(ValueError):
        Delivery({str(path): {"checks": [{"op": "unknown", "sheet": "Sheet", "region": "A1"}]}})


def test_read_only_replay_ablation():
    from dataclasses import replace

    calls = [("read_range", {"region": "A1"})] * 3 + [("execute_sql", {"sql": "SELECT 1"})]
    results = []
    for detect, reserve in [(False, False), (True, False), (False, True), (True, True)]:
        guard = ExecutionGuard(replace(Settings(), detect_loops=detect, reserve_delivery=reserve))
        for step, (name, args) in enumerate(calls):
            guard.reminder(6 - step, ["result.xlsx"])
            guard.check(name, args)
        assert not guard.check("write_workbook", {})
        results.append(guard.alerts)
    assert results == [[], ["loop"], ["reserved"], ["loop", "reserved"]]


def test_monotonic_deadline(monkeypatch):
    guard = ExecutionGuard(Settings(max_task_seconds=2))
    monkeypatch.setattr("fill_agent.execution_guard.time.monotonic", lambda: guard.start + 2)
    assert guard.check("write_workbook", {})
    assert guard.calls == 0
