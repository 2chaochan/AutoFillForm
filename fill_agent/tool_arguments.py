"""工具参数的统一入口：解析 JSON，并验证项目使用的 Schema 子集。"""

import json
from typing import Dict, List


class ToolArgumentsError(ValueError):
    """可作为工具结果返回给模型的参数错误。"""


def _error(name: str, detail: str) -> ToolArgumentsError:
    return ToolArgumentsError(
        f"错误: 工具参数无效（{name}）：{detail}。请按工具 Schema 修正参数后重新调用。"
    )


def _validate(value, schema: Dict, path: str) -> None:
    """仅支持现有工具的 object/array/string、required、enum 和额外字段规则。"""
    kind = schema.get("type")
    expected = {"object": dict, "array": list, "string": str}.get(kind)
    if expected is not None and not isinstance(value, expected):
        raise ValueError(f"{path} 必须是 {kind}，实际为 {type(value).__name__}")

    if kind == "object":
        for key in schema.get("required", []):
            if key not in value:
                raise ValueError(f"{path}.{key} 是必填参数")
        properties = schema.get("properties", {})
        for key, item in value.items():
            if key in properties:
                _validate(item, properties[key], f"{path}.{key}")
            elif schema.get("additionalProperties") is False:
                raise ValueError(f"{path}.{key} 是未声明的参数")
    elif kind == "array":
        for index, item in enumerate(value):
            _validate(item, schema.get("items", {}), f"{path}[{index}]")

    if "enum" in schema and value not in schema["enum"]:
        choices = ", ".join(str(choice) for choice in schema["enum"])
        raise ValueError(f"{path} 必须是以下值之一: {choices}")


def validate_tool_arguments(name: str, arguments, schemas: List[Dict]) -> None:
    """校验已解析参数；失败抛出带字段路径的 ToolArgumentsError，不转换参数类型。"""
    if not isinstance(arguments, dict):
        raise _error(name, "arguments 必须是 JSON 对象（object）")
    function = next((s["function"] for s in schemas if s["function"]["name"] == name), None)
    if function is None:
        raise _error(name, "未知工具或当前 Agent 不可用的工具")
    try:
        _validate(arguments, function.get("parameters", {"type": "object"}), "arguments")
    except ValueError as exc:
        raise _error(name, str(exc)) from exc


def parse_tool_arguments(name: str, raw_arguments, schemas: List[Dict]) -> Dict:
    """解析模型的 JSON 字符串，确保校验通过后才允许进入权限检查和工具执行。"""
    if not isinstance(raw_arguments, str):
        raise _error(name, "arguments 必须是包含 JSON 对象的字符串")
    try:
        arguments = json.loads(raw_arguments)
    except (ValueError, RecursionError) as exc:
        raise _error(name, "arguments 不是有效的 JSON 对象文本") from exc
    validate_tool_arguments(name, arguments, schemas)
    return arguments
