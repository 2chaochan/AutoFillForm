import json
import sqlite3
from contextlib import closing

import pytest
from openpyxl import Workbook

from fill_agent.tools import ToolManager


@pytest.fixture
def imported(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.append(["Name", None, "name", "name_2", "净值", "净值"])
    sheet.append(["Alice", "001", "Bob", "002", 0, False])
    sheet.append([None, None, None, None, None, "=E2+1"])
    grid = book.create_sheet("grid")
    grid["B2"] = 0
    grid.merge_cells("B2:C2")
    grid["B3"] = False
    grid.merge_cells("B3:C3")
    book.create_sheet("empty")
    file = tmp_path / "book.xlsx"
    book.save(file)
    book.close()
    tools = ToolManager(str(tmp_path / "case.db"))
    result = tools.execute("import_excel", {"file_path": str(file)})
    assert "wb1" in result
    file.unlink()
    return tools


def test_sql_projection(imported):
    with closing(sqlite3.connect(imported.db_path)) as conn:
        cur = conn.execute("SELECT * FROM Sheet")
        assert [c[0] for c in cur.description] == [
            "Name",
            "col_2",
            "name_3",
            "name_2",
            "净值",
            "净值_2",
        ]
        assert cur.fetchall() == [
            ("Alice", "001", "Bob", "002", "0", "False"),
            ("", "", "", "", "", "=E2+1"),
        ]
        assert conn.execute("SELECT * FROM grid").fetchall() == [
            ("", "0", "0"),
            ("", "False", "False"),
        ]


def test_range_snapshot(imported):
    def read(sheet, region):
        return json.loads(
            imported.execute("read_range", dict(workbook_id="wb1", sheet=sheet, region=region))
        )

    assert read("Sheet", "F2:F3")["values"] == [[False], ["=E2+1"]]
    grid = read("grid", "B2:C3")
    assert grid["values"] == [[0, None], [False, None]]
    assert grid["merged"] == ["B2:C2", "B3:C3"]
    assert read("empty", "B2")["values"] == [[None]]


@pytest.mark.parametrize(
    "key,region",
    [("wb2", "A1"), ("wb1", "A1:A201"), ("wb1", "C1:A1"), ("wb1", "A:A"), ("wb1", "XFE1")],
)
def test_invalid_range(imported, key, region):
    assert "错误" in imported.execute(
        "read_range", dict(workbook_id=key, sheet="Sheet", region=region)
    )
