"""Paired 2x2 live harness experiment. Run via python -m benchmarks.ablation."""

import argparse
import hashlib
import json
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from benchmarks.run_metrics import (
    ROOT,
    MeteredLLM,
    credentials,
    fixture_cases,
    run_case,
    write_json,
)
from fill_agent.config import Settings

ARMS = {
    "base": (False, False),
    "schema": (True, False),
    "pace": (False, True),
    "both": (True, True),
}


def archive(work, target):
    # Windows indexers can briefly hold a handle after writing trace.json.
    for attempt in range(6):
        try:
            work.rename(target)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.1 * 2**attempt)


def run_block(folder, case, index):
    # run_case changes cwd and input; never share an interpreter between concurrent cases.
    block = folder / case["id"]
    block.mkdir()
    llm = MeteredLLM(*credentials(ROOT / ".env"))
    try:
        order = list(ARMS)
        offset = index % len(order)
        for arm in order[offset:] + order[:offset]:
            schema, pace = ARMS[arm]
            settings = Settings(compact_tool_schemas=schema, pace_requests=pace)
            work = block / "work"
            result, _ = run_case(case, work, llm, settings=settings)
            archive(work, block / arm)
            print(
                case["id"],
                arm,
                result["success"],
                result["input_tokens"],
                result["seconds"],
                len(result["api_errors"]),
                flush=True,
            )
            if not result["input_tokens"]:
                raise RuntimeError("No measured input tokens; check service availability")
    finally:
        llm.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--limit", type=int, choices=range(1, 21), default=20)
    args = parser.parse_args()
    folder = ROOT / "benchmarks/results" / datetime.now().strftime("ablation-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    cases, hashes = fixture_cases(folder / "fixtures")
    sources = [*ROOT.joinpath("fill_agent").glob("*.py"), *Path(__file__).parent.glob("*.py")]
    write_json(
        folder / "manifest.json",
        {
            "arms": ARMS,
            "workers": args.workers,
            "model": credentials(ROOT / ".env")[2],
            "cases": cases[: args.limit],
            "fixtures": hashes,
            "sources": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
        },
    )
    print(folder.name, flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for future in as_completed(
            [pool.submit(run_block, folder, c, i) for i, c in enumerate(cases[: args.limit])]
        ):
            future.result()
    results = {
        arm: [
            json.loads((folder / c["id"] / arm / "trace.json").read_text("utf8"))["result"]
            for c in cases[: args.limit]
        ]
        for arm in ARMS
    }
    write_json(folder / "results.json", results)


if __name__ == "__main__":
    main()
