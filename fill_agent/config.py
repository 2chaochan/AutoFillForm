"""运行配置：从环境变量加载，启动时校验；系统提示词保持独立常量。"""

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from .prompts import SYSTEM_PROMPT as SYSTEM_PROMPT

COMPACT_MAX_MESSAGES = 60
COMPACT_MAX_TOOL_RESULT_CHARS = 30000
TODO_NAG_THRESHOLD = 3
MAX_STOP_NUDGES = 3
MEMORY_MAX_COUNT = 20
SUBAGENT_MAX_ITERATIONS = 30
SKILLS_DIR = str(Path(__file__).resolve().parent / "skills")
MEMORY_DIR = ".memory"


@dataclass(frozen=True)
class Settings:
    api_key: str = field(default="", repr=False)
    base_url: str = "https://api.openai.com/v1"
    model: str = "Qwen/Qwen2.5-72B-Instruct"
    db_path: str = "fill_agent.db"
    memory_dir: str = MEMORY_DIR
    skills_dir: str = SKILLS_DIR
    max_iterations: int = 80
    compact_max_messages: int = COMPACT_MAX_MESSAGES
    compact_max_tool_result_chars: int = COMPACT_MAX_TOOL_RESULT_CHARS
    todo_nag_threshold: int = TODO_NAG_THRESHOLD
    max_stop_nudges: int = MAX_STOP_NUDGES
    memory_max_count: int = MEMORY_MAX_COUNT
    subagent_max_iterations: int = SUBAGENT_MAX_ITERATIONS

    compact_tool_schemas: bool = True
    scope_workbook_tools: bool = True
    cache_workbook_reads: bool = True
    compact_read_history: bool = True
    read_history_chars: int = 6000
    pace_requests: bool = True
    max_export_repairs: int = 2
    detect_loops: bool = True
    reserve_delivery: bool = True
    max_tool_calls: int = 128
    max_task_tokens: int = 400000
    max_task_seconds: int = 600

    @classmethod
    def from_env(cls):
        values = {}
        for name, info in cls.__dataclass_fields__.items():
            value = os.environ.get("FILL_AGENT_" + name.upper())
            if value is not None:
                if isinstance(info.default, bool):
                    raw = value.strip().lower()
                    if raw not in {"true", "false", "1", "0"}:
                        raise ValueError(f"FILL_AGENT_{name.upper()} 需要 true/false 或 1/0")
                    value = raw in {"true", "1"}
                elif isinstance(info.default, int):
                    try:
                        value = int(value)
                    except ValueError as exc:
                        raise ValueError(f"FILL_AGENT_{name.upper()} 必须是整数") from exc
                values[name] = value
        return cls(**values)

    def validate(self):
        if self.api_key.strip().lower() in ("", "xxx", "your-api-key-here", "sk-your-api-key-here"):
            raise ValueError("请设置 FILL_AGENT_API_KEY（环境变量或 .env 文件）")
        url = urlparse(self.base_url)
        if url.scheme not in ("http", "https") or not url.netloc:
            raise ValueError("FILL_AGENT_BASE_URL 必须是有效的 HTTP(S) 地址")
        if not self.model.strip():
            raise ValueError("FILL_AGENT_MODEL 不能为空")
        for name in (
            "max_iterations",
            "max_tool_calls",
            "max_task_tokens",
            "max_task_seconds",
            "compact_max_messages",
            "compact_max_tool_result_chars",
            "read_history_chars",
            "todo_nag_threshold",
            "max_stop_nudges",
            "memory_max_count",
            "subagent_max_iterations",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"FILL_AGENT_{name.upper()} 必须大于 0")
        if self.max_export_repairs < 0:
            raise ValueError("FILL_AGENT_MAX_EXPORT_REPAIRS 不能为负")
        if self.compact_max_messages < 4:
            raise ValueError("FILL_AGENT_COMPACT_MAX_MESSAGES 必须至少为 4")
        if not Path(self.skills_dir).is_dir():
            raise ValueError(f"技能目录不存在: {self.skills_dir}")
        for name in ("db_path", "memory_dir"):
            if not getattr(self, name).strip():
                raise ValueError(f"FILL_AGENT_{name.upper()} 不能为空")
