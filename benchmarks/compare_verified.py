"""Compare two complete runs by task ID; no model calls."""

import json
import sys
from collections import Counter
from pathlib import Path

from benchmarks.verified import PROJECT, write_json


def read(path):
    return json.loads(path.read_text("utf8"))


def summarize(rows):
    return dict(
        grades=Counter(r["prediction"] for r in rows),
        written=sum(r["output"] for r in rows),
        calls=sum(sum(r["tools"].values()) for r in rows),
        requests=sum(r["requests"] for r in rows),
        input_tokens=sum(r["input_tokens"] for r in rows),
        output_tokens=sum(r["output_tokens"] for r in rows),
        mean_s=round(sum(r["seconds"] for r in rows) / len(rows), 3),
    )


def compare(folder):
    old = read(PROJECT / "docs/metrics/verified/2026-12-16-baseline.json")["tasks"]
    grades = read(folder / "grades.json")
    rows = read(folder / "live.json")
    if [r["id"] for r in rows] != [r["id"] for r in old] or len(grades) != len(rows):
        raise ValueError("incomplete comparison")
    for row in rows:
        key = row["id"]
        row.update(grades[key])
        row["guard"] = read(folder / key / "guard.json")
        row["transport_retry"] = (folder / ("no-response-" + key)).exists()
        if (row["prediction"] == "missing") == row["output"]:
            raise ValueError(key)
    pairs = Counter((a["prediction"], b["prediction"]) for a, b in zip(old, rows, strict=True))
    report = dict(
        before=summarize(old),
        after=summarize(rows),
        transitions={f"{a} -> {b}": n for (a, b), n in pairs.items()},
        manifest=read(folder / "manifest.json"),
    )
    print(report["before"], report["after"], report["transitions"])
    print(Counter(item for r in rows for item in r["guard"]["alerts"]))
    print(Counter((r["level"], r["prediction"]) for r in rows))
    write_json(folder / "comparison.json", dict(report, tasks=rows))


if __name__ == "__main__":
    compare(Path(sys.argv[1]))
