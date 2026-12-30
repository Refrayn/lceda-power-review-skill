from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .compiler import (
    CompileError,
    compile_requirement,
    evaluate_compiled_requirement,
)
from .advanced_rules import ADVANCED_KINDS, ADVANCED_RULES
from .core import AuditReport, RuleResult, Status, project_name
from .rules import BUILTIN_RULES
from .topology import enrich_project_with_topology


class ProjectFormatError(ValueError):
    """Raised when the normalized project document cannot be audited."""


def load_project(path: str | Path) -> dict[str, Any]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ProjectFormatError(f"无法读取工程事实文件：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise ProjectFormatError(f"工程事实不是有效 JSON：{exc}") from exc
    validate_project(payload)
    return payload


def validate_project(project: Any) -> None:
    if not isinstance(project, dict):
        raise ProjectFormatError("工程事实根节点必须是 JSON 对象")
    if "project" not in project or not isinstance(project["project"], dict):
        raise ProjectFormatError("工程事实缺少 project 对象")
    if "name" not in project["project"]:
        raise ProjectFormatError("project 缺少 name")
    for list_field in (
        "components",
        "nets",
        "traces",
        "vias",
        "layout_constraints",
        "requirements",
    ):
        if list_field in project and not isinstance(project[list_field], list):
            raise ProjectFormatError(f"{list_field} 必须是数组")


def _compile_project_requirements(
    project: dict[str, Any],
) -> tuple[list[RuleResult], int]:
    results: list[RuleResult] = []
    start = int(project.get("_compiled_requirement_count", 0))
    for index, item in enumerate(project.get("requirements", []), start=1):
        rule_id = f"REQ-{index:03d}"
        if isinstance(item, dict):
            text = item.get("text")
        else:
            text = item
        if not isinstance(text, str):
            results.append(
                RuleResult(
                    rule_id=rule_id,
                    title="编译需求",
                    category="rule-compiler",
                    stage="both",
                    severity="error",
                    status=Status.UNKNOWN,
                    summary="需求条目不是文本，无法编译",
                    evidence=[{"input": item}],
                )
            )
            continue
        try:
            compiled = compile_requirement(text, rule_id=rule_id)
        except CompileError as exc:
            results.append(
                RuleResult(
                    rule_id=rule_id,
                    title="编译需求",
                    category="rule-compiler",
                    stage="both",
                    severity="error",
                    status=Status.UNKNOWN,
                    summary=f"需求无法编译：{exc}",
                    evidence=[{"source_text": text}],
                )
            )
            continue
        results.append(evaluate_compiled_requirement(project, compiled))
    return results, start


def audit_project(
    project: dict[str, Any],
    *,
    stage: str | None = None,
) -> AuditReport:
    validate_project(project)
    project = enrich_project_with_topology(project)
    if stage not in {None, "schematic", "pcb"}:
        raise ProjectFormatError("stage 只能是 schematic、pcb 或省略")
    results: list[RuleResult] = []
    for spec in BUILTIN_RULES:
        if stage and spec.stage not in {stage, "both"}:
            continue
        results.append(spec.evaluator(project))
    has_advanced = any(
        item.get("kind") in ADVANCED_KINDS for item in project.get("components", [])
    ) or bool(project.get("hold_up"))
    if has_advanced:
        for spec in ADVANCED_RULES:
            if stage and spec.stage not in {stage, "both"}:
                continue
            results.append(spec.evaluator(project))
    compiled_results, _ = _compile_project_requirements(project)
    results.extend(compiled_results)
    return AuditReport(project_name=project_name(project), results=results)

