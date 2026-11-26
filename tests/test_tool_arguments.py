import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from fill_agent.agent import FillAgent
from fill_agent.config import Settings
from fill_agent.subagent import Subagent
from fill_agent.tool_arguments import (
    ToolArgumentsError,
    parse_tool_arguments,
    validate_tool_arguments,
)
from fill_agent.tools import TOOL_SCHEMAS, ToolManager


@pytest.mark.parametrize("raw", ["[]", "null", "true", "42", '"text"', "{", "", None, {}, []])
def test_invalid_json_or_non_object_arguments_are_rejected(raw):
    with pytest.raises(ToolArgumentsError, match="修正参数"):
        parse_tool_arguments("execute_sql", raw, TOOL_SCHEMAS)


@pytest.mark.parametrize(
    "name, arguments",
    [
        ("import_excel", {"file_path": "input.xlsx"}),
        ("list_tables", {}),
        ("execute_sql", {"sql": "SELECT 1"}),
        ("export_result", {"sql": "SELECT 1", "file_path": "out.csv"}),
        (
            "export_merged",
            {
                "tables_queries": [{"table_name": "T", "sql": "SELECT 1"}],
                "output_fields": ["Name"],
                "file_path": "out.csv",
            },
        ),
        ("ask_user", {"question": "导出吗？"}),
        ("todo_write", {"todos": [{"content": "查询", "status": "pending"}]}),
        ("load_skill", {"skill_name": "sql_guide"}),
        ("task", {"description": "查询表格"}),
    ],
)
def test_valid_arguments_for_all_registered_tools_are_preserved(name, arguments):
    assert parse_tool_arguments(name, json.dumps(arguments), TOOL_SCHEMAS) == arguments


@pytest.mark.parametrize(
    "name, arguments, path",
    [
        ("execute_sql", {}, "arguments.sql"),
        ("execute_sql", {"sql": None}, "arguments.sql"),
        ("execute_sql", {"sql": 1}, "arguments.sql"),
        ("execute_sql", {"sql": ["SELECT 1"]}, "arguments.sql"),
        ("execute_sql", {"sql": "SELECT 1", "extra": 1}, "arguments.extra"),
        ("export_result", {"sql": "SELECT 1", "file_path": {}}, "arguments.file_path"),
        (
            "export_merged",
            {"tables_queries": None, "output_fields": [], "file_path": "x.csv"},
            "arguments.tables_queries",
        ),
        (
            "export_merged",
            {"tables_queries": [None], "output_fields": [], "file_path": "x.csv"},
            "arguments.tables_queries[0]",
        ),
        (
            "export_merged",
            {"tables_queries": [{"table_name": "T"}], "output_fields": [], "file_path": "x.csv"},
            "arguments.tables_queries[0].sql",
        ),
        (
            "export_merged",
            {"tables_queries": [{"sql": "SELECT 1"}], "output_fields": [], "file_path": "x.csv"},
            "arguments.tables_queries[0].table_name",
        ),
        (
            "export_merged",
            {
                "tables_queries": [{"table_name": "T", "sql": None}],
                "output_fields": [],
                "file_path": "x.csv",
            },
            "arguments.tables_queries[0].sql",
        ),
        (
            "export_merged",
            {"tables_queries": [], "output_fields": [False], "file_path": "x.csv"},
            "arguments.output_fields[0]",
        ),
        ("todo_write", {"todos": None}, "arguments.todos"),
        ("todo_write", {"todos": [None]}, "arguments.todos[0]"),
        (
            "todo_write",
            {"todos": [{"content": "查询", "status": "invalid"}]},
            "arguments.todos[0].status",
        ),
        ("todo_write", {"todos": [{"status": "pending"}]}, "arguments.todos[0].content"),
        (
            "todo_write",
            {"todos": [{"content": "查询", "status": "pending", "extra": 1}]},
            "arguments.todos[0].extra",
        ),
    ],
)
def test_schema_errors_include_precise_field_path(name, arguments, path):
    with pytest.raises(ToolArgumentsError) as exc:
        parse_tool_arguments(name, json.dumps(arguments), TOOL_SCHEMAS)
    assert path in str(exc.value)
    assert "修正参数" in str(exc.value)


def test_unknown_or_restricted_tools_are_rejected(tmp_path):
    tools = ToolManager(str(tmp_path / "db"), restricted=True)
    for name in ("unknown", "task", "load_skill", "todo_write"):
        with pytest.raises(ToolArgumentsError, match="不可用"):
            parse_tool_arguments(name, "{}", tools.schemas)


