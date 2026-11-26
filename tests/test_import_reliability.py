import io
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest
from openpyxl import Workbook

from fill_agent.excel_importer import ExcelImporter
from fill_agent.metadata import MetadataManager

HEADERS = ["Name", "StudentID", "College"]


def workbook_file(path, sheets):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, headers, rows in sheets:
        sheet = workbook.create_sheet(name)
        sheet.append(headers)
        for row in rows:
            sheet.append(row)
    workbook.save(path)
    workbook.close()
    return str(path)


def snapshot(db_path):
    """比较真实持久化状态，包括旧表结构、记录和完整元数据。"""
    with closing(sqlite3.connect(db_path)) as conn:
        tables = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        return [
            (name, schema, conn.execute(f'SELECT * FROM "{name}"').fetchall())
            for name, schema in tables
        ]


def test_reimport_replaces_rows_and_updates_metadata(tmp_path):
    db = tmp_path / "data.db"
    importer = ExcelImporter(str(db))
    old = workbook_file(tmp_path / "old.xlsx", [("Awards", HEADERS, [["1", "001", "10"]])])
    assert importer.import_excel(old)["success"]
    new_headers = ["Name", "StudentID", "Grade"]
    new = workbook_file(
        tmp_path / "new.xlsx", [("Awards", new_headers, [["2", "002", "20"], ["3", "003", "30"]])]
    )

    result = importer.import_excel(new)

    assert result["success"]
    assert result["tables"][0]["row_count"] == 2
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT * FROM Awards").fetchall() == [
            ("2", "002", "20"),
            ("3", "003", "30"),
        ]
    metadata = importer.metadata_manager.list_all_tables()
    assert len(metadata) == 1
    assert metadata[0]["columns"] == new_headers
    assert metadata[0]["row_count"] == 2
    assert metadata[0]["source_file"] == new


@pytest.mark.parametrize(
    "headers",
    [
        ["Name", "Student-ID", "Student ID"],
        ["Name", "ID", "id"],
        ["Name", "ID", "ID"],
    ],
)
def test_field_conflict_preserves_previous_data_and_metadata(tmp_path, headers):
    db = tmp_path / "data.db"
    importer = ExcelImporter(str(db))
    old = workbook_file(tmp_path / "old.xlsx", [("Awards", HEADERS, [["1", "001", "10"]])])
    assert importer.import_excel(old)["success"]
    before = snapshot(db)
    new = workbook_file(tmp_path / "new.xlsx", [("Awards", headers, [["2", "002", "20"]])])

    result = importer.import_excel(new)

    assert not result["success"]
    assert result["tables"] == []
    assert "字段名冲突" in result["error"]
    assert snapshot(db) == before


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("stage", ["create", "insert", "metadata", "metadata_false"])
def test_failure_rolls_back_all_sheet_writes_and_closes_connection(
    tmp_path, monkeypatch, existing, stage
):
    db = tmp_path / "data.db"
    importer = ExcelImporter(str(db))
    if existing:
        old = workbook_file(tmp_path / "old.xlsx", [("Awards", HEADERS, [["1", "001", "10"]])])
        assert importer.import_excel(old)["success"]
    before = snapshot(db)
    new = workbook_file(tmp_path / "new.xlsx", [("Awards", HEADERS, [["2", "002", "20"]])])
    connections = []
    original_connect = importer._connect

    def connect():
        conn = original_connect()
        connections.append(conn)
        return conn

    monkeypatch.setattr(importer, "_connect", connect)
    target, method = {
        "create": (importer, "_create_table"),
        "insert": (importer, "_insert_data"),
        "metadata": (importer.metadata_manager, "record_table"),
        "metadata_false": (importer.metadata_manager, "record_table"),
    }[stage]
    original = getattr(target, method)

    def fail_after_write(*args, **kwargs):
        original(*args, **kwargs)
        if stage == "metadata_false":
            return False
        raise sqlite3.IntegrityError(f"injected failure after {stage}")

    monkeypatch.setattr(target, method, fail_after_write)

    result = importer.import_excel(new)

    assert not result["success"]
    assert result["tables"] == []
    assert "导入失败" in result["error"]
    assert snapshot(db) == before
    assert len(connections) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_database_metadata_constraint_failure_preserves_old_table(tmp_path):
    db = tmp_path / "data.db"
    importer = ExcelImporter(str(db))
    path = workbook_file(tmp_path / "old.xlsx", [("Awards", HEADERS, [["1", "001", "10"]])])
    assert importer.import_excel(path)["success"]
    before = snapshot(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "CREATE TRIGGER reject_metadata BEFORE INSERT ON metadata_table "
            "BEGIN SELECT RAISE(ABORT, 'metadata write rejected'); END"
        )
        conn.commit()
    path = workbook_file(tmp_path / "new.xlsx", [("Awards", HEADERS, [["2", "002", "20"]])])

    result = importer.import_excel(path)

    assert not result["success"]
    assert "metadata write rejected" in result["error"]
    assert snapshot(db) == before


