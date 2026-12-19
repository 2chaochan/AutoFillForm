"""Replay saved writes in memory. No Excel, model, SQL, gold or trace-supplied paths."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.verified import PROJECT, write_json
from fill_agent.verification import Delivery
from fill_agent.workbook_reader import WorkbookReader
from fill_agent.workbook_writer import write

RUN = PROJECT / "benchmarks/results/baseline-20261219-220451"


def replay(folder):
    trace = json.loads((folder / "trace.json").read_text("utf8"))
    reader = WorkbookReader()
    errors = []
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "output.xlsx"
        delivery = Delivery({str(path): {}})
        for reply in trace["replies"]:
            for call in reply.get("tool_calls") or []:
                fn = call["function"]
                if fn["name"] == "import_excel":
                    reader.register((folder / "input.xlsx").read_bytes())
                elif fn["name"] == "write_workbook":
                    args = json.loads(fn["arguments"])
                    result = write(reader, delivery, args["workbook_id"], path, args["edits"])
                    if not result.startswith("已写入"):
                        errors.append(json.loads(result).get("reason", "rejected"))
                    if delivery.stopped:
                        break
            if delivery.stopped:
                break
        return dict(errors=errors, delivered=path.exists() and not delivery.pending)


if __name__ == "__main__":
    report = PROJECT / "docs/metrics/verified/phase1-comparison.json"
    results = {}
    for row in json.loads(report.read_text("utf8"))["tasks"]:
        key = row["id"]
        if row["prediction"] == "pass" or key in {"105-24", "227-40", "194-19", "534-26"}:
            results[key] = replay(RUN / key)
            print(key, results[key])
    write_json(RUN / "writer-replay.json", results)
