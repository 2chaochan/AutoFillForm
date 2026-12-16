"""真实 API 评测：固定合成任务、产物判定、实际 usage 和同轨迹压缩回放。"""

import argparse
import builtins
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import time
import urllib.request
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
from dotenv import dotenv_values
from openai import OpenAI
from openpyxl import Workbook

from fill_agent.agent import FillAgent
from fill_agent.config import SYSTEM_PROMPT, Settings
from fill_agent.context_compact import ContextCompactor
from fill_agent.llm_client import LLMClient
from fill_agent.tools import TOOL_SCHEMAS, ToolManager

ROOT = Path(__file__).resolve().parents[1]


def credentials(path):
    content = path.read_text(encoding="utf-8-sig")
    if re.search(r"^\s*FILL_AGENT_", content, re.M):
        config = dotenv_values(stream=io.StringIO(content), interpolate=False)
        values = tuple(
            config.get(name)
            for name in ("FILL_AGENT_API_KEY", "FILL_AGENT_BASE_URL", "FILL_AGENT_MODEL")
        )
        if not all(isinstance(value, str) and value.strip() for value in values):
            raise ValueError(
                ".env 需要 FILL_AGENT_API_KEY、FILL_AGENT_BASE_URL 和 FILL_AGENT_MODEL"
            )
        return values
    key = re.search(r"\bsk-[A-Za-z0-9_-]+", content)
    endpoint = re.search(r"https?://[^\s\"']+", content)
    model = next(
        (
            re.split(r"\s*[:=：]\s*", line, maxsplit=1)[1].strip().strip("\"'")
            for line in content.splitlines()
            if re.match(r"^\s*model\s*[:=：]", line, re.I)
        ),
        None,
    )
    if not (key and endpoint and model):
        raise ValueError("凭据文件需要 model、sk- 密钥和 HTTP(S) 接口地址；内容不会输出")
    return key.group(0), endpoint.group(0).rstrip("/,，"), model


def write_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


class MeteredLLM(LLMClient):
    """沿用生产 chat()；评测传输显式关闭 DeepSeek thinking 并记录真实 usage。"""

    def __init__(self, key, endpoint, model):
        self.model = model
        self.events = []
        self.current_case = "probe"
        self.case_started = time.monotonic()
        self.case_start_event = 0
        self.http = httpx.Client(
            proxy=urllib.request.getproxies().get("https"),
            timeout=httpx.Timeout(60, connect=15),
            event_hooks={"response": [self.capture]},
        )
        self.client = OpenAI(api_key=key, base_url=endpoint, http_client=self.http, max_retries=1)
        create = self.client.chat.completions.create

        def configured_create(**kwargs):
            return create(**kwargs, extra_body={"thinking": {"type": "disabled"}})

        self.client.chat.completions.create = configured_create

    def capture(self, response):
        response.read()
        try:
            body = response.json()
        except ValueError:
            body = {}
        usage = body.get("usage", {})
        self.events.append(
            {
                "case": self.current_case,
                "status": response.status_code,
                "model": body.get("model"),
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "cached_tokens": usage.get("prompt_cache_hit_tokens", 0),
                "error_type": body.get("error", {}).get("type"),
            }
        )

    def begin(self, label):
        self.current_case = label
        self.case_started = time.monotonic()
        self.case_start_event = len(self.events)

    def chat(self, *args, **kwargs):
        if (
            time.monotonic() - self.case_started > 240
            or len(self.events) - self.case_start_event >= 40
        ):
            raise RuntimeError("evaluation request/time budget exceeded")
        return super().chat(*args, **kwargs)

    def close(self):
        self.client.close()


def make_workbook(path, sheets):
    if path.exists():
        return
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, columns, rows in sheets:
        sheet = workbook.create_sheet(name)
        sheet.append(columns)
        for row in rows:
            sheet.append(row)
    workbook.save(path)
    workbook.close()


