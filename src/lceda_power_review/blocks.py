from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from .compiler import CompileError, compile_requirement


class BlockError(ValueError):
    """Raised when a reusable block definition or parameter set is invalid."""


_PLACEHOLDER = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")


def load_block(path: str | Path) -> dict[str, Any]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BlockError(f"无法读取模块定义：{exc}") from exc
    validate_block(payload)
    return payload


def validate_block(block: dict[str, Any]) -> None:
    for field in ("id", "version", "parameters", "fragment"):
        if field not in block:
            raise BlockError(f"模块定义缺少字段：{field}")
    if not isinstance(block["parameters"], dict):
        raise BlockError("parameters 必须是对象")
    for name, schema in block["parameters"].items():
        if not isinstance(schema, dict):
            raise BlockError(f"参数 {name} 的定义必须是对象")
        if schema.get("type") not in {"string", "number", "integer", "boolean"}:
            raise BlockError(f"参数 {name} 使用了不支持的 type")
    if not isinstance(block["fragment"], dict):
        raise BlockError("fragment 必须是对象")
    for check in block.get("checks", []):
        if not isinstance(check, str):
            raise BlockError("checks 中的每一项必须是自然语言规则文本")


def _coerce_parameter(name: str, value: Any, schema: dict[str, Any]) -> Any:
    expected = schema["type"]
    if expected == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise BlockError(f"参数 {name} 必须是数字")
        result: Any = float(value)
    elif expected == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise BlockError(f"参数 {name} 必须是整数")
        result = value
    elif expected == "boolean":
        if not isinstance(value, bool):
            raise BlockError(f"参数 {name} 必须是布尔值")
        result = value
    else:
        if not isinstance(value, str):
            raise BlockError(f"参数 {name} 必须是字符串")
        result = value
    if "min" in schema and isinstance(result, (int, float)) and result < schema["min"]:
        raise BlockError(f"参数 {name} 小于下限 {schema['min']}")
    if "max" in schema and isinstance(result, (int, float)) and result > schema["max"]:
        raise BlockError(f"参数 {name} 大于上限 {schema['max']}")
    if "enum" in schema and result not in schema["enum"]:
        raise BlockError(f"参数 {name} 不在允许值中")
    return result


def _render(value: Any, parameters: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {key: _render(item, parameters) for key, item in value.items()}
    if isinstance(value, list):
        return [_render(item, parameters) for item in value]
    if not isinstance(value, str):
        return value
    exact = _PLACEHOLDER.fullmatch(value)
    if exact:
        name = exact.group(1)
        if name not in parameters:
            raise BlockError(f"模块片段引用了未定义参数：{name}")
        return parameters[name]

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in parameters:
            raise BlockError(f"模块片段引用了未定义参数：{name}")
        return str(parameters[name])

    return _PLACEHOLDER.sub(replace, value)


def instantiate_block(
    block: dict[str, Any], supplied: dict[str, Any]
) -> dict[str, Any]:
    validate_block(block)
    unknown = sorted(set(supplied) - set(block["parameters"]))
    if unknown:
        raise BlockError(f"提供了未定义参数：{', '.join(unknown)}")
    parameters: dict[str, Any] = {}
    for name, schema in block["parameters"].items():
        if name in supplied:
            value = supplied[name]
        elif "default" in schema:
            value = schema["default"]
        elif schema.get("required", False):
            raise BlockError(f"缺少必填参数：{name}")
        else:
            continue
        parameters[name] = _coerce_parameter(name, value, schema)

    compiled = []
    for index, text in enumerate(block.get("checks", []), start=1):
        rendered = _render(text, parameters)
        try:
            compiled.append(
                compile_requirement(
                    rendered, rule_id=f"{block['id']}-CHECK-{index:03d}"
                ).to_dict()
            )
        except CompileError as exc:
            raise BlockError(f"模块约束无法编译：{rendered}: {exc}") from exc
    return {
        "block": {
            "id": block["id"],
            "version": block["version"],
            "description": block.get("description", ""),
        },
        "parameters": parameters,
        "fragment": _render(copy.deepcopy(block["fragment"]), parameters),
        "compiled_requirements": compiled,
        "revalidation": {
            "required": True,
            "note": "实例化结果必须重新读取工程并执行相关规则，不能沿用模块来源工程的旧结论。",
        },
    }

