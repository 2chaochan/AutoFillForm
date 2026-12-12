"""Verify local artifacts and emit path-free measurements for a completed ablation."""

import argparse
import json
import random
from math import comb
from pathlib import Path
from statistics import mean, median

from benchmarks.ablation import ARMS
from benchmarks.run_metrics import check_outputs, valid_protocol, write_json

FIELDS = (
    "success",
    "artifact_correct",
    "input_tokens",
    "output_tokens",
    "seconds",
    "api_requests",
    "tool_calls",
)


def read(path):
    return json.loads(path.read_text("utf8"))


def paired(before, after):
    pairs = list(zip(before, after, strict=True))
    wins = sum(not a["success"] and b["success"] for a, b in pairs)
    losses = sum(a["success"] and not b["success"] for a, b in pairs)
    n = wins + losses
    p = min(1, 2 * sum(comb(n, i) for i in range(min(wins, losses) + 1)) / 2**n)
    result = {"wins": wins, "losses": losses, "mcnemar_exact_two_sided": p}
    for field in ("input_tokens", "seconds"):
        values = [(a[field], b[field]) for a, b in pairs]

        def reduction(rows):
            x, y = zip(*rows)
            return round(100 * (1 - sum(y) / sum(x)), 3)

        rng = random.Random(42)
        samples = sorted(reduction(rng.choices(values, k=len(values))) for _ in range(10000))
        result[field] = {
            "reduction_pct": reduction(values),
            "bootstrap95_pct": [samples[249], samples[9749]],
            "lower_count": sum(a > b for a, b in values),
        }
    return result


def verify(folder):
    manifest = read(folder / "manifest.json")
    data = {arm: [] for arm in ARMS}
    for case in manifest["cases"]:
        prompts = set()
        for arm in ARMS:
            path = folder / case["id"] / arm
            trace = read(path / "trace.json")
            prompts.add(trace["prompt"])
            row = trace["result"]
            checks = check_outputs(case, path)
            usage = trace["api_usage"]
            if (
                checks != row["checks"]
                or all(c["passed"] for c in checks) != row["artifact_correct"]
                or not valid_protocol(trace["messages"])
                or any(u["status"] == 200 and u["prompt_tokens"] is None for u in usage)
            ):
                raise ValueError((case["id"], arm))
            data[arm].append(
                {
                    **{k: row[k] for k in ("id", *FIELDS)},
                    "first_input": usage[0]["prompt_tokens"],
                    "http_errors": len(row["api_errors"]),
                }
            )
        if len(prompts) != 1:
            raise ValueError("unpaired prompts")
    totals = {}
    for arm, rows in data.items():
        totals[arm] = {k: sum(r[k] for r in rows) for k in (*FIELDS, "http_errors")}
        totals[arm].update(
            mean_seconds=mean(r["seconds"] for r in rows),
            median_seconds=median(r["seconds"] for r in rows),
            failures=[r["id"] for r in rows if not r["success"]],
        )
        totals[arm]["seconds"] = round(totals[arm]["seconds"], 3)
    comparisons = {
        f"{a}_to_{b}": paired(data[a], data[b])
        for a, b in [
            ("base", "both"),
            ("base", "schema"),
            ("base", "pace"),
            ("pace", "both"),
            ("schema", "both"),
        ]
    }
    return {
        **{k: manifest[k] for k in ("model", "workers", "arms", "sources")},
        "totals": totals,
        "comparisons": comparisons,
        "tasks": data,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    report = verify(args.folder)
    write_json(args.folder / "verified.json", report)
    print(json.dumps([report["totals"], report["comparisons"]], indent=2))
