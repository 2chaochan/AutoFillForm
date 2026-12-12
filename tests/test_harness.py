from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from fill_agent.agent import FillAgent
from fill_agent.config import SYSTEM_PROMPT, Settings
from fill_agent.context_compact import ContextCompactor
from fill_agent.hooks import HookRegistry, permission_hook
from fill_agent.memory import MemoryManager
from fill_agent.skill_loader import SkillLoader
from fill_agent.subagent import Subagent
from fill_agent.tools import ToolManager


def make_agent(tmp_path, llm):
    settings = replace(Settings(), memory_dir=str(tmp_path / "memory"))
    return FillAgent(
        "test",
        "https://example.com/v1",
        "test",
        str(tmp_path / "db"),
        2,
        SYSTEM_PROMPT,
        settings=settings,
        llm_client=llm,
    )


def test_agent_hooks_are_isolated(tmp_path):
    first = make_agent(tmp_path / "one", Mock())
    second = make_agent(tmp_path / "two", Mock())
    first.tools._todo_list = [{"status": "pending"}]
    assert second.hooks.trigger("Stop", second.messages) is None
    assert first.hooks.trigger("Stop", first.messages)
    assert first._stop_nudge_count == 1
    assert second._stop_nudge_count == 0


def test_hook_short_circuit():
    registry = HookRegistry()
    later = Mock()
    registry.register("PreToolUse", lambda block: "blocked")
    registry.register("PreToolUse", later)
    assert registry.trigger("PreToolUse", object()) == "blocked"
    later.assert_not_called()


def test_export_cancelled_by_user(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "n")
    result = permission_hook(
        SimpleNamespace(name="export_result", input={"sql": "SELECT 1", "file_path": "x.csv"})
    )
    assert "取消" in result


def test_agent_text_response_and_reset(tmp_path, monkeypatch):
    llm = Mock()
    llm.chat.return_value = {"content": "你好", "tool_calls": [], "finish_reason": "stop"}
    agent = make_agent(tmp_path, llm)
    monkeypatch.setattr("fill_agent.agent.time.sleep", lambda _: None)
    monkeypatch.setattr(agent, "_extract_memories", lambda: None)
    agent.run("你好")
    assert agent.messages[-1]["content"] == "你好"
    agent.reset()
    assert len(agent.messages) == 1 and agent.messages[0]["role"] == "system"


def test_subagent_query_and_shared_export_permission(tmp_path, monkeypatch):
    tools = ToolManager(str(tmp_path / "db"), restricted=True)
    tools.execute = Mock(return_value="查询完成")
    llm = Mock()
    llm.chat.side_effect = [
        {
            "content": None,
            "tool_calls": [
                {
                    "id": "1",
                    "type": "function",
                    "function": {"name": "execute_sql", "arguments": '{"sql":"SELECT 1"}'},
                },
                {
                    "id": "2",
                    "type": "function",
                    "function": {
                        "name": "export_result",
                        "arguments": '{"sql":"SELECT 1","file_path":"x.csv"}',
                    },
                },
            ],
        },
        {"content": "完成", "tool_calls": []},
    ]
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert Subagent(llm, tools, max_iterations=2).run("查询") == "用户取消了导出操作。"
    assert llm.chat.call_count == 1
    tools.execute.assert_called_once_with("execute_sql", {"sql": "SELECT 1"})


def test_compaction_preserves_source_and_tool_pair():
    messages = [{"role": "system", "content": "system"}]
    for i in range(5):
        messages.extend(
            [
                {"role": "assistant", "tool_calls": [{"id": str(i)}]},
                {"role": "tool", "tool_call_id": str(i), "content": "x" * 100},
            ]
        )
    compacted = ContextCompactor(6, 1000).compact(messages, None)
    assert len(compacted) < len(messages)
    assert compacted[0] == messages[0]
    assert len(messages) == 11
    for idx, message in enumerate(compacted):
        if message["role"] == "tool":
            assert compacted[idx - 1]["tool_calls"][0]["id"] == message["tool_call_id"]


def test_bundled_skills_from_different_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    skills = SkillLoader(Settings().skills_dir)
    assert set(skills.list_skills()) == {"sql_guide", "export_guide", "import_guide", "merge_guide"}
    assert "SQL" in skills.load_skill("sql_guide")


def test_memory_survives_recreation(tmp_path):
    memory = MemoryManager(str(tmp_path))
    memory._save_memory("preference", "字段偏好", "学号", "保留前导零")
    memory._update_index()
    restored = MemoryManager(str(tmp_path))
    assert "字段偏好" in restored.get_memory_index()
    assert restored._load_all_memories()[0]["value"] == "学号"
