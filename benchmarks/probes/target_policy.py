"""Replay phase-two writes independently, preserving the original snapshot lineage."""

import argparse
import json
from collections import Counter
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook

from benchmarks.verified import PROJECT, inventory, official, write_json
from fill_agent.verification import Delivery
from fill_agent.workbook_guards import coordinates
from fill_agent.workbook_reader import WorkbookReader
from fill_agent.workbook_writer import same_value, write

RUN = PROJECT / "benchmarks/results/baseline-20261219-225855"


def calls(trace):
    for reply in trace["replies"]:
        if reply["finish_reason"] == "length":
            continue
        for call in reply.get("tool_calls") or []:
            fn = call["function"]
            if fn["name"] == "write_workbook":
                yield json.loads(fn["arguments"])


def untouched(data, output, edits):
    before = load_workbook(BytesIO(data))
    after = load_workbook(output)
    changed = coordinates([dict(sheet=e["sheet"], region=e["region"]) for e in edits])
    try:
        for sheet in before:
            other = after[sheet.title]
            for pos in sheet._cells.keys() | other._cells.keys():
                a, b = sheet.cell(*pos), other.cell(*pos)
                if (sheet.title, a.coordinate) in changed:
                    continue
                if not same_value(a.value, b.value) or a.data_type != b.data_type:
                    raise ValueError(f"Unexpected change at {sheet.title}!{a.coordinate}")
    finally:
        before.close()
        after.close()


def replay(key, folder, previous):
    source = RUN / key
    trace = json.loads((source / "trace.json").read_text("utf8"))
    snapshots = WorkbookReader()
    snapshots.register((source / "input.xlsx").read_bytes())
    stats = Counter()
    for i, args in enumerate(calls(trace)):
        data = snapshots.snapshots[args["workbook_id"]]
        targets = args.get("targets")
        edits = args["edits"]
        try:
            actual = coordinates([dict(sheet=e["sheet"], region=e["region"]) for e in edits])
            mismatch = targets is not None and actual != coordinates(targets)
        except ValueError:
            mismatch = False
        # Never use a model-supplied output path or feed newly accepted snapshots
        # into calls originally made against a different version.
        output = folder / f"{key}-{i}.xlsx"
        reader = WorkbookReader()
        result = write(
            reader, Delivery({str(output): {}}), reader.register(data), output, edits, targets
        )
        ok = result.startswith("已写入")
        stats["calls"] += 1
        if mismatch:
            stats["old_target"] += 1
            if ok:
                untouched(data, output, edits)
                stats["accepted"] += 1
            else:
                stats[json.loads(result)["error_code"]] += 1
        elif ok:
            snapshots.register(output.read_bytes())
            stats["old_success"] += 1
        if ok and previous in ("missing", "pass") and "candidate" not in stats:
            stats["candidate"] = i + 1
    assert stats["calls"] == trace["row"]["tools"].get("write_workbook", 0), key
    assert stats["old_success"] == stats["calls"] - trace["row"]["write_errors"], key
    if previous == "pass" and not stats["old_target"]:
        del stats["candidate"]
    return dict(previous=previous, **stats)


def grade(folder, results):
    import win32com.client

    from benchmarks.grade_baseline import evaluate

    cases = inventory()
    compare = official()
    app = win32com.client.DispatchEx("Excel.Application")
    try:
        app.AutomationSecurity = 3
        app.DisplayAlerts = False
        app.EnableEvents = False
        for k, row in results.items():
            if "candidate" not in row:
                continue
            task, _, gold = cases[k]
            ref, out = folder / f"ref-{k}.xlsx", folder / f"out-{k}.xlsx"
            try:
                evaluate(app, gold, ref)
                evaluate(app, folder / f"{k}-{row['candidate'] - 1}.xlsx", out)
                ok, _ = compare(
                    str(ref), str(out), task["instruction_type"], task["answer_position"]
                )
                row["score"] = "pass" if ok else "fail"
            except Exception as exc:
                row["score"] = "error:" + type(exc).__name__
            print(k, row, flush=True)
    finally:
        app.Quit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--excel", action="store_true")
    args = parser.parse_args()
    ids = json.loads((RUN / "ids.json").read_text())
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        grades = json.loads((RUN / "grades.json").read_text())
        results = {k: replay(k, folder, grades[k]["prediction"]) for k in ids}
        if args.excel:
            grade(folder, results)
        total = Counter()
        for row in results.values():
            total.update({k: v for k, v in row.items() if type(v) is int and k != "candidate"})
        print(total)
        write_json(RUN / "target-policy.json", dict(run=RUN.name, totals=total, tasks=results))
