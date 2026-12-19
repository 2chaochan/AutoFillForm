"""主 Agent 循环：协调模型、工具、实例钩子、任务提醒与记忆。"""

import json
import os
import time
from types import SimpleNamespace
from typing import Dict, List, Optional

from .config import Settings
from .context_compact import ContextCompactor
from .execution_guard import ExecutionGuard
from .hooks import HookRegistry, context_inject_hook, large_output_hook, log_hook, permission_hook
from .llm_client import LLMClient
from .memory import MemoryManager
from .model_view import compact_schemas, scoped_schemas
from .skill_loader import SkillLoader
from .tool_arguments import ToolArgumentsError, parse_tool_arguments
from .tools import ToolManager
from .verification import Delivery


class FillAgent:
    """填表助手 Agent：基于 Agent Loop 架构"""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        db_path: str,
        max_iterations: int,
        system_prompt: str,
        *,
        settings: Optional[Settings] = None,
        llm_client=None,
        unavailable_tools=(),
    ):
        """
        初始化 Agent。

        Args:
            api_key:        模型服务 API Key
            base_url:       OpenAI 兼容接口地址
            model:          模型名称
            db_path:        SQLite 数据库文件路径
            max_iterations: Agent Loop 最大迭代次数
            system_prompt:  系统提示词（定义 Agent 行为）
        """
        settings = settings or Settings()
        self.hooks = HookRegistry()
        self.llm = llm_client if llm_client is not None else LLMClient(api_key, base_url, model)

        # 启动时扫描 skills/ 目录，构建技能注册表
        # 技能目录（名称+描述）注入 SYSTEM，全文按需加载
        self.skill_loader = SkillLoader(settings.skills_dir)

        # 管理跨会话记忆，对话结束后自动提取记忆
        # 记忆索引注入 SYSTEM，具体记忆文件按需读取
        self.memory = MemoryManager(settings.memory_dir, settings.memory_max_count)

        # task 工具需要 llm_client 创建子Agent
        # load_skill 工具需要 skill_loader 加载技能全文
        self.tools = ToolManager(
            db_path,
            subagent_max_iterations=settings.subagent_max_iterations,
            llm_client=self.llm,
            skill_loader=self.skill_loader,
        )

        self.tools.reader.cache = settings.cache_workbook_reads
        self._unavailable_tools = frozenset(unavailable_tools)
        self._base_tools = (
            compact_schemas(self.tools.schemas)
            if settings.compact_tool_schemas
            else self.tools.schemas
        )
        self._model_tools = self._base_tools
        self.settings = settings
        self._max_export_repairs = settings.max_export_repairs
        self._pace_requests = settings.pace_requests
        self._last_request = None
        self.max_iterations = max_iterations

        # 基础提示词 + 技能目录 + 记忆索引，每次 reset 或记忆更新后重建
        self._base_system_prompt = system_prompt
        full_system_prompt = self._build_system_prompt()

        # 对话历史（跨多轮用户输入保持，Agent 能记住之前的操作）
        self.messages: List[Dict] = [{"role": "system", "content": full_system_prompt}]

        self._stop_nudge_count = 0
        self._max_stop_nudges = settings.max_stop_nudges
        self.rounds_since_todo = 0
        self._max_rounds_without_todo = settings.todo_nag_threshold
        self._force_tool_call = False

        # 在每次调 LLM 前执行四层压缩管道
        self.compactor = ContextCompactor(
            max_messages=settings.compact_max_messages,
            max_tool_result_chars=settings.compact_max_tool_result_chars,
            read_history_chars=settings.read_history_chars
            if settings.compact_read_history
            else None,
        )

        # 闭包内的 self 是 FillAgent 实例，可以读写 self._stop_nudge_count
        def stop_nudge_hook(messages: list) -> Optional[str]:
            """
            stop钩子逻辑：
            LLM 没输出 tool_call
            → stop_nudge_hook 检查 todo 列表
                ├─ todo 全部 completed → return None → LLM 正常退出 ✓
                ├─ 没有 todo（单步骤任务）→ return None → LLM 正常退出 ✓
                └─ 有未完成 todo → nudge
                    ├─ 第 1 次：tool_choice="auto"，温和提醒
                    ├─ 第 2 次：tool_choice="required"，强制调工具
                    │  → LLM 被迫调工具 → _force_tool_call=False, count=0
                    │  → 工具执行完，LLM 继续任务
                    └─ 第 3 次：放弃，return None → 退出

            nudge 1：count=0 → count<3 → 提醒，count 变 1
            nudge 2：count=1 → count<3 → 提醒 + force_tool_call=True，count 变 2
            nudge 3：count=2 → count<3 → 提醒 + force_tool_call=True，count 变 3
            nudge 4：count=3 → count>=3 → return None → 放弃，退出循环

            Stop 钩子：当 LLM 没有调用工具时，决定是退出还是注入提醒。

            Qwen2.5 有时候只说不做。但 nudge 前先检查 todo 列表：
            - 有未完成的 todo → 任务没做完 → nudge + 强制 tool_choice
            - 全部完成或没有 todo → 任务做完了 → 放行退出

            返回 None：退出 run()
            返回字符串：注入到 messages 里，继续循环
            """
            # 检查 todo 列表：有未完成项才 nudge
            # 检查 todo 列表：有未完成项才 nudge
            if self.tools._todo_list:
                has_incomplete = any(t.get("status") != "completed" for t in self.tools._todo_list)
                if not has_incomplete:
                    return None

            # 没有 todo list 时，检查最近是否有工具调用（任务进行中）
            if not self.tools._todo_list:
                if self.tools.delivery.contracts and not self.tools.delivery.pending:
                    return None
                # 检查最近 10 条消息里有没有 tool result
                recent_msgs = messages[-10:] if len(messages) > 10 else messages
                has_tool_result = any(m.get("role") == "tool" for m in recent_msgs)

                if has_tool_result and self._stop_nudge_count < self._max_stop_nudges:
                    # 任务进行中（有工具调用历史）但 LLM 不调工具了 → nudge
                    self._stop_nudge_count += 1
                    if self._stop_nudge_count >= 2:
                        self._force_tool_call = True
                    return (
                        "你必须立即调用工具执行下一步操作，不要只描述意图。"
                        "如果你正在更新任务清单，请调用 todo_write 工具，不要在文本中列状态。"
                    )
                # 没有近期工具调用（单步骤任务或闲聊），放行
                return None

            # 有未完成的任务，但 LLM 不调工具 → nudge
            if self._stop_nudge_count >= self._max_stop_nudges:
                return None
            self._stop_nudge_count += 1
            if self._stop_nudge_count >= 2:
                self._force_tool_call = True
            return "你必须立即调用工具执行下一步操作，不要只描述意图。如果你正在更新任务清单，请调用 todo_write 工具，不要在文本中列状态。"

        # ===== 注册全部 6 个钩子 (对应 s04/s05) =====
        # 前 5 个是 standalone 函数（不需要访问实例属性）
        # stop_nudge_hook 是闭包（通过闭包捕获 self，访问实例属性）
        self.hooks.register("UserPromptSubmit", context_inject_hook)
        self.hooks.register("PreToolUse", log_hook)
        self.hooks.register("PreToolUse", permission_hook)
        self.hooks.register("PostToolUse", large_output_hook)
        self.hooks.register("Stop", stop_nudge_hook)

    def _build_system_prompt(self) -> str:
        """
        构建动态系统提示词（Phase 2 新增，对应 s07 + s09）。

        组装顺序：
        1. 基础系统提示词（config.py 的 SYSTEM_PROMPT，核心规则）
        2. 技能目录（SkillLoader.get_catalog()，每技能约 100 tokens）
        3. 记忆索引（MemoryManager.get_memory_index()，约 200 tokens）

        对比 Phase 1：
        - Phase 1: SYSTEM_PROMPT 是全量硬编码，每次全量发送（约 2000 tokens）
        - Phase 2: SYSTEM_PROMPT 精简为核心规则（约 800 tokens）+ 技能目录（约 400 tokens）
                   + 记忆索引（约 200 tokens），详细规则按需加载

        每次调用时重新读取记忆索引，确保最新的记忆被注入。
        """
        prompt = self._base_system_prompt
        # 注入当前工作目录，让模型导出文件时知道往哪写
        prompt += f"\n\n## 当前工作目录\n导出CSV文件请放在此目录下: {os.getcwd()}\n"
        # 拼接技能目录（启动时扫描，内容不变）
        prompt += self.skill_loader.get_catalog()
        # 拼接记忆索引（每次调用时重新读取，包含最新记忆）
        prompt += self.memory.get_memory_index()
        return prompt

    def _extract_memories(self):
        """
        对话结束后提取记忆（Phase 2 新增，对应 s09）。

        流程：
        1. 调用 MemoryManager.extract_memories() 从对话历史中提取记忆
        2. extract_memories 内部已自动调用 _consolidate（超限才合并，否则直接返回）
        3. 如果提取到新记忆，更新系统提示词（注入新的记忆索引）

        调用时机：run() 正常退出时（LLM 返回纯文本，任务完成）
        不在 API 错误或 length 截断时调用（对话不完整）。

        记忆提取使用 LLM 分析对话，识别值得跨会话记忆的内容：
        - 用户偏好（字段映射习惯、常用导出路径）
        - 项目事实（表结构、字段含义）
        - 操作模式（典型查询模式、常见问题处理方式）
        """
        try:
            count = self.memory.extract_memories(self.messages, self.llm)
            if count > 0:
                # extract_memories 内部已自动调用 _consolidate，索引已是最新
                self.messages[0]["content"] = self._build_system_prompt()
        except Exception as e:
            print(f"[Memory] 记忆提取失败: {e}")

    def _chat(self, messages, tool_choice):
        # 主循环两次请求起点至少间隔 1 秒。模型生成和工具执行时间计入间隔。
        if self._pace_requests:
            if self._last_request is not None:
                remaining = 1.0 - (time.monotonic() - self._last_request)
                if remaining > 0:
                    time.sleep(remaining)
            self._last_request = time.monotonic()
        return self.llm.chat(messages, self._model_tools, tool_choice)

    def run(self, user_input: str, *, outputs=None):
        """
        处理一次用户输入，运行 Agent Loop 直到 LLM 停止调用工具。

        升级后的流程（与 s05 一致）：
        1. 将用户输入添加到对话历史
        2. UserPromptSubmit 钩子（可注入上下文）
        3. 进入循环：
           a. nag 检查（循环顶部，LLM 调用前）           <-- 与 s05 一致
           b. Context Compact（每次调 LLM 前压缩）
           c. 调用 LLM，获取回复（content + tool_calls）
              - API 超限时 reactive_compact 应急压缩
           d. 如果 LLM 没有 tool_calls：
              - 触发 Stop 钩子（nudge）
              - nudge 返回提醒 -> 注入 messages，继续循环
              - nudge 返回 None -> 打印回复，结束
           e. 如果 LLM 返回 tool_calls：
              - rounds_since_todo += 1（与 s05 第 534 行一致）
              - 将 assistant 消息加入历史
              - 逐个执行工具：
                - 用 SimpleNamespace 包装 block（与 s05 第 559 行一致）
                - PreToolUse 钩子（log + permission）
                - 执行工具
                - PostToolUse 钩子（large_output）
                - 如果是 todo_write，重置 rounds_since_todo（与 s05 第 587 行一致）
                - 结果加入历史
              - 回到步骤 a
        4. 如果达到最大迭代次数，停止并提示
        5. 对话结束后提取记忆 (Phase 2 新增，对应 s09)

        Phase 2 新增：
        - 步骤 5：对话结束后调用 _extract_memories()，从对话中提取值得记忆的内容
        - 记忆提取失败不影响主流程（try/except 保护）
        """

        # ---- 步骤 1：将用户输入添加到对话历史 ----
        # 不自动清空，保留对话历史，让ask_user等工具的上下文不丢失
        # 用户开始新任务时手动输入 reset 清空
        self._stop_nudge_count = 0
        self.guard = ExecutionGuard(self.settings)
        delivery = Delivery(outputs, self._max_export_repairs)
        self.tools.delivery = delivery
        self._model_tools = (
            scoped_schemas(self._base_tools, delivery.contracts, self._unavailable_tools)
            if self.settings.scope_workbook_tools
            else self._base_tools
        )
        self.compactor.task_index = len(self.messages)
        self.compactor.summary_tokens = 0
        self._force_tool_call = False
        if outputs:
            user_input += "\n导出约束：" + json.dumps(outputs, ensure_ascii=False)
        self.messages.append({"role": "user", "content": user_input})

        # ---- 步骤 2：UserPromptSubmit 钩子 (s04) ----
        # 可以在这里注入额外上下文（如当前数据库状态）
        # 目前注册了 context_inject_hook，只做日志记录
        prompt_modifier = self.hooks.trigger("UserPromptSubmit", user_input)
        if prompt_modifier:
            self.messages.append({"role": "user", "content": prompt_modifier})

        for step in range(self.max_iterations):
            if self.guard.exhausted():
                print("[任务停止] 执行预算耗尽。")
                return
            pending = [str(p) for p in delivery.pending if p.suffix.lower() == ".xlsx"]
            reminder = self.guard.reminder(self.max_iterations - step, pending)
            if not self._pace_requests:
                time.sleep(1)

            # ---- 步骤 3a：nag 检查（循环顶部，LLM 调用前，与 s05 第 475 行一致）----
            # 连续 N 轮没更新 todo_write 就注入提醒
            if (
                not reminder
                and (not delivery.contracts or delivery.pending or self.tools._todo_list)
                and self.rounds_since_todo >= self._max_rounds_without_todo
                and self.messages
            ):
                reminder = (
                    "<reminder>你必须调用 todo_write 工具来更新任务清单状态，"
                    "不要在文本回复中列出任务状态。"
                    "todo_write 工具的 todos 参数应包含完整的任务列表，"
                    "每项带 content 和 status 字段。</reminder>"
                )
                self.rounds_since_todo = 0

            # ---- 步骤 3b：Context Compact (s08) ----

            # self.messages 是完整原始记录（永久账本），compact 返回的是临时副本（只给 LLM 看的精简版）
            # 如果 self.messages = compact(...)，原始历史会被压缩副本永久覆盖，tool result 被替换成占位符后再也回不来
            llm_messages = self.compactor.compact(self.messages, self.llm)
            if reminder:
                llm_messages.append({"role": "user", "content": reminder})

            # ---- 步骤 3c：调用 LLM ----

            # 如果 nudge 触发了强制模式，用 tool_choice="required" 逼 LLM 输出 tool_call
            tool_choice = "required" if self._force_tool_call else "auto"
            try:
                response = self._chat(llm_messages, tool_choice)
            except Exception as e:
                # ---- Reactive Compact 应急压缩 (s08) ----
                # API 返回 token 超限时，激进压缩 + LLM 摘要，然后重试
                error_msg = str(e).lower()
                if "context" in error_msg or "token" in error_msg or "length" in error_msg:
                    print("\n[上下文压缩] 检测到 token 超限，执行应急压缩...")

                    before = self.compactor.summary_tokens
                    llm_messages = self.compactor.reactive_compact(self.messages, self.llm)
                    self.guard.tokens += self.compactor.summary_tokens - before
                    if self.guard.exhausted():
                        print("[任务停止] 摘要后执行预算耗尽。")
                        return
                    if reminder:
                        llm_messages.append({"role": "user", "content": reminder})
                    try:
                        response = self._chat(llm_messages, tool_choice)
                    except Exception as e2:
                        print(f"\n[API 调用失败] {e2}")
                        return
                else:
                    print(f"\n[API 调用失败] {e}")
                    return

            self.guard.tokens += response.get("total_tokens") or 0
            finish_reason = response["finish_reason"]
            content = response["content"]
            tool_calls = response["tool_calls"]

            # 处理输出长度超限，不是你代码里写的限制，是 API 服务端返回的状态：模型输出打到了最大 token 上限，被强制截断了，内容是残缺的。这时候继续往下跑一定会出问题，所以直接return 终止是合理的
            if finish_reason == "length":
                print("\n[警告] LLM 输出达到长度上限被截断，可能是上下文过长或输出内容过多。")
                print("建议：简化问题、或减少对话历史后重试。")
                return

            # ---- 步骤 3d：如果没有工具调用 ----
            # 通过 trigger_hooks 调用 Stop 钩子（nudge 再决定是否提醒）
            if not tool_calls:
                # 触发 Stop 钩子，传入 self.messages（与 s05 第 528 行 self.hooks.trigger("Stop", messages) 一致）
                force = delivery.before_stop()
                if delivery.stopped:
                    print("[交付失败] 仍有未验证的文件，请人工检查。")
                    return
                force = force or self.hooks.trigger("Stop", self.messages)
                if force:
                    # nudge 返回提醒，注入到 messages，继续循环
                    self.messages.append(
                        {
                            "role": "assistant",
                            "content": content or "",
                        }
                    )
                    self.messages.append({"role": "user", "content": force})
                    continue
                # 只展示通过交付检查的最终答复。
                if content:
                    print(f"\n[Agent] {content}")
                self.messages.append(
                    {
                        "role": "assistant",
                        "content": content or "",
                    }
                )

                # 只有正常退出（任务完成）才提取记忆，API错误和length截断不提取
                self._extract_memories()
                return

            # ---- 步骤 3e：LLM 返回了 tool_calls ----
            # 模型恢复调工具了，取消强制模式
            self._force_tool_call = False
            # rounds_since_todo += 1（与 s05 第 534 行一致：一次模型回复无论几个 tool_call，计数器只 +1）
            self.rounds_since_todo += 1

            # 将 assistant 消息（含 tool_calls）加入历史
            # content 可能为 None，转为空字符串以兼容 API 要求
            assistant_msg = {
                "role": "assistant",
                "content": content or "",
                "tool_calls": tool_calls,
            }
            self.messages.append(assistant_msg)

            # 有工具调用时重置 Stop nudge 计数（LLM 在调用工具，不需要 nudge）
            self._stop_nudge_count = 0

            # ---- 逐个执行工具调用 ----
            for tc in tool_calls:
                if delivery.stopped:
                    self.messages.append(
                        {"role": "tool", "tool_call_id": tc["id"], "content": "交付已停止。"}
                    )
                    continue
                name = tc["function"]["name"]
                args_str = tc["function"]["arguments"]

                # 参数必须先通过结构校验，才允许进入权限检查或执行工具。
                try:
                    arguments = parse_tool_arguments(name, args_str, self.tools.schemas)
                except ToolArgumentsError as exc:
                    result = str(exc)
                    print(f"[工具参数错误] {result}")
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": result,
                        }
                    )
                    continue

                # 打印工具调用信息
                args_display = json.dumps(arguments, ensure_ascii=False)
                print(f"\n[工具调用] {name}({args_display})")

                # ---- 用 SimpleNamespace 包装 block（与 s05 第 559 行一致）----
                # 适配器：让 hook 代码用 block.name / block.input 访问，不用改
                block = SimpleNamespace(name=name, input=arguments, id=tc["id"], type="tool_use")

                # ---- PreToolUse 钩子：log + 权限检查 (s03/s04) ----
                # trigger_hooks 返回 None 放行，返回字符串拦截
                # 先调 log_hook（打印日志，返回 None），再调 permission_hook（检查权限，可能拦截）
                blocked = self.guard.check(name, arguments) or self.hooks.trigger(
                    "PreToolUse", block
                )
                if blocked is not None:
                    # 钩子拦截了工具执行，blocked 字符串作为工具结果返回给 LLM
                    if (
                        name in ("export_result", "export_merged", "write_workbook")
                        and "用户取消" in blocked
                    ):
                        delivery.stopped = True
                    result = blocked
                    print(f"[工具拦截] {result}")
                else:
                    # 执行工具
                    try:
                        result = self.tools.execute(name, arguments)
                    except KeyboardInterrupt:
                        print("\n[用户中断] 工具执行被中断。")
                        return

                # ---- PostToolUse 钩子：超大输出告警 (s04) ----
                self.hooks.trigger("PostToolUse", block, result)

                # ---- s05: 如果调用了 todo_write，重置 nag 计数器（与 s05 第 587 行一致）----
                if name == "todo_write":
                    self.rounds_since_todo = 0

                # 打印结果预览（完整结果已发送给 LLM）
                preview = result[:500]
                if len(result) > 500:
                    preview += "\n...(结果已截断，完整结果已发送给LLM)"
                print(f"[工具结果] {preview}")

                # 将工具结果加入对话历史
                # 这是 Agent Loop 的关键：工具结果作为上下文回传给 LLM，
                # LLM 根据结果决定下一步操作
                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": result,
                    }
                )

            if delivery.stopped:
                print("[交付失败] 用户取消或修复预算耗尽，请人工检查。")
                return

        # ---- 达到最大迭代次数 ----
        print(f"\n[警告] 已达到最大迭代次数 ({self.max_iterations})，Agent 停止运行。")

        if delivery.pending:
            print("[交付失败] 仍有未验证的文件。")
            return
        # 对话虽然未正常完成，但可能包含有用的信息
        self._extract_memories()

    def reset(self):
        """
        清空对话历史（保留系统提示词）。

        Phase 2 改动：reset 后重建系统提示词，包含最新的技能目录和记忆索引。
        这样 Agent 即使清空了对话历史，仍然记得跨会话记忆中的用户偏好和项目事实。
        """
        self.tools.reader.reset()
        # 重建系统提示词（包含最新的记忆索引）
        self.messages = [{"role": "system", "content": self._build_system_prompt()}]
        # 重置所有计数器
        self._stop_nudge_count = 0
        self.rounds_since_todo = 0
        self._force_tool_call = False
        print("[对话已重置]（跨会话记忆已保留）")
