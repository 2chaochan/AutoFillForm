"""OpenAI 兼容模型客户端：请求、限流重试与响应格式转换。"""

import time
from typing import Dict, List, Optional

from openai import OpenAI


class LLMClient:
    """LLM 客户端：封装 OpenAI 兼容 API 调用"""

    def __init__(self, api_key: str, base_url: str, model: str):
        """
        初始化 LLM 客户端。

        Args:
            api_key:  API Key（硅基流动 / 本地 vLLM 均可）
            base_url: OpenAI 兼容接口地址
            model:    模型名称（如 zai-org/GLM-4.5-Air）
        """
        self.model = model
        self.client = OpenAI(api_key=api_key, base_url=base_url)

    def chat(
        self, messages: List[Dict], tools: Optional[List[Dict]] = None, tool_choice: str = "auto"
    ) -> Dict:
        """
        发送对话请求，返回响应。只干一件事：发请求、拿模型返回结果，把 Pydantic 对象转成干净字典返回给上层，仅此而已。

        Args:
            messages: 对话历史（标准 OpenAI 消息格式）
            tools:    可用工具的 JSON Schema 列表（可选）

        Returns:
            {
                "content": str | None,       # LLM 的文本回复（可能有也可能没有）
                "tool_calls": list | None,   # 工具调用列表（如果 LLM 决定调用工具）
                "finish_reason": str         # 结束原因："stop" / "tool_calls" / "length"
            }
        OpenAI 兼容协议里，finish_reason 常见就三种：
        | 值 | 含义 | 状态 |
        | --- | --- | --- |
        | stop | 模型正常说完了，自然结束 | 正常 |
        | tool_calls | 模型正常输出了完整的工具调用 | 正常 |
        | length | 输出达到了max_tokens上限，被强制截断，内容不完整 | 异常终止 |

        Raises:
            Exception: API 调用失败时抛出，由 Agent Loop 捕获处理
        """
        kwargs: Dict = {
            "model": self.model,
            "messages": messages,
            "max_tokens": 2048,
            "frequency_penalty": 0.3,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice

        # ===== 429 限流自动重试 =====
        # 硅基流动有 TPM（每分钟 token 数）限制，多轮工具调用后容易触发
        # 遇到 429 时等待后自动重试，最多重试 3 次
        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = self.client.chat.completions.create(**kwargs)
                break
            except Exception as e:
                error_str = str(e)
                # 检测是否为 429 限流错误
                if "429" in error_str or "rate" in error_str.lower() or "tpm" in error_str.lower():
                    if attempt < max_retries - 1:
                        wait = (attempt + 1) * 5
                        print(
                            f"\n[限流] API 限流，等待 {wait} 秒后重试（第 {attempt + 1}/{max_retries} 次）..."
                        )
                        time.sleep(wait)
                        continue
                    else:
                        print(f"\n[限流] 已重试 {max_retries} 次，仍然限流，放弃。")
                        raise
                # 非 429 错误，直接抛出
                raise

        # kwargs语法，把字典解包，把字典里每一个 key‑value，拆成函数的命名参数传入，等价于：client.chat.completions.create(model=self.model,messages=messages,tools=tools)，函数调用语法参数名不能带引号
        # self.client是self.client = OpenAI(api_key=api_key, base_url=base_url)
        # OpenAI() 相当于造一台 "对讲机"，client = 这台对讲机，response = 服务器传回的完整回复数据包

        # 防御性检查：API 可能返回空 choices（对话过长、限流等）
        if not response.choices:
            raise Exception(f"API 返回空 choices 列表，可能是上下文过长。response: {response}")

        choice = response.choices[0]
        msg = choice.message

        # 将 OpenAI 响应对象转换为普通字典
        # tool_calls 是自定义对象，需要手动提取字段
        tool_calls = None
        if msg.tool_calls:
            tool_calls = [
                {
                    "id": tool_call.id,
                    "type": "function",
                    "function": {
                        "name": tool_call.function.name,
                        # tool_call.function.arguments：SDK已完成HTTP响应顶层JSON解析，此处拿到的是Python字符串，不是字典；字符串内部才是参数的JSON‑object文本
                        # "arguments"对应的值是调用这个工具所需要的全部入参，以 JSON 文本的形式打包成一个字符串，llm提供的工具调用参数是一个 JSON 字符串，llm 解析后传给 agent loop，agent loop 再把这个 JSON 字符串解析成字典，传给工具函数
                        "arguments": tool_call.function.arguments,
                    },
                }
                for tool_call in msg.tool_calls
            ]
        # for tool_call in msg.tool_calls列表推导式，tool_calls就是一个字典列表，手动构建字典供 Agent Loop 使用，方便后续判断调用哪个工具

        return {
            "content": msg.content,
            "tool_calls": tool_calls,
            "total_tokens": getattr(getattr(response, "usage", None), "total_tokens", 0),
            "finish_reason": choice.finish_reason,
        }
