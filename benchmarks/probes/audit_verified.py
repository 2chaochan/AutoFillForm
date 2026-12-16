"""Offline audit of the official SpreadsheetBench Verified 400 archive."""

import hashlib
import io
import json
import re
import tempfile
import urllib.request
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from zipfile import ZipFile

from openpyxl.utils import range_boundaries

from fill_agent.excel_importer import ExcelImporter

BASE = Path(__file__).resolve().parents[1] / "datasets/verified"
ROOT = BASE / "spreadsheetbench_verified_400"
SHA = "10ef893dd29cb13ab97143ea787e68cdc9574a13873ab9a54e50b31dc03fc949"


def prepare():
    import tarfile

    BASE.mkdir(parents=True, exist_ok=True)
    archive = BASE / (ROOT.name + ".tar.gz")
    if not archive.exists():
        url = "https://huggingface.co/datasets/KAKA22/SpreadsheetBench/resolve/main/" + archive.name
        with urllib.request.urlopen(url, timeout=90) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != SHA:
            raise ValueError("unexpected release")
        archive.write_bytes(data)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA:
        raise ValueError("archive checksum mismatch")
    with tarfile.open(archive) as tf:
        for item in tf:
            path = BASE / item.name
            if not path.resolve().is_relative_to(ROOT.resolve()) or not (
                item.isfile() or item.isdir()
            ):
                raise ValueError("invalid member")
            if item.isfile():
                data = tf.extractfile(item).read()
                if path.exists():
                    if path.read_bytes() != data:
                        raise ValueError(f"local file differs: {path}")
                else:
                    path.parent.mkdir(exist_ok=True, parents=True)
                    path.write_bytes(data)


def audit(task):
    folder = ROOT / task["spreadsheet_path"]
    if not (folder / "prompt.txt").is_file():
        raise ValueError(folder)
    for kind in ("golden", "init"):
        pattern = "*golden.xlsx" if kind == "golden" else "*init*.xlsx"
        (path,) = folder.glob(pattern)
        with ZipFile(path) as z:
            if z.testzip() or "xl/workbook.xml" not in z.namelist():
                raise ValueError(path)
            if kind == "init":
                sheets = [
                    z.read(n)
                    for n in z.namelist()
                    if re.fullmatch(r"xl/worksheets/sheet\d+.xml", n)
                ]
    size = 0
    for xml in sheets:
        dim = re.search(rb'<dimension ref="([^"]+)"', xml)
        if dim:
            a, b, c, d = range_boundaries(dim[1].decode())
            size += c * d
    row = dict(
        id=task["id"],
        level=task["instruction_type"].split("-")[0],
        sheets=len(sheets),
        formula=any(re.search(rb"<f[ />]", s) for s in sheets),
        merged=any(b"<mergeCell " in s for s in sheets),
        multiple="," in task["answer_position"],
        area=size,
    )
    with tempfile.TemporaryDirectory() as temp, redirect_stdout(io.StringIO()):
        result = ExcelImporter(str(Path(temp) / "case.db")).import_excel(str(path))
    n = len(result["tables"])
    return dict(
        row,
        imported=n,
        status="none" if not n else "all" if n == len(sheets) else "partial",
        skips=result["skipped_sheets"],
    )


if __name__ == "__main__":
    prepare()
    tasks = json.loads((ROOT / "dataset.json").read_text("utf8"))
    if len(tasks) != 400 or len({t["id"] for t in tasks}) != 400:
        raise ValueError("expected 400 unique tasks")
    with ProcessPoolExecutor(4) as pool:
        rows = list(pool.map(audit, tasks))
    (BASE / "audit.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), "utf8")
