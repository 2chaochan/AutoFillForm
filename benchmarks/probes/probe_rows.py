"""Hand-planned row operations on five development inputs. No model inference."""

from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from benchmarks.verified import inventory, official, score
from fill_agent.verification import Delivery
from fill_agent.workbook_reader import WorkbookReader
from fill_agent.workbook_writer import write


def plan(key, book):
    ws = book["Statement"] if key == "168-17" else book.worksheets[0]
    region = f"A1:{get_column_letter(ws.max_column)}{ws.max_row}"
    if key == "448-11":
        kind, region, value = "dedupe_rows", f"A3:J{ws.max_row}", "A"
    elif key == "416-27":
        kind, region, value = "compact_rows", f"A4:A{ws.max_row}", "A"
    else:
        marker = {"97-36": "domestic", "168-17": "invoice no.", "374-31": "code"}[key]
        start = next(c.row for c in ws["A"] if marker in str(c.value).casefold())
        keep = list(range(start, ws.max_row + 1))
        if key == "374-31":
            keep = [i for i in range(1, start) if any(c.value is not None for c in ws[i])] + keep
        kind, value = "keep_rows", ",".join(map(str, keep))
    return dict(sheet=ws.title, region=region, kind=kind, value=value)


if __name__ == "__main__":
    cases = inventory()
    compare = official()
    for key in ("97-36", "168-17", "374-31", "448-11", "416-27"):
        source = cases[key][1]
        book = load_workbook(source)
        try:
            edit = plan(key, book)
        finally:
            book.close()
        reader = WorkbookReader()
        with TemporaryDirectory() as tmp:
            dest = Path(tmp) / "result.xlsx"
            result = write(reader, Delivery(), reader.register(source.read_bytes()), dest, [edit])
            print(key, score(cases[key], dest, compare) if dest.exists() else result)