def fixture_cases(folder):
    folder.mkdir(parents=True, exist_ok=True)
    departments = ["电信学部", "机电学院", "管理学院"]
    students = [
        {
            "学号": f"S{i:03}",
            "姓名": f"学生{i:03}",
            "学院": departments[(i - 1) % 3],
            "年级": str(2022 + ((i - 1) // 3) % 3),
            "成绩": str(60 + i * 7 % 41),
        }
        for i in range(1, 31)
    ]
    index = {row["学号"]: row for row in students}
    awards = {}
    for name, divisor in [("校赛获奖", 2), ("省赛获奖", 3)]:
        awards[name] = [
            {
                "学号": f"S{i:03}",
                "竞赛名称": "数学建模" if i % 4 else "电子设计",
                "奖项": ["一等奖", "二等奖", "三等奖"][(i // divisor) % 3],
            }
            for i in range(1, 31)
            if i % divisor == 0
        ]
    external = [
        {"学号": row["学号"], "姓名": row["姓名"], "学院": row["学院"], "奖项": "二等奖"}
        for i, row in enumerate(students, 1)
        if i % 5 == 0
    ]
    files = [folder / "学生名册.xlsx", folder / "获奖记录.xlsx", folder / "外部竞赛.xlsx"]
    headers = ["学号", "姓名", "学院", "年级", "成绩"]
    make_workbook(files[0], [("学生信息", headers, [[r[c] for c in headers] for r in students])])
    make_workbook(
        files[1],
        [
            (
                name,
                ["学号", "竞赛名称", "奖项"],
                [[r[c] for c in ["学号", "竞赛名称", "奖项"]] for r in rows],
            )
            for name, rows in awards.items()
        ],
    )
    make_workbook(
        files[2],
        [
            (
                "外部获奖",
                ["学号", "获奖学生", "所属学院", "获奖等级"],
                [[r[c] for c in ["学号", "姓名", "学院", "奖项"]] for r in external],
            )
        ],
    )
    cases = []

    def add(title, request, columns, rows, inputs=(0,), numeric=(), outputs=None):
        cases.append(
            {
                "id": f"T{len(cases) + 1:02}",
                "title": title,
                "request": request,
                "inputs": [str(files[i]) for i in inputs],
                "numeric": list(numeric),
                "outputs": outputs or [{"file": "result.csv", "columns": columns, "rows": rows}],
            }
        )

    def select(rows, columns):
        return [[str(row[column]) for column in columns] for row in rows]

    cols = ["学号", "姓名"]
    add(
        "单条件筛选",
        "筛选学院为电信学部的学生。",
        cols,
        select([r for r in students if r["学院"] == "电信学部"], cols),
    )
    cols = ["学号", "姓名", "年级"]
    add(
        "年级筛选",
        "筛选年级为2023的学生。",
        cols,
        select([r for r in students if r["年级"] == "2023"], cols),
    )
    cols = ["学号", "姓名", "成绩"]
    add(
        "多条件筛选",
        "筛选电信学部且年级为2024的学生。",
        cols,
        select([r for r in students if r["学院"] == "电信学部" and r["年级"] == "2024"], cols),
    )
    add(
        "分组计数",
        "统计每个学院的学生人数。",
        ["学院", "人数"],
        [[d, str(sum(r["学院"] == d for r in students))] for d in departments],
        numeric=["人数"],
    )
    add(
        "分组均值",
        "统计每个学院的平均成绩，保留两位小数。",
        ["学院", "平均成绩"],
        [
            [
                d,
                f"{sum(int(r['成绩']) for r in students if r['学院'] == d) / sum(r['学院'] == d for r in students):.2f}",
            ]
            for d in departments
        ],
        numeric=["平均成绩"],
    )
    add(
        "Top5",
        "找出成绩最高的5名学生。",
        cols,
        select(sorted(students, key=lambda r: int(r["成绩"]), reverse=True)[:5], cols),
    )
    add(
        "数值条件",
        "筛选成绩大于等于90的学生。",
        cols,
        select([r for r in students if int(r["成绩"]) >= 90], cols),
    )
    add(
        "空结果导出",
        "筛选学院为测试不存在学院的学生。即使没有匹配记录，也要导出只有表头的CSV。",
        ["学号", "姓名"],
        [],
    )
    add(
        "年级计数",
        "统计每个年级的学生人数。",
        ["年级", "人数"],
        [[g, str(sum(r["年级"] == g for r in students))] for g in ["2022", "2023", "2024"]],
        numeric=["人数"],
    )
    add(
        "分组最大值",
        "统计每个学院的最高成绩。",
        ["学院", "最高成绩"],
        [[d, str(max(int(r["成绩"]) for r in students if r["学院"] == d))] for d in departments],
        numeric=["最高成绩"],
    )
    cols = ["学号", "竞赛名称", "奖项"]
    add(
        "获奖等级筛选",
        "仅查询校赛获奖表中的一等奖记录。",
        cols,
        select([r for r in awards["校赛获奖"] if r["奖项"] == "一等奖"], cols),
        inputs=(1,),
    )
    joined = [{**index[r["学号"]], **r} for r in awards["校赛获奖"]]
    cols = ["学号", "姓名", "学院", "奖项"]
    add(
        "跨文件关联",
        "通过学号关联学生信息和校赛获奖记录，补全姓名及学院。",
        cols,
        select(joined, cols),
        inputs=(0, 1),
    )
    add(
        "关联后分组",
        "通过学号关联学生信息与校赛获奖表，按学院统计校赛获奖记录数量，字段名为获奖次数。",
        ["学院", "获奖次数"],
        [[d, str(sum(r["学院"] == d for r in joined))] for d in departments],
        inputs=(0, 1),
        numeric=["获奖次数"],
    )
    all_awards = awards["校赛获奖"] + awards["省赛获奖"]
    winners = {r["学号"] for r in all_awards}
    cols = ["学号", "姓名"]
    add(
        "反向关联",
        "找出既没有校赛获奖记录，也没有省赛获奖记录的学生。",
        cols,
        select([r for r in students if r["学号"] not in winners], cols),
        inputs=(0, 1),
    )
    cols = ["学号", "姓名", "奖项"]
    add(
        "关联后筛选",
        "通过学号关联学生信息与校赛获奖表，仅保留年级为2023的获奖记录。",
        cols,
        select([r for r in joined if r["年级"] == "2023"], cols),
        inputs=(0, 1),
    )
    counts = Counter(r["学号"] for r in all_awards)
    add(
        "合并计数",
        "合并校赛与省赛的全部获奖记录，按学号统计获奖次数，重复获奖需要累计。",
        ["学号", "获奖次数"],
        [[s, str(counts[s])] for s in sorted(counts)],
        inputs=(1,),
        numeric=["获奖次数"],
    )
    cols = ["学号", "姓名", "学院", "奖项"]
    add(
        "异构字段映射",
        "查询外部获奖表，将获奖学生映射为姓名、所属学院映射为学院、获奖等级映射为奖项。",
        cols,
        select(external, cols),
        inputs=(2,),
    )
    add(
        "多表合并导出",
        "将校赛获奖、省赛获奖合并为一个CSV，竞赛名称列使用工作表名（校赛获奖/省赛获奖），不要用源数据中的竞赛名称字段；保留全部记录。",
        ["竞赛名称", "学号", "奖项"],
        [[name, r["学号"], r["奖项"]] for name, rows in awards.items() for r in rows],
        inputs=(1,),
    )
    outputs = [
        {
            "file": f"department_{i}.csv",
            "columns": ["学号", "姓名"],
            "rows": select([r for r in students if r["学院"] == d], ["学号", "姓名"]),
        }
        for i, d in enumerate(departments[:2], 1)
    ]
    add(
        "分别导出",
        "将电信学部和机电学院的学生分别导出，电信学部用department_1.csv，机电学院用department_2.csv。",
        [],
        [],
        outputs=outputs,
    )
    rows = [
        [name, r["学号"], index[r["学号"]]["姓名"], index[r["学号"]]["学院"], r["奖项"]]
        for name, values in awards.items()
        for r in values
    ]
    rows.extend([["外部获奖", *row] for row in select(external, ["学号", "姓名", "学院", "奖项"])])
    add(
        "三源异构合并",
        "将校赛获奖、省赛获奖、外部获奖三张表合并为一个CSV，通过学生信息补全姓名和学院，并统一外部表字段名。竞赛名称使用工作表名，保留全部记录。",
        ["竞赛名称", "学号", "姓名", "学院", "奖项"],
        rows,
        inputs=(0, 1, 2),
    )
    return cases, {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


def normalize(value, column, numeric):
    value = str(value).strip()
    return str(Decimal(value).normalize()) if column in numeric else value


def check_outputs(case, folder):
    checks = []
    for spec in case["outputs"]:
        path = folder / spec["file"]
        check = {"file": spec["file"], "passed": False}
        if not path.exists():
            check["reason"] = "missing output"
        else:
            try:
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.reader(stream))
                columns = spec["columns"]
                actual = Counter(
                    tuple(normalize(v, c, case["numeric"]) for v, c in zip(row, columns))
                    for row in rows[1:]
                    if len(row) == len(columns)
                )
                expected = Counter(
                    tuple(normalize(v, c, case["numeric"]) for v, c in zip(row, columns))
                    for row in spec["rows"]
                )
                check.update(
                    {
                        "passed": bool(rows)
                        and rows[0] == columns
                        and actual == expected
                        and all(len(r) == len(columns) for r in rows[1:]),
                        "actual_rows": len(rows) - 1,
                        "expected_rows": len(spec["rows"]),
                    }
                )
            except (ValueError, ArithmeticError, OSError) as exc:
                check["reason"] = type(exc).__name__
        checks.append(check)
    return checks


def run_case(case, folder, llm, *, settings=None, outputs=None):
    folder.mkdir(parents=True, exist_ok=True)
    prompt = "导入这些Excel文件：" + "、".join(case["inputs"]) + "。" + case["request"]
    for output in case["outputs"]:
        prompt += f" 输出文件为 {folder / output['file']}，表头及顺序严格为 {output['columns']}。"
    prompt += "请实际执行导入、SQL查询及CSV导出，使用todo_write管理任务，导出成功后完成清单。不要添加额外字段。"
    events, answers = [], []
    original_execute, original_input = ToolManager.execute, builtins.input
    capture = io.StringIO()
    allowed_outputs = {(folder / spec["file"]).resolve() for spec in case["outputs"]}
    allowed_inputs = {Path(path).resolve() for path in case["inputs"]}

    def execute(manager, name, arguments):
        if name == "write_workbook":
            return "CSV 评测禁止 XLSX 写入"
        if name in {"import_excel", "export_result", "export_merged"}:
            path = Path(arguments.get("file_path", "")).resolve()
            if path not in (allowed_inputs if name == "import_excel" else allowed_outputs):
                result = "错误: 评测仅允许访问本任务指定的输入输出文件。"
                events.append({"name": name, "arguments": arguments, "result": result})
                return result
        result = original_execute(manager, name, arguments)
        events.append({"name": name, "arguments": arguments, "result": result})
        return result

    def answer(question):
        if "确认导入" in question or "确认导出" in question or "是否覆盖" in question:
            value = "y"
        elif "是否允许用NULL" in question:
            value = "n"
        else:
            value = (
                "按原始需求执行："
                + case["request"]
                + "；导出到指定文件，按要求合并或分别导出，不新增字段。"
            )
        answers.append({"question": question, "answer": value})
        return value

    settings = replace(settings or Settings(), memory_dir=str(folder / "memory"))
    llm.begin(case["id"])
    started = time.monotonic()
    old_cwd = Path.cwd()
    exception = None
    agent = None
    try:
        os.chdir(folder)
        ToolManager.execute = execute
        builtins.input = answer
        with contextlib.redirect_stdout(capture):
            agent = FillAgent(
                "evaluation-injected-client",
                "https://example.com/v1",
                llm.model,
                str(folder / "task.db"),
                20,
                SYSTEM_PROMPT,
                settings=settings,
                llm_client=llm,
            )
            agent.run(prompt, outputs=outputs)
    except Exception as exc:
        exception = type(exc).__name__
    finally:
        ToolManager.execute = original_execute
        builtins.input = original_input
        os.chdir(old_cwd)
    logs = capture.getvalue()
    checks = check_outputs(case, folder)
    names = {event["name"] for event in events}
    artifact_ok = all(check["passed"] for check in checks)
    tool_chain_ok = {"import_excel", "execute_sql"}.issubset(names) and bool(
        names & {"export_result", "export_merged"}
    )
    terminated = exception is None and not any(
        marker in logs
        for marker in [
            "[交付失败]",
            "[API 调用失败]",
            "[警告] 已达到最大迭代次数",
            "[警告] LLM 输出达到长度上限",
        ]
    )
    todos_complete = (
        agent is not None
        and bool(agent.tools._todo_list)
        and all(item["status"] == "completed" for item in agent.tools._todo_list)
    )
    usages = llm.events[llm.case_start_event :]
    result = {
        "id": case["id"],
        "title": case["title"],
        "success": artifact_ok and tool_chain_ok and terminated and todos_complete,
        "artifact_correct": artifact_ok,
        "tool_chain_ok": tool_chain_ok,
        "normal_termination": terminated,
        "todos_complete": todos_complete,
        "checks": checks,
        "exception": exception,
        "verification_errors": agent.tools.delivery.errors if agent else [],
        "seconds": round(time.monotonic() - started, 3),
        "tool_calls": len(events),
        "api_requests": len(usages),
        "input_tokens": sum(x.get("prompt_tokens") or 0 for x in usages),
        "output_tokens": sum(x.get("completion_tokens") or 0 for x in usages),
        "api_errors": [x for x in usages if x["status"] >= 400],
    }
    write_json(
        folder / "trace.json",
        {
            "prompt": prompt,
            "messages": agent.messages if agent else [],
            "tools": events,
            "human_inputs": answers,
            "api_usage": usages,
            "result": result,
        },
    )
    (folder / "console.log").write_text(logs, encoding="utf-8")
    return result, agent.messages if agent else []


def valid_protocol(messages):
    pending = set()
    for message in messages:
        if message["role"] == "tool":
            if message["tool_call_id"] not in pending:
                return False
            pending.remove(message["tool_call_id"])
        else:
            if pending:
                return False
            pending = {call["id"] for call in message.get("tool_calls", [])}
    return not pending


def replay_tokens(histories, llm, folder):
    combined, pairs = [], []
    compactor = ContextCompactor(60, 30000)
    for number, messages in enumerate(histories, 1):
        if not messages or not valid_protocol(messages):
            raise ValueError(f"invalid saved history for task {number}")
        if not combined:
            combined.append(messages[0])
        combined.extend(messages[1:])
        if number not in {4, 8, 12, 16, 20}:
            continue
        original = json.loads(json.dumps(combined))
        # 不同会话的调用 ID 加上全局序号，避免回放时发生跨会话 ID 冲突。
        mapping = {}
        for i, message in enumerate(original):
            for call in message.get("tool_calls", []):
                old = call["id"]
                call["id"] = f"replay_{i}_{old}"
                mapping[old] = call["id"]
            if message["role"] == "tool":
                message["tool_call_id"] = mapping[message["tool_call_id"]]
        original.append({"role": "user", "content": "无需执行任何工具，请仅回复OK。"})
        compressed = compactor.compact(original, llm)
        assert valid_protocol(original) and valid_protocol(compressed)
        counts = {}
        for label, replay in [("baseline", original), ("compressed", compressed)]:
            llm.begin(f"replay_{number}_{label}")
            response = llm.client.chat.completions.create(
                model=llm.model,
                messages=replay,
                tools=TOOL_SCHEMAS,
                tool_choice="none",
                max_tokens=8,
                frequency_penalty=0.3,
            )
            if response.usage is None:
                raise ValueError("API omitted usage; token reduction cannot be measured")
            counts[label] = response.usage.prompt_tokens
        pair = {
            "tasks_accumulated": number,
            "raw_messages": len(original),
            "compressed_messages": len(compressed),
            "baseline_input_tokens": counts["baseline"],
            "compressed_input_tokens": counts["compressed"],
            "reduction_percent": 100
            * (counts["baseline"] - counts["compressed"])
            / counts["baseline"],
        }
        pairs.append(pair)
        write_json(folder / "token_replay.json", pairs)
        print(
            f"REPLAY {number}: {pair['reduction_percent']:.2f}% ({counts['baseline']} -> {counts['compressed']})",
            flush=True,
        )
    return pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, default=ROOT / ".env")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--resume", type=Path)
    args = parser.parse_args()
    key, endpoint, model = credentials(args.credentials)
    run_id = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d-%H%M%S")
    folder = (args.resume or ROOT / "benchmarks" / "results" / run_id).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    cases, hashes = fixture_cases(folder / "fixtures")
    cases = cases[: args.limit]
    manifest = {
        "evaluation_script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "source_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "model": model,
        "endpoint": endpoint,
        "thinking": "disabled (evaluation transport override)",
        "temperature": "provider default",
        "max_iterations": 20,
        "scripted_human_approval": True,
        "case_count": len(cases),
        "fixture_sha256": hashes,
        "cases": cases,
    }
    write_json(folder / "manifest.json", manifest)
    (ROOT / "benchmarks" / "results" / "latest.txt").write_text(str(folder), encoding="utf-8")
    print(f"RUN {folder.name}: model={model}, cases={len(cases)}, thinking=disabled", flush=True)
    llm = MeteredLLM(key, endpoint, model)
    results, histories = [], []
    try:
        for case in cases:
            case_folder = folder / case["id"]
            trace = case_folder / "trace.json"
            if args.resume and trace.exists():
                saved = json.loads(trace.read_text(encoding="utf-8"))
                result, messages = saved["result"], saved["messages"]
            else:
                result, messages = run_case(case, case_folder, llm)
            results.append(result)
            histories.append(messages)
            write_json(folder / "task_results.json", results)
            print(
                f"{case['id']}: success={result['success']} artifact={result['artifact_correct']} calls={result['api_requests']} input={result['input_tokens']} seconds={result['seconds']}",
                flush=True,
            )
        pairs = replay_tokens(histories, llm, folder) if len(cases) == 20 else []
        summary = {
            "run": folder.name,
            "source_commit": manifest["source_commit"],
            "model": model,
            "mode": manifest["thinking"],
            "tasks": len(results),
            "strict_successes": sum(r["success"] for r in results),
            "artifact_successes": sum(r["artifact_correct"] for r in results),
            "task_success_percent": 100 * sum(r["success"] for r in results) / len(results),
            "input_tokens": sum(r["input_tokens"] for r in results),
            "output_tokens": sum(r["output_tokens"] for r in results),
            "task_seconds": sum(r["seconds"] for r in results),
            "token_replay_pairs": pairs,
        }
        if pairs:
            summary["mean_input_token_reduction_percent"] = sum(
                p["reduction_percent"] for p in pairs
            ) / len(pairs)
            summary["weighted_input_token_reduction_percent"] = 100 * (
                1
                - sum(p["compressed_input_tokens"] for p in pairs)
                / sum(p["baseline_input_tokens"] for p in pairs)
            )
        write_json(folder / "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=True), flush=True)
    finally:
        llm.close()


if __name__ == "__main__":
    main()
