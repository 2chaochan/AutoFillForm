"""Per-run read loop detection and soft landing for workbook tasks."""

import json
import time
from collections import deque


class ExecutionGuard:
    def __init__(self, settings):
        self.settings = settings
        self.history = deque(maxlen=6)
        self.start = time.monotonic()
        self.tokens = 0
        self.calls = 0
        self.alerts = []
        self.reserve = False

    def exhausted(self):
        return (
            self.calls >= self.settings.max_tool_calls
            or self.tokens >= self.settings.max_task_tokens
            or time.monotonic() - self.start >= self.settings.max_task_seconds
        )

    def reminder(self, remaining, pending):
        self.reserve = False
        if not pending or not self.settings.reserve_delivery:
            return None
        pressure = max(
            self.calls / self.settings.max_tool_calls,
            self.tokens / self.settings.max_task_tokens,
            (time.monotonic() - self.start) / self.settings.max_task_seconds,
        )
        self.reserve = remaining <= 3 or pressure >= 0.90
        if self.reserve or remaining in (5, 9) or pressure >= 0.75:
            return (
                f"剩余 {remaining} 轮，尚未交付 {pending}。优先 write_workbook，"
                "连续区域用一个相对公式填充。不要重复探索或只更新 Todo。证据不足时明确说明，禁止编造。"
            )
        return None

    def check(self, name, args):
        if self.exhausted():
            return "执行预算耗尽。"
        self.calls += 1
        if name in {"import_excel", "write_workbook", "task", "ask_user"}:
            self.history.clear()
        if name not in {"read_range", "execute_sql", "list_tables"}:
            return None
        key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        self.history.append(key)
        if self.reserve:
            self.alerts.append("reserved")
            return "已进入交付预留轮次，停止探索。请根据现有证据写入或报告缺失信息。"
        if self.settings.detect_loops:
            recent = list(self.history)
            for n in (1, 2):
                if (
                    len(recent) >= 3 * n
                    and recent[-n:] == recent[-2 * n : -n] == recent[-3 * n : -2 * n]
                ):
                    self.alerts.append("loop")
                    return "检测到重复只读调用，已拦截。请复用之前的结果或更换方案。"
        return None
