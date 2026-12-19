import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from benchmarks.baseline import inventory, run, select, write_json

if __name__ == "__main__":
    folder = Path(sys.argv[1]).resolve()
    ids = json.loads((folder / "ids.json").read_text())
    cases = inventory()
    if ids != select(cases):
        raise ValueError("Task selection changed")
    todo = []
    for k in ids:
        path = folder / k
        if path.exists():
            trace = json.loads((path / "trace.json").read_text("utf8"))
            if trace["events"] or trace["replies"]:
                continue
            path.rename(folder / ("no-response-" + k))
            grades = folder / "grades.json"
            if grades.exists():
                data = json.loads(grades.read_text("utf8"))
                data.pop(k, None)
                write_json(grades, data)
        todo.append(k)
    print(todo, flush=True)
    with ProcessPoolExecutor(8) as pool:
        futures = [pool.submit(run, (folder, k, *cases[k][:2])) for k in todo]
        for fut in futures:
            fut.result()
    write_json(
        folder / "live.json",
        [json.loads((folder / k / "trace.json").read_text("utf8"))["row"] for k in ids],
    )
