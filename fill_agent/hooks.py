"""每个 Agent 独立持有生命周期钩子与交互权限检查。"""

import os
from typing import Callable, Optional

from .security import _is_safe_sql


class HookRegistry:
    def __init__(self):
        self.callbacks = {
            event: [] for event in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
        }

    def register(self, event: str, callback: Callable):
        self.callbacks[event].append(callback)

    def trigger(self, event: str, *args) -> Optional[str]:
        for callback in self.callbacks[event]:
            result = callback(*args)
            if result is not None:
                return result
        return None


def context_inject_hook(query: str) -> Optional[str]:
    """
    UserPromptSubmit 钩子：用户输入到达 LLM 前触发。

    可以在这里注入额外上下文（如当前数据库有哪些表）。
    目前只做日志记录，不注入额外内容。

    返回 None：不注入额外内容
    返回字符串：注入到 messages 里作为额外上下文
    """
    preview = query[:80]
    print(f"[HOOK] UserPromptSubmit | Query: {preview}...")
    return None


# ---- 2. PreToolUse 钩子：日志记录（执行前打印，与 s05 log_hook 一致）----
def log_hook(block) -> Optional[str]:
    """
    PreToolUse 钩子：工具执行前打印日志。

    在工具执行前，打印一条日志，记录模型准备调用什么工具。
    永远返回 None（不拦截执行）。

    用 block.name 访问工具名（SimpleNamespace 属性访问，比字典 ["name"] 更顺滑）
    """
    print(f"[HOOK] PreToolUse | {block.name}")
    return None


# ---- 3. PreToolUse 钩子：权限检查（对应 s03）----
def permission_hook(block) -> Optional[str]:
    """
    PreToolUse 钩子：工具执行前的权限检查。

    三道门管道（与 s03 一致）：
    - Gate 1 硬拒：SQL 出现 DROP/DELETE 等危险关键字 -> 直接拒绝
    - Gate 1b NULL检测：export_merged 的 SQL 里用 NULL AS 时 -> 问用户
    - Gate 2 路径确认：导出前确认路径，文件已存在 -> 问是否覆盖
    - Gate 3 导入确认：导入 Excel 前显示文件路径并确认

    返回 None：放行，工具正常执行
    返回字符串：拦截，该字符串作为工具执行结果返回给 LLM
    """
    # Gate 1: SQL 安全检查（硬拒）
    if block.name in ("execute_sql", "export_result"):
        sql = block.input.get("sql", "")
        if not _is_safe_sql(sql):
            return "错误: 仅允许执行SELECT查询语句，不能执行INSERT/UPDATE/DELETE/DROP等操作。"

    if block.name == "export_merged":
        tables_queries = block.input.get("tables_queries", [])
        for item in tables_queries:
            sql = item.get("sql", "")
            if not _is_safe_sql(sql):
                table_name = item.get("table_name", "未知表")
                return f"错误: 表 {table_name} 的SQL不安全，仅允许SELECT查询语句。"
            # Gate 1b: NULL AS 检测，字段缺失时必须问用户，不能擅自用NULL
            if "NULL AS" in sql.upper():
                table_name = item.get("table_name", "未知表")
                print(f"\n[权限确认] 表 {table_name} 的SQL中使用了 NULL AS 占位字段")
                print(f"SQL: {sql}")
                choice = input("是否允许用NULL替代缺失字段？[y/N] ").strip()
                if choice.lower() not in ("y", "yes"):
                    return f"用户不允许对表 {table_name} 使用NULL占位，请调用ask_user询问用户如何处理缺失字段。"

    # Gate 2: 导出路径确认 + 覆盖确认
    if block.name in ("export_result", "export_merged", "write_workbook"):
        file_path = block.input.get("file_path", "")
        print(f"\n[权限确认] 导出路径: {file_path}")
        choice = input("确认导出到此路径？[Y/n] ").strip()
        if choice.lower() in ("n", "no"):
            return "用户取消了导出操作。"
        # 文件已存在时再问是否覆盖
        if file_path and os.path.exists(file_path):
            print(f"[权限确认] 文件已存在: {file_path}")
            choice2 = input("文件已存在，是否覆盖？[y/N] ").strip()
            if choice2.lower() not in ("y", "yes"):
                return "用户取消了导出操作，文件未被覆盖。"

    # Gate 3: 导入前确认（用户确认）
    if block.name == "import_excel":
        file_path = block.input.get("file_path", "")
        print(f"\n[权限确认] 即将导入文件: {file_path}")
        choice = input("确认导入？[Y/n] ").strip()
        if choice.lower() in ("n", "no"):
            return "用户取消了导入操作。"

    return None


# ---- 4. PostToolUse 钩子：超大输出告警（与 s05 large_output_hook 一致）----
def large_output_hook(block, output: str) -> Optional[str]:
    """
    PostToolUse 钩子：工具执行后检测超大输出。

    如果工具返回的结果超过 10000 字符，打印警告。
    不拦截执行（始终返回 None）。

    用 block.name 访问工具名（SimpleNamespace）
    """
    if len(str(output)) > 10000:
        print(f"[HOOK] Large output from {block.name}: {len(str(output))} chars")
    return None


# ===== 改动：standalone 的 stop_nudge_hook 删除，移到 __init__ 里做闭包 =====
# 原因：stop_nudge_hook 需要读写 self._stop_nudge_count 和 self._max_stop_nudges，
# standalone 函数无法访问实例属性，之前用 global 变量解决，现在改为闭包捕获 self。
