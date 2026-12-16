"""Compare SQL projections and exercise real Harness tool dispatch on Verified inputs."""

import io
import json
import sqlite3
import tempfile
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from benchmarks.probes.audit_verified import BASE, ROOT, prepare
from fill_agent.tools import ExcelImporter, ToolManager


def check(task):
    (path,) = (ROOT / task["spreadsheet_path"]).glob("*init*.xlsx")
    original = ExcelImporter.import_excel
    row = {"id": task["id"]}
    with tempfile.TemporaryDirectory() as temp, redirect_stdout(io.StringIO()):
        for mode in ("base", "unique", "adaptive", "both"):
            db = str(Path(temp) / f"{mode}.db")
            if mode != "both":
                result = original(
                    ExcelImporter(db),
                    str(path),
                    unique=mode == "unique",
                    adaptive=mode == "adaptive",
                )
            else:
                manager = ToolManager(db)
                captured = {}

                def observed(self, *args, **kwargs):
                    captured.update(original(self, *args, **kwargs))
                    return captured

                with patch.object(ExcelImporter, "import_excel", observed):
                    reply = manager.execute("import_excel", {"file_path": str(path)})
                if "wb1" not in reply:
                    raise ValueError(reply[:100])
                result = captured
                row["sheets"] = len(result["sheets"])
                row["grid"] = sum(t["header_row"] is None for t in result["tables"])
                row["skipped"] = result["skipped_sheets"]
                with closing(sqlite3.connect(db)) as conn:
                    for table in result["tables"]:
                        cur = conn.execute("SELECT * FROM `" + table["table_name"] + "`")
                        if [x[0] for x in cur.description] != table["columns"] or sum(
                            1 for _ in cur
                        ) != table["row_count"]:
                            raise ValueError(task["id"])
                row["read"] = 0
                for sheet in result["sheets"]:
                    out = json.loads(
                        manager.execute(
                            "read_range", dict(workbook_id="wb1", sheet=sheet, region="A1:C3")
                        )
                    )
                    if out["sheet"] == sheet and len(out["values"]) == 3:
                        row["read"] += 1
            row[mode] = len(result["tables"])
    return row


if __name__ == "__main__":
    prepare()
    tasks = json.loads((ROOT / "dataset.json").read_text("utf8"))
    with ProcessPoolExecutor(6) as pool:
        rows = list(pool.map(check, tasks))
    (BASE / "coverage.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), "utf8")
    for mode in ("base", "unique", "adaptive", "both", "read"):
        print(
            mode,
            sum(r[mode] for r in rows),
            sum(r[mode] == r["sheets"] for r in rows),
            sum(bool(r[mode]) for r in rows),
        )
    print("grid", sum(r["grid"] for r in rows))
