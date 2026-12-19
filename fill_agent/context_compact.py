"""上下文压缩：历史截断、旧工具结果替换、结果预算与应急摘要。"""

import copy
import json
from typing import Dict, List


class ContextCompactor:
    """
    上下文压缩器：在每次调 LLM 前执行四层压缩管道。

    设计原则（与 s08 一致）：
    - 逐层升级：先便宜的（截断），再贵的（LLM 摘要）
    - reactive 兜底：API 报 token 超限时，激进压缩 + LLM 摘要
    """

    def __init__(self, max_messages, max_tool_result_chars, *, read_history_chars=6000):
        """
        初始化压缩器。

        Args:
            max_messages:          消息数超过此值触发 snip_compact
            max_tool_result_chars: tool result 超过此字符数触发截断
        """
        self.max_messages = max_messages
        self.max_tool_result_chars = max_tool_result_chars
        self.snip_keep_recent = max(1, max_messages - 2)
        self.reactive_keep_recent = 5
        self.micro_compact_threshold = 5000
        self.tool_preview_chars = 5000
        self.llm_summarize_compact = 500
        self.read_history_chars = read_history_chars
        self.task_index = None
        self.summary_tokens = 0

    def _pinned(self, messages, cut):
        i = self.task_index
        if i is not None and 0 < i < cut and messages[i].get("role") == "user":
            return [messages[i]]
        return []

    def compact(self, messages: List[Dict], llm) -> List[Dict]:
        """
        执行四层压缩管道（在每次调 LLM 前调用）。

        顺序：snip_compact -> micro_compact -> tool_result_budget
        （compact_history 只在 reactive 时才调，避免每轮都花 API 调用）

        Args:
            messages: 当前对话历史，字典列表
            llm:      LLMClient 实例（compact_history 需要调 LLM 生成摘要）

        Returns:
            压缩后的 messages
        """
        copy_messages = copy.deepcopy(messages)

        # L1: snip_compact — 消息数超限时截断中间消息
        if len(copy_messages) > self.max_messages:
            copy_messages = self._snip_compact(copy_messages)

        # L2: micro_compact — 旧 tool result 替换为占位符
        copy_messages = self._micro_compact(copy_messages)

        # L3: tool_result_budget — 超大 tool result 截断
        copy_messages = self._tool_result_budget(copy_messages)

        return copy_messages

    @staticmethod
    def _recent_start(messages: List[Dict], keep_recent: int) -> int:
        """为合法消息历史选择切点，保留 assistant 调用及紧邻的全部工具结果。

        消息数量是软阈值：切点落在多工具结果中间时，向前保留整个调用组。
        该方法保护现有调用配对，不负责修复输入历史本身的协议错误。
        """
        cut = max(1, len(messages) - keep_recent)
        while cut > 1 and messages[cut].get("role") == "tool":
            cut -= 1
        return cut

    def _snip_compact(self, messages: List[Dict]) -> List[Dict]:
        """
        L1 截断压缩：消息数超限时，保留 system + 最近 N 条，中间用占位符替代。

        策略（与 s08 一致）：
        - 保留 messages[0]（system prompt，不能丢）
        - 保留最近 keep_recent 条（当前正在处理的上下文）
        - 中间的全部用一条占位符消息替代
        """
        keep_recent = self.snip_keep_recent

        if len(messages) <= keep_recent + 1:
            return messages

        system_msg = messages[0]

        cut = self._recent_start(messages, keep_recent)
        if cut == 1:
            return messages  # 最近调用组已覆盖全部历史，无可丢弃的完整前缀。

        recent = messages[cut:]
        pinned = self._pinned(messages, cut)
        skipped = cut - 1 - len(pinned)
        if not skipped:
            return messages

        placeholder = {
            "role": "assistant",
            "content": f"[Earlier {skipped} messages snipped to save context space]",
        }

        return [system_msg, placeholder, *pinned, *recent]

    def _range_view(self, messages):
        """Pack read JSON losslessly first. Thin older results only under pressure."""
        if self.read_history_chars is None:
            return set()
        remaining = self.read_history_chars
        reads = []
        ranges = set()
        for i, msg in enumerate(messages):
            if msg.get("role") != "tool" or i == 0:
                continue
            # Match the adjacent assistant group, not globally reused call IDs.
            if messages[i - 1].get("role") != "tool":
                ranges = {
                    c.get("id")
                    for c in messages[i - 1].get("tool_calls") or []
                    if c.get("function", {}).get("name") == "read_range"
                }
            if msg.get("tool_call_id") not in ranges:
                continue
            raw = msg.get("content", "")
            try:
                data = json.loads(raw)
            except (ValueError, TypeError, RecursionError):
                continue
            if not isinstance(data, dict) or not isinstance(data.get("values"), list):
                continue
            packed = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            if len(packed) < len(raw):
                msg["content"] = packed
            reads.append((i, data))
        for i, data in reversed(reads[:-3]):
            text = messages[i]["content"]
            if len(text) > remaining:
                rows = data["values"]
                preview = {k: v for k, v in data.items() if k != "values"}
                preview.update(row_count=len(rows), omitted="按原参数 read_range 重读")
                if len(rows) > 2:
                    preview.update(first=rows[0], last=rows[-1])
                short = json.dumps(preview, ensure_ascii=False, separators=(",", ":"))
                if len(short) > max(512, remaining):
                    preview.pop("first", None)
                    preview.pop("last", None)
                    short = json.dumps(preview, ensure_ascii=False, separators=(",", ":"))
                if len(short) < len(text):
                    messages[i]["content"] = short
            remaining = max(0, remaining - len(messages[i]["content"]))
        return {i for i, _ in reads}

    def _micro_compact(self, messages: List[Dict]) -> List[Dict]:
        """
        L2 微压缩：把旧的 tool result 替换为占位符。

        OpenAI 格式适配：
        - tool result 是 {"role": "tool", "tool_call_id": "...", "content": "..."}
        - read_range 成功结果有独立预算，保留最近三次有效读取
        - 其他工具保留最近五条工具消息中的内容，旧大结果用占位符替换
        """
        # 找到所有 tool 消息的索引
        tool_indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]

        ranges = self._range_view(messages)

        # 保留最近五条 tool result 完整，其余压缩
        for i in tool_indices[:-5]:
            content = messages[i].get("content", "")
            if i not in ranges and len(content) > self.micro_compact_threshold:
                messages[i] = {
                    **messages[i],
                    "content": "[Earlier tool result compacted to save context space]",
                }

        return messages

    def _tool_result_budget(self, messages: List[Dict]) -> List[Dict]:
        """
        每条工具结果的字符上限，包含预览和截断提示；适用于常规和应急路径。

        预览最多 5000 字符，且先为提示预留预算。预算不足以容纳完整提示时，
        使用短提示并按预算截断。微压缩占位符也受相同上限约束。
        """
        for i, m in enumerate(messages):
            if m.get("role") == "tool":
                content = m.get("content", "")
                if len(content) > self.max_tool_result_chars:
                    notice = (
                        f"\n...[Full result ({len(content)} chars) truncated to save context space]"
                    )
                    if len(notice) >= self.max_tool_result_chars:
                        bounded_content = "[truncated]"[: self.max_tool_result_chars]
                    else:
                        preview_chars = min(
                            self.tool_preview_chars, self.max_tool_result_chars - len(notice)
                        )
                        bounded_content = content[:preview_chars] + notice
                    messages[i] = {
                        **m,
                        "content": bounded_content,
                    }

        return messages

    def reactive_compact(self, messages: List[Dict], llm) -> List[Dict]:
        """
        上下文超限时保留 system 和最近完整调用组，并摘要被移除的完整历史。

        最近 5 条是软阈值，不拆开 assistant 的工具调用及其结果。没有可移除的
        完整前缀时不调用摘要模型。所有返回路径均限制工具结果字符数，并保持
        原始消息历史不变；字符预算不等同于模型的 token 预算。
        """
        keep_recent = self.reactive_keep_recent
        messages = copy.deepcopy(messages)

        if len(messages) <= keep_recent + 1:
            return self._tool_result_budget(messages)

        cut = self._recent_start(messages, keep_recent)
        if cut == 1:
            return self._tool_result_budget(messages)

        system_msg = messages[0]
        old_messages = messages[1:cut]
        recent = messages[cut:]

        # 用 LLM 生成历史摘要
        summary = self._llm_summarize(old_messages, llm)
        summary_msg = {
            "role": "user",
            "content": f"[Conversation history summary]: {summary}",
        }

        return self._tool_result_budget(
            [system_msg, summary_msg, *self._pinned(messages, cut), *recent]
        )

    def _llm_summarize(self, old_messages: List[Dict], llm) -> str:
        """
        把一大段被裁剪掉的旧对话消息，整理成文本，调用大模型生成一段文字摘要，用来替代一大堆原始消息，减少 token 消耗
        调用 LLM 生成对话历史摘要。

        把旧消息拼接成文本，让 LLM 生成一份简要摘要，
        保留关键信息（执行了什么操作、结果如何、用户的核心需求）。

        Args:
            old_messages: 要摘要的旧消息列表
            llm:      LLMClient 实例

        Returns:
            摘要文本字符串
        """
        text_parts = []
        for m in old_messages:
            role = m.get("role", "unknown")
            content = m.get("content", "")
            if isinstance(content, str) and content:
                # 每条消息只取前 500 字符，避免摘要输入过长
                text_parts.append(f"[{role}]: {content[: self.llm_summarize_compact]}")

        if not text_parts:
            return "No history to summarize."

        text = "\n".join(text_parts)

        try:
            response = llm.chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "你是一个对话摘要助手。请用中文简要总结以下对话历史，"
                            "保留关键信息：执行了什么操作、结果如何、用户的核心需求。"
                            "摘要控制在 500 字以内。"
                        ),
                    },
                    {"role": "user", "content": text},
                ],
                None,
            )
            self.summary_tokens += response.get("total_tokens") or 0
            return response.get("content", "摘要生成失败")
        except Exception as e:
            print(f"[上下文压缩] 摘要生成失败: {e}")
            return "摘要生成失败，已跳过早期对话。"
