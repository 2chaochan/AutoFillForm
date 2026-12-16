"""Frozen, stratified Verified development baseline. Run with python -m benchmarks.baseline."""

import hashlib
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from unittest.mock import patch

from benchmarks.verified import PROJECT, MeteredLLM, credentials, inventory, predict, write_json
from fill_agent.tools import ToolManager


def select(cases):
    ids = []
    for level, n in [("Cell", 34), ("Sheet", 16)]:
        group = [k for k, (t, _, _) in cases.items() if t["instruction_type"].startswith(level)]
        ids.extend(
            sorted(group, key=lambda k: hashlib.sha256(("AutoFillForm-v1:" + k).encode()).digest())[
                :n
            ]
        )
    return ids


def run(job):
    folder, key, task, source = job
    client = MeteredLLM(*credentials(PROJECT / ".env"))
    client.begin(key)
    calls = Counter()
    errors = []
    execute = ToolManager.execute

    def measured(manager, name, args):
        calls[name] += 1
        result = execute(manager, name, args)
        if name == "write_workbook" and not result.startswith("已写入"):
            errors.append(result[:500])
        return result

    replies = []
    chat = client.chat

    def capture(*args, **kwargs):
        reply = chat(*args, **kwargs)
        replies.append(reply)
        return reply

    client.chat = capture
    error = None
    start = time.monotonic()
    dest = folder / key
    try:
        with patch.object(ToolManager, "execute", measured):
            predict(task["instruction"], source, dest, client)
    except Exception as exc:
        error = type(exc).__name__
    finally:
        client.close()
    events = client.events
    row = dict(
        id=key,
        level=task["instruction_type"].split("-")[0],
        seconds=round(time.monotonic() - start, 3),
        tools=calls,
        write_errors=len(errors),
        output=(dest / "result.xlsx").exists(),
        exception=error,
        last_finish=replies[-1]["finish_reason"] if replies else None,
        requests=len(events),
        http_errors=sum(e["status"] >= 400 for e in events),
        input_tokens=sum(e["prompt_tokens"] or 0 for e in events),
        output_tokens=sum(e["completion_tokens"] or 0 for e in events),
    )
    write_json(dest / "trace.json", dict(row=row, events=events, errors=errors, replies=replies))
    print(key, row["output"], row["input_tokens"], row["http_errors"], flush=True)
    if not row["input_tokens"]:
        raise RuntimeError("No usage. Check transport.")
    return row


if __name__ == "__main__":
    cases = inventory()
    ids = select(cases)
    folder = PROJECT / "benchmarks/results" / datetime.now().strftime("baseline-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    print(folder.name, flush=True)
    write_json(folder / "ids.json", ids)
    write_json(
        folder / "manifest.json",
        dict(
            model=credentials(PROJECT / ".env")[2],
            workers=8,
            sources={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for sub in ("benchmarks", "benchmarks/probes", "fill_agent")
                for p in (PROJECT / sub).glob("*.py")
            },
        ),
    )
    with ProcessPoolExecutor(8) as pool:
        rows = list(pool.map(run, [(folder, k, *cases[k][:2]) for k in ids]))
    write_json(folder / "live.json", rows)