@pytest.mark.parametrize("arguments", [None, [], {"sql": None}, {"sql": "SELECT 1", "extra": 1}])
def test_direct_tool_execution_validates_before_running_handler(tmp_path, arguments):
    tools = ToolManager(str(tmp_path / "db"))
    handler = Mock(return_value="should not execute")
    tools._handlers["execute_sql"] = handler

    result = tools.execute("execute_sql", arguments)

    assert "工具参数无效" in result
    handler.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_invalid_todo_does_not_corrupt_existing_state(tmp_path):
    tools = ToolManager(str(tmp_path / "db"))
    previous = [{"content": "已存在的任务", "status": "pending"}]
    tools._todo_list = previous

    result = tools.execute("todo_write", {"todos": [None]})

    assert "工具参数无效" in result
    assert tools._todo_list is previous


def call(call_id, name, raw):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": raw}}


def response(calls=None):
    return {
        "content": "done" if calls is None else None,
        "tool_calls": calls or [],
        "finish_reason": "stop" if calls is None else "tool_calls",
    }


def agent_for(mode, tmp_path, monkeypatch, llm):
    permission = Mock(return_value=None)
    if mode == "main":
        monkeypatch.setattr("fill_agent.agent.permission_hook", permission)
        monkeypatch.setattr("fill_agent.agent.time.sleep", lambda _: None)
        settings = replace(Settings(), memory_dir=str(tmp_path / "memory"))
        agent = FillAgent(
            "test",
            "https://example.com/v1",
            "test",
            str(tmp_path / "db"),
            3,
            "system",
            settings=settings,
            llm_client=llm,
        )
        monkeypatch.setattr(agent, "_extract_memories", lambda: None)
        agent.tools._todo_list = [{"content": "done", "status": "completed"}]
    else:
        monkeypatch.setattr("fill_agent.subagent.permission_hook", permission)
        agent = Subagent(llm, ToolManager(str(tmp_path / "db"), restricted=True), max_iterations=3)
    agent.tools.execute = Mock(return_value="query succeeded")
    return agent, permission


@pytest.mark.parametrize("mode", ["main", "subagent"])
@pytest.mark.parametrize(
    "name, raw",
    [
        ("execute_sql", "[]"),
        ("execute_sql", "null"),
        ("execute_sql", "true"),
        ("execute_sql", "42"),
        ("execute_sql", '"text"'),
        ("execute_sql", '{"sql": null}'),
        ("execute_sql", "{}"),
        ("execute_sql", "{"),
        ("list_tables", "{"),
        (
            "export_merged",
            '{"tables_queries":[null],"output_fields":["Name"],"file_path":"out.csv"}',
        ),
        ("todo_write", '{"todos":[{"content":"query","status":"invalid"}]}'),
        ("unknown_tool", "{}"),
    ],
)
def test_agents_return_error_then_accept_model_correction(mode, name, raw, tmp_path, monkeypatch):
    llm = Mock()
    llm.chat.side_effect = [
        response([call("bad", name, raw)]),
        response([call("fixed", "execute_sql", '{"sql":"SELECT 1"}')]),
        response(),
    ]
    agent, permission = agent_for(mode, tmp_path, monkeypatch, llm)

    agent.run("query")

    assert llm.chat.call_count == 3
    second_request = llm.chat.call_args_list[1].args[0]
    assert second_request[-1]["role"] == "tool"
    assert second_request[-1]["tool_call_id"] == "bad"
    assert "修正参数" in second_request[-1]["content"]
    last_request = llm.chat.call_args_list[2].args[0]
    assert last_request[-1] == {
        "role": "tool",
        "tool_call_id": "fixed",
        "content": "query succeeded",
    }
    permission.assert_called_once()
    assert permission.call_args.args[0].input == {"sql": "SELECT 1"}
    agent.tools.execute.assert_called_once_with("execute_sql", {"sql": "SELECT 1"})


@pytest.mark.parametrize("mode", ["main", "subagent"])
def test_invalid_call_does_not_drop_other_results_in_same_model_turn(mode, tmp_path, monkeypatch):
    llm = Mock()
    llm.chat.side_effect = [
        response(
            [
                call("bad", "execute_sql", "null"),
                call("good", "execute_sql", '{"sql":"SELECT 1"}'),
            ]
        ),
        response(),
    ]
    agent, permission = agent_for(mode, tmp_path, monkeypatch, llm)

    agent.run("query")

    results = [
        message for message in llm.chat.call_args_list[1].args[0] if message["role"] == "tool"
    ]
    assert [item["tool_call_id"] for item in results] == ["bad", "good"]
    assert "工具参数无效" in results[0]["content"]
    assert results[1]["content"] == "query succeeded"
    permission.assert_called_once()
    agent.tools.execute.assert_called_once()


def test_validation_does_not_mutate_supplied_arguments():
    arguments = {"todos": [{"content": "query", "status": "pending"}]}
    before = json.dumps(arguments)

    validate_tool_arguments("todo_write", arguments, TOOL_SCHEMAS)

    assert json.dumps(arguments) == before
