import copy
from unittest.mock import Mock

import pytest

from fill_agent.context_compact import ContextCompactor


def tool_group(prefix, count=1, content="result"):
    ids = [f"{prefix}-{index}" for index in range(count)]
    return [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": "execute_sql",
                        "arguments": '{"sql":"SELECT 1"}',
                    },
                }
                for call_id in ids
            ],
        },
        *[{"role": "tool", "tool_call_id": call_id, "content": content} for call_id in ids],
    ]


def history():
    return [
        {"role": "system", "content": "system rules"},
        {"role": "user", "content": "first request"},
        *tool_group("first", 2),
        {"role": "assistant", "content": "first finished"},
        {"role": "user", "content": "second request"},
        *tool_group("second", 3),
        {"role": "user", "content": "continue"},
    ]


def assert_valid_tool_protocol(messages):
    pending = set()
    for message in messages:
        if message["role"] == "tool":
            assert message["tool_call_id"] in pending, "orphan or duplicate tool result"
            pending.remove(message["tool_call_id"])
        else:
            assert not pending, "tool results missing before next message"
            if message["role"] == "assistant":
                pending = {call["id"] for call in message.get("tool_calls", [])}
    assert not pending, "tool calls without results"


@pytest.mark.parametrize("mode", ["normal", "reactive"])
@pytest.mark.parametrize("keep_recent", [1, 2, 3, 4, 5, 7, 10])
def test_cuts_keep_complete_tool_groups_and_original_history(mode, keep_recent):
    messages = history()
    before = copy.deepcopy(messages)
    compactor = ContextCompactor(keep_recent + 2, 1000)
    compactor.reactive_keep_recent = keep_recent
    llm = Mock()
    llm.chat.return_value = {"content": "earlier history summary"}

    result = (
        compactor.compact(messages, llm)
        if mode == "normal"
        else compactor.reactive_compact(messages, llm)
    )

    assert_valid_tool_protocol(result)
    assert result[0] == messages[0]
    assert result[-1] == messages[-1]
    assert messages == before
    if mode == "normal":
        llm.chat.assert_not_called()
    result[0]["content"] = "changed copy"
    assert messages == before


@pytest.mark.parametrize("mode", ["normal", "reactive"])
def test_large_latest_group_may_exceed_message_count_but_remains_complete(mode):
    messages = [{"role": "system", "content": "system"}, *tool_group("large", 12)]
    compactor = ContextCompactor(6, 1000)
    llm = Mock()

    result = (
        compactor.compact(messages, llm)
        if mode == "normal"
        else compactor.reactive_compact(messages, llm)
    )

    assert result == messages
    assert_valid_tool_protocol(result)
    llm.chat.assert_not_called()


def test_reactive_summary_receives_only_complete_removed_groups():
    messages = history()
    compactor = ContextCompactor(60, 1000)
    compactor.reactive_keep_recent = 2
    compactor._llm_summarize = Mock(return_value="summary")

    result = compactor.reactive_compact(messages, None)

    removed = compactor._llm_summarize.call_args.args[0]
    assert removed == messages[1:7]
    assert_valid_tool_protocol(removed)
    assert result[1] == {"role": "user", "content": "[Conversation history summary]: summary"}
    assert result[2:] == messages[7:]


@pytest.mark.parametrize("budget", [1, 5, 11, 50, 1000, 5000, 6000, 30000])
@pytest.mark.parametrize("mode", ["normal", "reactive"])
def test_result_budget_includes_notice_on_every_path(budget, mode):
    messages = [{"role": "system", "content": "system"}, *tool_group("long", content="中" * 40000)]
    before = copy.deepcopy(messages)
    compactor = ContextCompactor(60, budget)
    llm = Mock()

    result = (
        compactor.compact(messages, llm)
        if mode == "normal"
        else compactor.reactive_compact(messages, llm)
    )

    output = result[-1]
    assert 0 < len(output["content"]) <= budget
    assert output["tool_call_id"] == messages[-1]["tool_call_id"]
    if budget >= 11:
        assert "truncated" in output["content"]
    assert_valid_tool_protocol(result)
    assert messages == before
    llm.chat.assert_not_called()


@pytest.mark.parametrize("size", [999, 1000, 1001, 6000])
def test_budget_boundary_does_not_change_short_results_or_enlarge_long_results(size):
    messages = [
        {"role": "system", "content": "system"},
        *tool_group("boundary", content="x" * size),
    ]
    messages[-1]["name"] = "execute_sql"
    compactor = ContextCompactor(60, 1000)

    result = compactor.compact(messages, None)

    assert len(result[-1]["content"]) <= 1000
    assert result[-1]["name"] == "execute_sql"
    if size <= 1000:
        assert result == messages
    else:
        assert result[-1]["content"].startswith("x")
        assert "truncated" in result[-1]["content"]


