import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from benchmarks.verified import predict, score
from fill_agent.hooks import permission_hook
from fill_agent.tools import ToolManager


def edit(region="C2:C3", kind="formula", value="=A2+$B$1"):
    return dict(region=region, kind=kind, value=value, sheet="Sheet")


@pytest.fixture
def setup_book(tmp_path):
    path = tmp_path / "input.xlsx"
    book = Workbook()
    ws = book.active
    ws["B1"] = 4
    ws["A2"] = 2
    ws["A3"] = 5
    ws["C2"].font = Font(bold=True)
    ws.merge_cells("D5:E5")
    book.save(path)
    tools = ToolManager(str(tmp_path / "test.db"))
    assert "wb1" in tools.execute("import_excel", dict(file_path=str(path)))
    return tools, path, tmp_path / "out.xlsx"


def write(tools, path, edits):
    return tools.execute(
        "write_workbook", dict(workbook_id="wb1", file_path=str(path), edits=edits)
    )


def test_copy_and_translate(setup_book):
    tools, source, out = setup_book
    before = source.read_bytes()
    assert "wb2" in write(
        tools,
        out,
        [
            edit(),
            edit("B2", "text", "=A1"),
            edit("A5", "boolean", "false"),
            edit("B5", "number", "1.25"),
        ],
    )
    book = load_workbook(out)
    ws = book.active
    assert ws["C3"].value == "=A3+$B$1"
    assert ws["C2"].font.bold and ws["B2"].data_type == "s"
    assert ws["A5"].value is False and ws["B5"].value == 1.25
    assert ws["B1"].value == 4 and "D5:E5" in ws.merged_cells
    book.close()
    assert before == source.read_bytes()
    assert "wb3" in tools.execute(
        "write_workbook",
        dict(workbook_id="wb2", file_path=str(out), edits=[edit("C2", "clear", "")]),
    )
    book = load_workbook(out)
    assert book.active["C2"].value is None and book.active["C3"].value == "=A3+$B$1"
    book.close()


@pytest.mark.parametrize(
    "edits",
    [
        [],
        [edit("E5")],
        [edit(), edit()],
        [edit("XFE1")],
        [edit("B1:B50001")],
        [edit("A1", "number", "NaN")],
    ],
)
def test_preserve_old(setup_book, edits):
    tools, _, out = setup_book
    out.write_bytes(b"previous")
    assert json.loads(write(tools, out, edits))["error_code"] == "WORKBOOK_WRITE"
    assert out.read_bytes() == b"previous"


def test_refuse_source(setup_book, monkeypatch):
    tools, source, _ = setup_book
    before = source.read_bytes()
    assert "WORKBOOK_WRITE" in write(tools, source, [edit()])
    assert before == source.read_bytes()
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert "取消" in permission_hook(
        SimpleNamespace(name="write_workbook", input=dict(file_path=str(source)))
    )


def test_adapter(setup_book, tmp_path):
    tools, source, out = setup_book
    compare = Mock(return_value=(True, ""))
    case = ({"id": 1, "instruction_type": "test", "answer_position": "C2:C3"}, source, source)
    assert score(case, out, compare) == "missing"
    write(tools, out, [edit()])
    assert score(case, out, compare) == "needs_recalculation"
    compare.assert_not_called()
    write(tools, out, [edit("A1", "number", "1")])
    assert score(case, out, compare) == "pass"
    case[0]["id"] = 42930
    assert score(case, out, compare) == "unverified_pair"


def test_agent_integration(setup_book, tmp_path, monkeypatch):
    monkeypatch.setattr("fill_agent.agent.time.sleep", lambda _: None)
    monkeypatch.setattr("fill_agent.agent.FillAgent._extract_memories", lambda _: None)
    folder = tmp_path / "case"
    llm = Mock(model="fake")

    def call(name, **args):
        return dict(
            content=None,
            finish_reason="tool_calls",
            tool_calls=[
                dict(id=name, type="function", function=dict(name=name, arguments=json.dumps(args)))
            ],
        )

    llm.chat.side_effect = [
        call("import_excel", file_path=str(folder / "input.xlsx")),
        call(
            "write_workbook",
            workbook_id="wb1",
            file_path=str(folder / "result.xlsx"),
            edits=[edit()],
        ),
        call("todo_write", todos=[dict(content="done", status="completed")]),
        dict(content="done", tool_calls=[], finish_reason="stop"),
    ]
    out = predict("test", setup_book[1], folder, llm)
    assert out.exists()


def test_value_tolerance():
    from openpyxl.worksheet.formula import ArrayFormula

    from fill_agent.workbook_writer import same_value

    assert same_value(27338.850000000002, 27338.85)
    assert not same_value(27338.85, 27338.86)
    assert not same_value("", None)
    formula = ArrayFormula("A1:B1", "=C1:D1")
    assert same_value(formula, ArrayFormula("A1:B1", "=C1:D1"))
    assert not same_value(formula, ArrayFormula("A1:C1", "=C1:D1"))
    assert not same_value(formula, ArrayFormula("A1:B1", "=C1:E1"))
