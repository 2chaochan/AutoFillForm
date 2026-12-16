"""Offline copy-write probe. No model or golden content used for edits."""

import json
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from openpyxl import load_workbook

from benchmarks.verified import BASE, inventory
from fill_agent.tools import ToolManager


def probe(job):
    key, path = job
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "result.xlsx"
        tools = ToolManager(str(Path(tmp) / "case.db"))
        data = path.read_bytes()
        wb = load_workbook(path, read_only=True)
        try:
            ws = wb.worksheets[0]
            sheet = ws.title
            region = f"A{(ws.max_row or 1) + 1}"
        finally:
            wb.close()
        result = tools.execute(
            "write_workbook",
            dict(
                workbook_id=tools.reader.register(data),
                file_path=str(dest),
                edits=[dict(sheet=sheet, region=region, kind="text", value="probe")],
            ),
        )
        if path.read_bytes() != data:
            raise ValueError("source modified")
        if not dest.exists():
            return key, result[:300]
        wb = load_workbook(dest, read_only=True)
        try:
            return key, "ok" if wb[sheet][region].value == "probe" else "wrong"
        finally:
            wb.close()


if __name__ == "__main__":
    cases = inventory()
    with ProcessPoolExecutor(4) as pool:
        rows = dict(pool.map(probe, [(k, v[1]) for k, v in cases.items()]))
    (BASE / "writer.json").write_text(json.dumps(rows, ensure_ascii=False), "utf8")
    print(sum(v == "ok" for v in rows.values()), len(rows))
