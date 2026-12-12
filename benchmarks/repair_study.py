"""Paired live CSV delivery study. Only synthetic fixtures and scripted approvals."""

import argparse
import csv
import json
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from datetime import datetime
from unittest.mock import patch

from benchmarks.ablation import archive
from benchmarks.run_metrics import (
    ROOT,
    MeteredLLM,
    check_outputs,
    credentials,
    fixture_cases,
    run_case,
    valid_protocol,
    write_json,
)
from fill_agent.config import Settings
from fill_agent.verification import Delivery

ARMS = ("base", "verify", "repair")
FAULTS = {
    "T01": "extra",
    "T02": "missing",
    "T03": "duplicate",
    "T04": "extra",
    "T05": "missing",
    "T06": "duplicate",
    "T18": "duplicate",
    "T20": "duplicate",
}


class StudyClient(MeteredLLM):
    fault = None
    injected = False

    def chat(self, *args, **kwargs):
        reply = super().chat(*args, **kwargs)
        for call in reply.get("tool_calls") or []:
            fn = call["function"]
            if (
                not self.fault
                or self.injected
                or fn["name"] not in ("export_result", "export_merged")
            ):
                continue
            params = json.loads(fn["arguments"])
            if fn["name"] == "export_merged":
                fields = params["output_fields"]
                if self.fault == "missing":
                    fields.pop()
                else:
                    fields.insert(0, "竞赛名称" if self.fault == "duplicate" else "extra_col")
            else:
                sql = params["sql"].strip().rstrip(";")
                if self.fault == "missing":
                    sql = f"SELECT 1 AS missing_col FROM ({sql})"
                elif self.fault == "duplicate":
                    sql = f"SELECT *, 1 AS repeated, 2 AS repeated FROM ({sql})"
                else:
                    sql = f"SELECT *, 1 AS extra_col FROM ({sql})"
                params["sql"] = sql
            fn["arguments"] = json.dumps(params, ensure_ascii=False)
            self.injected = True
        return reply


def unchecked(self, file_path, header, rows, sources=None):
    # Reproduce the previous direct writer inside the isolated fixture directory only.
    with open(file_path, "w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)


def block(job):
    folder, case, index, fault = job
    path = folder / (("fault-" if fault else "clean-") + case["id"])
    path.mkdir()
    client = StudyClient(*credentials(ROOT / ".env"))
    try:
        offset = index % 3
        for arm in ARMS[offset:] + ARMS[:offset]:
            work = path / "work"
            client.fault = fault
            client.injected = False
            outputs = {s["file"]: {"columns": s["columns"]} for s in case["outputs"]}
            with ExitStack() as stack:
                if arm == "base":
                    stack.enter_context(patch.object(Delivery, "publish", unchecked))
                    stack.enter_context(patch.object(Delivery, "before_stop", return_value=None))
                settings = Settings(max_export_repairs=0 if arm == "verify" else 2)
                result, _ = run_case(case, work, client, settings=settings, outputs=outputs)
            write_json(work / "injection.json", {"fault": fault, "injected": client.injected})
            archive(work, path / arm)
            print(
                path.name,
                arm,
                result["success"],
                result["verification_errors"],
                result["input_tokens"],
                flush=True,
            )
            if not result["input_tokens"]:
                raise RuntimeError("No measured API usage")
    finally:
        client.close()


def summarize(folder):
    cases = json.loads((folder / "cases.json").read_text("utf8"))
    rows = []
    for fault in (False, True):
        for case in cases:
            if fault and case["id"] not in FAULTS:
                continue
            prompts = set()
            for arm in ARMS:
                path = folder / (("fault-" if fault else "clean-") + case["id"]) / arm
                trace = json.loads((path / "trace.json").read_text("utf8"))
                prompts.add(trace["prompt"])
                info = json.loads((path / "injection.json").read_text("utf8"))
                r = trace["result"]
                if (
                    check_outputs(case, path) != r["checks"]
                    or not valid_protocol(trace["messages"])
                    or info["injected"] != fault
                    or not r["input_tokens"]
                ):
                    raise ValueError((path, "unverified trace"))
                exports = [
                    e for e in trace["tools"] if e["name"] in ("export_result", "export_merged")
                ]
                rows.append(
                    {
                        "arm": arm,
                        **info,
                        **{
                            k: r[k]
                            for k in (
                                "id",
                                "success",
                                "artifact_correct",
                                "normal_termination",
                                "todos_complete",
                                "verification_errors",
                                "input_tokens",
                                "output_tokens",
                                "seconds",
                                "api_requests",
                                "tool_calls",
                            )
                        },
                        "export_calls": len(exports),
                        "first_export_written": bool(
                            exports and exports[0]["result"].startswith(("已导出", "已合并导出"))
                        ),
                        "http_errors": len(r["api_errors"]),
                        "wrong_files": sum(
                            not c["passed"] and (path / c["file"]).exists() for c in r["checks"]
                        ),
                    }
                )
            if len(prompts) != 1:
                raise ValueError("different prompts")
    write_json(folder / "verified.json", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    folder = ROOT / "benchmarks/results" / datetime.now().strftime("repair-%Y%m%d-%H%M%S")
    print(folder.name, flush=True)
    cases, _ = fixture_cases(folder / "fixtures")
    write_json(folder / "cases.json", cases)
    jobs = [(folder, c, i, FAULTS[c["id"]]) for i, c in enumerate(cases) if c["id"] in FAULTS]
    jobs.extend((folder, c, i, None) for i, c in enumerate(cases))
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(block, jobs))
    summarize(folder)
