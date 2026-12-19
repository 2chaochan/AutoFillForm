"""Paired offline replay of initial-snapshot reads. No models, SQL, writes or gold."""

import json
from collections import Counter
from time import perf_counter

from openpyxl.utils import range_boundaries

from benchmarks.verified import PROJECT, write_json
from fill_agent.context_compact import ContextCompactor
from fill_agent.model_view import compact_schemas, scoped_schemas
from fill_agent.tools import TOOL_SCHEMAS
from fill_agent.workbook_reader import WorkbookReader

RUN = PROJECT / "benchmarks/results/baseline-20261219-220451"
REPORT = PROJECT / "docs/metrics/verified"


def measure(data, calls, cache):
    reader = WorkbookReader(cache=cache)
    reader.register(data)
    results = {}
    start = perf_counter()
    for index, args in calls:
        try:
            text = reader.read(**args)
        except (ValueError, KeyError, TypeError):
            continue
        if text.startswith("{"):
            results[index] = text
    reader.clear_cache()
    return results, reader.loads, perf_counter() - start


def replay(folder, reverse):
    replies = json.loads((folder / "trace.json").read_text("utf8"))["replies"]
    calls = []
    counts = Counter()
    for i, reply in enumerate(replies):
        for j, call in enumerate(reply.get("tool_calls") or []):
            fn = call["function"]
            if fn["name"] != "read_range":
                continue
            counts["reads"] += 1
            args = json.loads(fn["arguments"])
            if args.get("workbook_id") == "wb1":
                a, b, c, d = range_boundaries(args["region"])
                if (c - a + 1) * (d - b + 1) > 200:
                    counts["oversized"] += 1
                calls.append(((i, j), args))
    data = (folder / "input.xlsx").read_bytes()
    runs = {}
    for enabled in (reverse, not reverse):
        key = "cached" if enabled else "uncached"
        runs[key], counts[key + "_loads"], counts[key + "_seconds"] = measure(data, calls, enabled)
    assert runs["cached"] == runs["uncached"], folder.name
    results = runs["cached"]
    counts["initial"] = len(calls)
    counts["valid"] = len(results)
    # Project only observed reads. Each following tool turn sees earlier results.
    messages = [{"role": "system", "content": ""}]
    modes = {"original": None, "packed": 10**9, "budgeted": 6000}
    for i, reply in enumerate(replies):
        group = reply.get("tool_calls") or []
        if not group:
            continue
        counts["tool_turns"] += 1
        for name, budget in modes.items():
            view = ContextCompactor(60, 30000, read_history_chars=budget).compact(messages, None)
            texts = [m["content"] for m in view if m["role"] == "tool"]
            counts[name + "_chars"] += sum(map(len, texts))
            if name == "budgeted":
                counts["preview_occurrences"] += sum('"omitted":' in t for t in texts)
        chosen = [(call, results[i, j]) for j, call in enumerate(group) if (i, j) in results]
        if chosen:
            messages.append(dict(role="assistant", tool_calls=[c for c, _ in chosen]))
            messages.extend(dict(role="tool", tool_call_id=c["id"], content=t) for c, t in chosen)
    return counts


if __name__ == "__main__":
    rows = json.loads((REPORT / "phase1-comparison.json").read_text("utf8"))["tasks"]
    total = Counter()
    for i, row in enumerate(rows):
        total.update(replay(RUN / row["id"], bool(i % 2)))
    schemas = compact_schemas(TOOL_SCHEMAS)
    scoped = scoped_schemas(schemas, {}, {"export_result", "export_merged", "task", "ask_user"})
    for name, view in [("original", schemas), ("scoped", scoped)]:
        total[name + "_schema_chars"] = len(
            json.dumps(view, ensure_ascii=False, separators=(",", ":"))
        )
    print(total)
    write_json(REPORT / "phase2-cost.json", dict(run=RUN.name, tasks=len(rows), **total))
