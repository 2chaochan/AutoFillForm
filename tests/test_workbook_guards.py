import json
from datetime import datetime
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from fill_agent.tools import ToolManager
from fill_agent.verification import Delivery


def area(region):
    return dict(sheet="Sheet", region=region)


def edit(region, kind, value):
    return dict(**area(region), kind=kind, value=value)


@pytest.fixture
def submit(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(["key", "value", "untouched"])
    ws.append([1, "first", 3])
    ws.append([None, None, 4])
    ws.append([1, "repeat", 5])
    ws.append([2, datetime(2024, 2, 29), 6])
    ws["B5"].font = Font(bold=True)
    ws["A6"] = "=A2"
    ws.merge_cells("A7:B7")
    wb.create_sheet("Other")
    buf = BytesIO()
    wb.save(buf)
    tools = ToolManager(str(tmp_path / "test.db"))
    key = tools.reader.register(buf.getvalue())
    path = tmp_path / "out.xlsx"

    def run(edits, contract=None, **kwargs):
        path.write_bytes(b"old")
        tools.delivery = Delivery({str(path): contract or {}})
        result = tools.execute(
            "write_workbook", dict(workbook_id=key, file_path=str(path), edits=edits, **kwargs)
        )
        if not result.startswith("已写入"):
            assert path.read_bytes() == b"old" and tools.delivery.pending
            return json.loads(result)
        assert not tools.delivery.pending
        return load_workbook(path).active

    return run


def test_target_contract_cannot_be_overridden(submit):
    plan = {"targets": [area("B2:B3")]}
    failure = submit([edit("A2", "number", "2")], plan, targets=[area("A2")])
    assert failure["error_code"] == "WORKBOOK_TARGET"
    assert failure["unexpected"] == [["Sheet", "A2"]]
    assert failure["missing"] == [["Sheet", "B2"], ["Sheet", "B3"]]
    assert failure["source"] == "contract"
    assert submit([edit("B2", "text", "x")], plan)["missing"] == [["Sheet", "B3"]]
    assert submit([edit("B2", "text", "x"), edit("B3", "text", "y")], plan)["B3"].value == "y"


def test_plan_allows_sparse_edits_but_preserves_originals(submit):
    ws = submit([edit("B2", "text", "x")], targets=[area("A1:C5")])
    assert ws["B2"].value == "x" and ws["A2"].value == 1 and ws["C2"].value == 3
    assert ws["B3"].value is None and ws["B5"].font.bold


def test_model_plan_rejects_outside_edits(submit):
    failure = submit([edit("B2:B4", "text", "x")], targets=[area("B2:B3")])
    assert failure["source"] == "plan"
    assert failure["unexpected"] == [["Sheet", "B4"]]
    assert failure["unexpected_count"] == 1


def test_plan_cannot_skip_business_checks(submit):
    contract = {"checks": [dict(**area("B2:B3"), op="required")]}
    result = submit([edit("B2", "text", "x")], contract, targets=[area("B2:B3")])
    assert result["error_code"] == "WORKBOOK_CONSTRAINT"


def test_partial_write_and_followup_preserve_budget(tmp_path):
    tools = ToolManager(str(tmp_path / "test.db"))
    buf = BytesIO()
    wb = Workbook()
    wb.active["A1"] = 7
    wb.save(buf)
    tools.reader.register(buf.getvalue())
    dest = tmp_path / "result.xlsx"
    tools.delivery = Delivery({str(dest): {}}, repairs=1)

    def attempt(key, region):
        return tools.execute(
            "write_workbook",
            dict(
                workbook_id=key,
                file_path=str(dest),
                targets=[area("B1:B3")],
                edits=[edit(region, "formula", "=A1")],
            ),
        )

    failed = json.loads(attempt("wb1", "C1"))
    assert failed["source"] == "plan" and failed["retryable"]
    assert tools.delivery.remaining == 0 and not dest.exists()
    result = attempt("wb1", "B1")
    assert "wb2" in result and "1/3" in result and "仅写首格" in result and "B1:B3" in result
    assert not tools.delivery.pending and not tools.delivery.stopped
    assert tools.delivery.errors == ["WORKBOOK_TARGET"]
    assert load_workbook(dest).active["B2"].value is None
    assert "wb3" in attempt("wb2", "B2:B3")
    ws = load_workbook(dest).active
    assert ws["A1"].value == 7 and ws["B1"].value == "=A1" and ws["B3"].value == "=A2"


def test_overlapping_edits_identify_both_items(submit):
    failure = submit([edit("A2:B3", "clear", ""), edit("B3", "text", "x")])
    assert "1、2" in failure["reason"] and "Sheet!B3" in failure["reason"]


@pytest.mark.parametrize("formula, warn", [("=A2", True), ("=$A$2", False)])
def test_repeated_formula_hint(formula, warn):
    from fill_agent.workbook_guards import check_plan

    edits = [edit(addr, "formula", formula) for addr in ("B2", "B3")]
    notice = check_plan(edits, targets=[area("A1:B3")])
    assert ("公式完全相同" in notice) == warn


def test_exact_contract_and_wider_model_scope(submit):
    ws = submit([edit("B2", "text", "x")], {"targets": [area("B2")]}, targets=[area("A1:B5")])
    assert ws["B2"].value == "x" and ws["A2"].value == 1


@pytest.mark.parametrize("region", ["A:A", "A1:XFD1048576", "B3:A1"])
def test_invalid_target(region):
    with pytest.raises(ValueError):
        Delivery({"out.xlsx": {"targets": [area(region)]}})


@pytest.mark.parametrize(
    "formula",
    [
        "=$B$2",
        "='Sheet'!B2",
        "=SUM(A1:C3)",
        "=IFERROR(B2,0)",
        "=SUM(TRIM(A:A))",
        "=#REF!",
        "=SUM(A2",
    ],
)
def test_invalid_formula(submit, formula):
    assert submit([edit("B2", "formula", formula)])["error_code"] == "WORKBOOK_WRITE"


def test_check_each_translated_cell(submit):
    assert "B3" in submit([edit("B2:B3", "formula", "=$B$3")])["reason"]


@pytest.mark.parametrize(
    "formula", ["=Other!B2", "=COLUMNS($B2:B2)", "=ROW(B2)", "=SUM(A:A)", '=IF(A2,"B2","")']
)
def test_valid_reference(submit, formula):
    assert submit([edit("B2", "formula", formula)])["B2"].value == formula


def test_function_prefix(submit):
    ws = submit(
        [
            edit("B2", "formula", '=TEXTJOIN("TEXTJOIN(",TRUE,AGGREGATE(1,6,A1:A5))'),
            edit("B3", "formula", "=_xlfn.AGGREGATE(1,6,A1:A5)"),
        ]
    )
    assert ws["B2"].value == '=_xlfn.TEXTJOIN("TEXTJOIN(",TRUE,_xlfn.AGGREGATE(1,6,A1:A5))'
    assert ws["B3"].value == "=_xlfn.AGGREGATE(1,6,A1:A5)"


def test_require_actual_change(submit):
    contract = {"checks": [dict(**area("A2:A5"), op="changed")]}
    for candidate in [edit("B2", "text", "macro"), edit("A2", "number", "1")]:
        assert submit([candidate], contract)["error_code"] == "WORKBOOK_CONSTRAINT"
    assert submit([edit("A2", "text", "1")], contract)["A2"].data_type == "s"


def test_date(submit):
    contract = {"checks": [dict(**area("A2"), op="date")]}
    assert (
        submit([edit("A2", "text", "2024-02-29")], contract)["error_code"] == "WORKBOOK_CONSTRAINT"
    )
    assert submit([edit("A2", "date", "2023-02-29")])["error_code"] == "WORKBOOK_WRITE"
    assert submit([edit("A2", "date", "2024-02-29")], contract)["A2"].value == datetime(2024, 2, 29)


@pytest.mark.parametrize(
    "op,kind,value",
    [("ratio", "number", "32.2"), ("ratio", "number", "-1"), ("number", "boolean", "true")],
)
def test_numeric_types(submit, op, kind, value):
    contract = {"checks": [dict(**area("A2"), op=op)]}
    assert submit([edit("A2", kind, value)], contract)["error_code"] == "WORKBOOK_CONSTRAINT"
    assert submit([edit("A2", "number", "0.322")], contract)["A2"].value == 0.322


@pytest.mark.parametrize(
    "kind,value,keys,date_row",
    [
        ("keep_rows", "5,2", [2, 1, None, None], 2),
        ("compact_rows", "", [1, 1, 2, None], 4),
        ("compact_rows", "A", [1, 1, 2, None], 4),
        ("dedupe_rows", "A", [1, None, 2, None], 4),
    ],
)
def test_rows(submit, kind, value, keys, date_row):
    ws = submit([edit("A2:B5", kind, value)])
    assert [ws.cell(i, 1).value for i in range(2, 6)] == keys
    assert ws.cell(date_row, 2).value == datetime(2024, 2, 29)
    assert ws.cell(date_row, 2).font.bold
    assert ws["B5"].value is None and ws["C3"].value == 4 and ws["A6"].value == "=A2"
    if kind == "dedupe_rows":
        assert ws["B2"].value == "first"


@pytest.mark.parametrize(
    "region,kind,value",
    [
        ("A2:B5", "keep_rows", "1,2"),
        ("A2:B5", "keep_rows", "3,3"),
        ("A2:B5", "dedupe_rows", "C"),
        ("A2:B6", "compact_rows", ""),
        ("A7:B7", "compact_rows", ""),
    ],
)
def test_unsafe_row_operations(submit, region, kind, value):
    assert submit([edit(region, kind, value)])["error_code"] == "WORKBOOK_WRITE"
