import csv
import sqlite3

import pytest
from openpyxl import Workbook

from fill_agent.database import connect_readonly
from fill_agent.excel_importer import ExcelImporter
from fill_agent.tools import ToolManager


@pytest.fixture
def imported(tmp_path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "学生获奖"
    sheet.append(["姓名", "学号", "学院"])
    sheet.append(["张三", "001", "电信学部"])
    sheet.append(["李四", "002", "其他学院"])
    other = workbook.create_sheet("另一竞赛")
    other.append(["姓名", "学号", "学院"])
    other.append(["王五", "003", "电信学部"])
    workbook.create_sheet("空表")
    path = tmp_path / "输入.xlsx"
    workbook.save(path)
    workbook.close()
    db = tmp_path / "测试.db"
    result = ExcelImporter(str(db)).import_excel(str(path))
    assert result["success"], result
    assert len(result["tables"]) == 2
    assert result["skipped_sheets"]
    return ToolManager(str(db)), db


def test_import_query_and_export(imported, tmp_path):
    tools, _ = imported
    schema = tools.execute("list_tables", {})
    assert "学生获奖" in schema and "学号" in schema
    sql = "SELECT 姓名, 学号 FROM 学生获奖 WHERE 学院='电信学部'"
    preview = tools.execute("execute_sql", {"sql": sql})
    assert "张三" in preview and "李四" not in preview
    output = tmp_path / "导出.csv"
    assert "已导出 1 行" in tools.execute("export_result", {"sql": sql, "file_path": str(output)})
    with output.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [["姓名", "学号"], ["张三", "001"]]


def test_merge_export(imported, tmp_path):
    tools, _ = imported
    output = tmp_path / "合并.csv"
    result = tools.execute(
        "export_merged",
        {
            "tables_queries": [
                {"table_name": name, "sql": f'SELECT 姓名 FROM "{name}"'}
                for name in ("学生获奖", "另一竞赛")
            ],
            "output_fields": ["姓名"],
            "file_path": str(output),
        },
    )
    assert "已合并导出 3 行" in result
    with output.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    assert rows[0] == ["竞赛名称", "姓名"]
    assert rows[-1] == ["另一竞赛", "王五"]


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM 学生获奖",
        "DROP TABLE 学生获奖",
        "WITH x AS (SELECT 1) DELETE FROM 学生获奖",
        "PRAGMA user_version=1",
        "ATTACH DATABASE ':memory:' AS other",
        "SELECT load_extension('anything')",
    ],
)
def test_database_enforces_readonly(imported, sql):
    _, db = imported
    conn = connect_readonly(str(db))
    try:
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(sql)
        assert conn.execute("SELECT count(*) FROM 学生获奖").fetchone()[0] == 2
    finally:
        conn.close()


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("execute_sql", {"sql": "DELETE FROM 学生获奖"}),
        ("export_result", {"sql": "DELETE FROM 学生获奖", "file_path": "unused.csv"}),
        (
            "export_merged",
            {
                "tables_queries": [{"table_name": "学生获奖", "sql": "DELETE FROM 学生获奖"}],
                "output_fields": ["姓名"],
                "file_path": "unused.csv",
            },
        ),
    ],
)
def test_tool_calls_cannot_bypass_readonly(imported, tool, arguments):
    tools, db = imported
    result = tools.execute(tool, arguments)
    assert "失败" in result or "错误" in result
    conn = connect_readonly(str(db))
    try:
        assert conn.execute("SELECT count(*) FROM 学生获奖").fetchone()[0] == 2
    finally:
        conn.close()


def test_restricted_tools_cannot_spawn_recursively(tmp_path):
    tools = ToolManager(str(tmp_path / "db"), restricted=True)
    names = {item["function"]["name"] for item in tools.schemas}
    assert not names.intersection({"task", "todo_write", "load_skill"})
    assert "未知工具" in tools.execute("task", {"description": "test"})