def test_partial_workbook_commits_successful_sheet_only(tmp_path):
    db = tmp_path / "data.db"
    importer = ExcelImporter(str(db))
    path = workbook_file(tmp_path / "old.xlsx", [("Keep", HEADERS, [["1", "001", "10"]])])
    assert importer.import_excel(path)["success"]
    before = snapshot(db)
    path = workbook_file(
        tmp_path / "new.xlsx",
        [
            ("New", HEADERS, [["2", "002", "20"]]),
            ("Keep", ["Name", "Student-ID", "Student ID"], [["3", "003", "30"]]),
        ],
    )

    result = importer.import_excel(path)

    assert result["success"]
    assert [table["table_name"] for table in result["tables"]] == ["New"]
    assert "字段名冲突" in result["skipped_sheets"][0]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT * FROM Keep").fetchall() == before[0][2]
        assert conn.execute("SELECT * FROM New").fetchall() == [("2", "002", "20")]
        old_metadata = next(rows for name, _, rows in before if name == "metadata_table")[0]
        assert (
            conn.execute("SELECT * FROM metadata_table WHERE table_name='Keep'").fetchone()
            == old_metadata
        )


def test_sanitized_sheet_name_collision_does_not_overwrite_first_sheet(tmp_path):
    db = tmp_path / "data.db"
    importer = ExcelImporter(str(db))
    path = workbook_file(
        tmp_path / "input.xlsx",
        [
            ("Awards-One", HEADERS, [["1", "001", "10"]]),
            ("Awards One", HEADERS, [["2", "002", "20"]]),
        ],
    )

    result = importer.import_excel(path)

    assert result["success"]
    assert len(result["tables"]) == 1
    assert "表名冲突" in result["skipped_sheets"][0]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT * FROM Awards_One").fetchall() == [("1", "001", "10")]


@pytest.mark.parametrize("sheet_name", ["metadata_table", "METADATA_TABLE", "sqlite_data"])
def test_system_table_names_are_rejected(tmp_path, sheet_name):
    db = tmp_path / "data.db"
    importer = ExcelImporter(str(db))
    before = snapshot(db)
    path = workbook_file(tmp_path / "input.xlsx", [(sheet_name, HEADERS, [["1", "001", "10"]])])

    result = importer.import_excel(path)

    assert not result["success"]
    assert "保留名称" in result["error"]
    assert snapshot(db) == before


def test_workbook_closed_when_reading_raises(tmp_path, monkeypatch):
    workbook = Workbook()
    workbook.close = Mock(wraps=workbook.close)
    path = tmp_path / "input.xlsx"
    path.touch()
    importer = ExcelImporter(str(tmp_path / "data.db"))
    monkeypatch.setattr("fill_agent.excel_importer.load_workbook", lambda *args, **kwargs: workbook)
    monkeypatch.setattr(importer, "_read_sheet_data", Mock(side_effect=RuntimeError("read failed")))

    with pytest.raises(RuntimeError, match="read failed"):
        importer.import_excel(str(path))

    workbook.close.assert_called_once()


def test_metadata_joins_external_transaction_without_committing_or_closing(tmp_path):
    db = tmp_path / "data.db"
    manager = MetadataManager(str(db))
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("BEGIN")
        assert manager.record_table("Awards", "Awards", HEADERS, 1, "input.xlsx", connection=conn)
        assert conn.execute("SELECT count(*) FROM metadata_table").fetchone()[0] == 1
        with closing(sqlite3.connect(db)) as observer:
            assert observer.execute("SELECT count(*) FROM metadata_table").fetchone()[0] == 0
        conn.rollback()
        assert conn.execute("SELECT count(*) FROM metadata_table").fetchone()[0] == 0


def test_standalone_metadata_writer_remains_compatible(tmp_path):
    manager = MetadataManager(str(tmp_path / "data.db"))
    assert manager.record_table("Awards", "Awards", HEADERS, 1, "old.xlsx")
    assert manager.record_table("Awards", "Awards", HEADERS, 2, "new.xlsx")
    assert manager.list_all_tables()[0]["row_count"] == 2


def test_standalone_metadata_connection_failure_returns_false(tmp_path, monkeypatch):
    manager = MetadataManager(str(tmp_path / "data.db"))
    monkeypatch.setattr(
        manager, "_connect", Mock(side_effect=sqlite3.OperationalError("unavailable"))
    )

    assert manager.record_table("Awards", "Awards", HEADERS, 1, "input.xlsx") is False


def test_import_and_metadata_logs_work_with_gbk_output(tmp_path, monkeypatch):
    path = workbook_file(tmp_path / "input.xlsx", [("学生获奖", HEADERS, [["1", "001", "10"]])])
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="gbk")
    monkeypatch.setattr("sys.stdout", stream)

    importer = ExcelImporter(str(tmp_path / "data.db"))
    assert importer.import_excel(path)["success"]
    assert importer.metadata_manager.list_all_tables()[0]["row_count"] == 1
    stream.flush()
    assert "学生获奖" in buffer.getvalue().decode("gbk")
