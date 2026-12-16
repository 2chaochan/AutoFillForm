import json
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from zipfile import ZipFile

import win32com.client

from benchmarks.verified import inventory, official, write_json


def evaluate(app, source, target):
    shutil.copyfile(source, target)
    with ZipFile(target) as z:
        names = z.namelist()
        if any(
            n.startswith(
                (
                    "xl/externalLinks/",
                    "xl/connections",
                    "xl/vba",
                    "xl/embeddings/",
                    "xl/queryTables/",
                )
            )
            for n in names
        ):
            raise ValueError("external")
        for n in names:
            if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"):
                for formula in re.findall(rb"<f\b[^>]*>(.*?)</f>", z.read(n), re.S):
                    if re.search(
                        rb"WEBSERVICE|HYPERLINK|RTD\(|DDE\(|\||CALL\(|REGISTER\.|IMAGE\(|STOCKHISTORY",
                        formula,
                        re.I,
                    ):
                        raise ValueError("external")
    book = app.Workbooks.Open(str(target), UpdateLinks=0, ReadOnly=False)
    try:
        app.CalculateFullRebuild()
        book.Save()
    finally:
        book.Close(False)


def main(folder):
    cases = inventory()
    compare = official()
    ids = json.loads((folder / "ids.json").read_text())
    result = folder / "grades.json"
    grades = json.loads(result.read_text()) if result.exists() else {}
    app = win32com.client.DispatchEx("Excel.Application")
    try:
        app.AutomationSecurity = 3
        app.DisplayAlerts = False
        app.EnableEvents = False
        for _ in range(150):
            for k in ids:
                dest = folder / k
                if k in grades or not (dest / "trace.json").exists():
                    continue
                t, src, gold = cases[k]
                grades[k] = {}
                with tempfile.TemporaryDirectory() as tmp:
                    ref = Path(tmp) / "ref.xlsx"
                    for label, path in [("prediction", dest / "result.xlsx"), ("input", src)]:
                        if not path.exists():
                            grades[k][label] = "missing"
                            continue
                        try:
                            if not ref.exists():
                                evaluate(app, gold, ref)
                            p = Path(tmp) / (label + ".xlsx")
                            evaluate(app, path, p)
                            ok, _ = compare(
                                str(ref), str(p), t["instruction_type"], t["answer_position"]
                            )
                            grades[k][label] = "pass" if ok else "fail"
                        except Exception as e:
                            grades[k][label] = "error:" + type(e).__name__
                            print(k, str(e)[:90], flush=True)
                            if label == "prediction" and isinstance(e, ValueError):
                                ref.unlink(missing_ok=True)
                write_json(result, grades)
                print(k, grades[k], flush=True)
            if len(grades) == len(ids):
                break
            time.sleep(3)
    finally:
        app.Quit()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