def test_micro_compaction_notice_also_obeys_small_budget():
    messages = [{"role": "system", "content": "system"}]
    for index in range(8):
        messages.extend(tool_group(str(index), content="x" * 6000))
    compactor = ContextCompactor(60, 10)

    result = compactor.compact(messages, None)

    assert_valid_tool_protocol(result)
    assert all(len(message["content"]) <= 10 for message in result if message["role"] == "tool")


def test_summary_failure_still_preserves_protocol_and_result_budget():
    messages = history()
    for message in messages:
        if message["role"] == "tool":
            message["content"] = "x" * 6000
    compactor = ContextCompactor(60, 1000)
    llm = Mock()
    llm.chat.side_effect = RuntimeError("summary service unavailable")

    result = compactor.reactive_compact(messages, llm)

    assert_valid_tool_protocol(result)
    assert "摘要生成失败" in result[1]["content"]
    assert all(len(message["content"]) <= 1000 for message in result if message["role"] == "tool")


def test_compaction_is_safe_to_repeat():
    messages = history()
    compactor = ContextCompactor(6, 1000)
    llm = Mock()
    llm.chat.return_value = {"content": "summary"}

    normal = compactor.compact(messages, llm)
    reactive = compactor.reactive_compact(normal, llm)
    repeated = compactor.compact(reactive, llm)

    assert_valid_tool_protocol(normal)
    assert_valid_tool_protocol(reactive)
    assert_valid_tool_protocol(repeated)
    assert repeated[0] == messages[0]
    assert repeated[-1] == messages[-1]


def test_main_agent_context_error_retry_uses_valid_bounded_history(tmp_path, monkeypatch):
    from dataclasses import replace

    from fill_agent.agent import FillAgent
    from fill_agent.config import Settings

    requests = []
    summaries = []

    def chat(messages, tools=None, tool_choice="auto"):
        assert_valid_tool_protocol(messages)
        if tools is None:
            summaries.append(messages)
            return {"content": "summary"}
        requests.append(copy.deepcopy(messages))
        if len(requests) == 1:
            raise RuntimeError("context limit exceeded")
        return {"content": "done", "tool_calls": [], "finish_reason": "stop"}

    llm = Mock()
    llm.chat.side_effect = chat
    settings = replace(
        Settings(), memory_dir=str(tmp_path / "memory"), compact_max_tool_result_chars=1000
    )
    agent = FillAgent(
        "test",
        "https://example.com/v1",
        "test",
        str(tmp_path / "db"),
        2,
        "system",
        settings=settings,
        llm_client=llm,
    )
    agent.messages = history()
    for message in agent.messages:
        if message["role"] == "tool":
            message["content"] = "x" * 6000
    agent.tools._todo_list = [{"status": "completed"}]
    monkeypatch.setattr("fill_agent.agent.time.sleep", lambda _: None)
    monkeypatch.setattr(agent, "_extract_memories", lambda: None)

    agent.run("current request")

    assert agent.messages[-1]["content"] == "done"
    assert len(requests) == 2
    assert len(summaries) == 1
    assert all(
        len(message["content"]) <= 1000 for message in requests[-1] if message["role"] == "tool"
    )


def test_subagent_context_error_retry_uses_valid_bounded_history():
    from fill_agent.subagent import Subagent

    requests = []
    summaries = []

    def chat(messages, tools=None, tool_choice="auto"):
        assert_valid_tool_protocol(messages)
        if tools is None:
            summaries.append(messages)
            return {"content": "summary"}
        requests.append(copy.deepcopy(messages))
        if len(requests) <= 2:
            calls = tool_group(str(len(requests)), count=2)[0]["tool_calls"]
            return {"content": None, "tool_calls": calls, "finish_reason": "tool_calls"}
        if len(requests) == 3:
            raise RuntimeError("context limit exceeded")
        return {"content": "done", "tool_calls": [], "finish_reason": "stop"}

    llm = Mock()
    llm.chat.side_effect = chat
    tools = Mock()
    tools.schemas = [{"type": "function", "function": {"name": "execute_sql"}}]
    tools.execute.return_value = "x" * 6000
    agent = Subagent(llm, tools, max_iterations=3)
    agent.compactor = ContextCompactor(60, 1000)

    assert agent.run("query") == "done"

    assert len(requests) == 4
    assert len(summaries) == 1
    assert tools.execute.call_count == 4
    assert all(
        len(message["content"]) <= 1000 for message in requests[-1] if message["role"] == "tool"
    )
