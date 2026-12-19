"""Diagnose saved Verified failures on isolated Excel copies, without model calls."""

import json
import re
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import win32com.client
from openpyxl import load_workbook
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

from benchmarks.grade_baseline import evaluate
from benchmarks.verified import PROJECT, inventory, official, write_json

ROOT = PROJECT / "benchmarks/results"
RUN = ROOT / "baseline-20261219-220451"
OLD = ROOT / "baseline-20261216-093855"
REPORT = PROJECT / "docs/metrics/verified"


def load(path):
    return json.loads(path.read_text("utf8"))


def content(cell):
    value = cell.value
    if isinstance(value, (ArrayFormula, DataTableFormula)):
        value = vars(value)
    return cell.data_type, value


def probe(key, value):
    """Single-hypothesis edits for offline diagnosis only. Never use gold values."""
    if key == "50796":
        return value.replace("$11:", "$12:").replace("$21", "$22")
    if key == "46646":
        return float(value) / 100
    if key == "11276":
        return value.removeprefix("=UPPER(LEFT(").removesuffix(",2))").replace("TEXT(", "=TEXT(")
    if key in ("409-45", "416-15") and isinstance(value, str):
        try:
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S" if key == "409-45" else "%m/%d/%Y")
        except ValueError:
            return value
    if key == "45707":
        return re.sub(r"(YEAR|MONTH|EOMONTH)\(A(\d+)", lambda m: f"{m[1]}(A{int(m[2]) - 1}", value)
    if key == "4714":
        return value.replace('">"&EDATE', '">="&EDATE')
    if key == "45738":
        return value.replace('"-"', "0")
    if key in ("55965", "56953") and str(value).startswith("=IFERROR("):
        return "=" + value[9:-4]
    return value


def check_probe(app, tmp, key, sheet, addresses, books, equal, *, prefix=False):
    book = load_workbook(RUN / key / "result.xlsx")
    ws = book[sheet]
    for addr in addresses:
        cell = ws[addr]
        value = cell.value
        if prefix:
            if cell.data_type == "f":
                value = re.sub(r"\b(AGGREGATE|TEXTJOIN)\(", r"_xlfn.\1(", value)
        else:
            value = probe(key, value)
        if value != cell.value:
            cell.value = value
    path = Path(tmp) / "probe.xlsx"
    book.save(path)
    copy = Path(tmp) / "checked.xlsx"
    evaluate(app, path, copy)
    checked = load_workbook(copy, data_only=True)[sheet]
    reference = books["reference"][sheet]
    return {
        "wrong": sum(not equal(reference[a].value, checked[a].value) for a in addresses),
        "errors": sorted({checked[a].value for a in addresses if checked[a].data_type == "e"}),
    }


def diagnose(app, case, regression, functions):
    task, source, gold = case
    key = str(task["id"])
    paths = {"reference": gold, "prediction": RUN / key / "result.xlsx"}
    if regression:
        paths["previous"] = OLD / key / "result.xlsx"
    with TemporaryDirectory() as tmp:
        books = {}
        for name, path in paths.items():
            copy = Path(tmp) / (name + ".xlsx")
            evaluate(app, path, copy)
            books[name] = load_workbook(copy, data_only=True)
        target = task["answer_position"]
        if "!" in target:
            sheet, region = target.split("!")
            sheet = sheet.strip("'")
        else:
            sheet, region = books["reference"].sheetnames[0], target
        addresses = functions["generate_cell_names"](region)
        before = load_workbook(source)
        after = load_workbook(paths["prediction"])
        equal = functions["compare_cell_value"]
        different = []
        changed = 0
        previous_errors = 0
        for addr in addresses:
            actual = books["prediction"][sheet][addr]
            expected = books["reference"][sheet][addr]
            if regression and not equal(expected.value, books["previous"][sheet][addr].value):
                previous_errors += 1
            raw = content(after[sheet][addr])
            if raw != content(before[sheet][addr]):
                changed += 1
            if not equal(expected.value, actual.value):
                different.append(
                    dict(
                        cell=addr,
                        expected=str(expected.value),
                        actual=str(actual.value),
                        expected_type=expected.data_type,
                        actual_type=actual.data_type,
                        raw=str(raw[1]),
                        error=actual.data_type == "e",
                    )
                )
        trial = None
        if key in "50796 46646 11276 409-45 416-15 45707 4714 45738 55965 56953".split():
            trial = check_probe(app, tmp, key, sheet, addresses, books, equal)
        prefix_trial = None
        if key in {"55965", "56953", "48745"}:
            prefix_trial = check_probe(app, tmp, key, sheet, addresses, books, equal, prefix=True)
        return dict(
            prefix_probe=prefix_trial,
            probe=trial,
            sheet=sheet,
            region=region,
            count=len(addresses),
            changed=changed,
            wrong=len(different),
            errors=sum(d["error"] for d in different),
            previous_errors=previous_errors if regression else None,
            examples=different[:3],
        )


def main():
    cases = inventory()
    functions = official().__globals__
    old = {r["id"]: r["prediction"] for r in load(REPORT / "2026-12-16-baseline.json")["tasks"]}
    app = win32com.client.DispatchEx("Excel.Application")
    results = {}
    try:
        app.AutomationSecurity = 3
        app.DisplayAlerts = False
        app.EnableEvents = False
        for row in load(REPORT / "phase1-comparison.json")["tasks"]:
            if row["prediction"] != "fail":
                continue
            k = row["id"]
            results[k] = diagnose(app, cases[k], old[k] == "pass", functions)
            write_json(RUN / "diagnosis.json", results)
            print(k, results[k]["wrong"], flush=True)
    finally:
        app.Quit()


if __name__ == "__main__":
    main()
