from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from .core import RuleResult, Status


class CompileError(ValueError):
    """Raised when a bounded natural-language requirement cannot be compiled."""


@dataclass(frozen=True)
class CompiledRequirement:
    rule_id: str
    source_text: str
    target: str
    metric: str
    operator: str
    threshold: float
    unit: str
    requires: tuple[str, ...]
    verification: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["requires"] = list(self.requires)
        payload["verification"] = list(self.verification)
        return payload


_OPERATOR_PATTERN = (
    r"(不超过|不得超过|不得大于|不大于|最多|<=|≤|至少|不得小于|不小于|最少|>=|≥|大于等于)"
)
_QUANTITY_PATTERN = (
    r"(-?\d+(?:\.\d+)?)\s*(mV|毫伏|V|伏|mA|毫安|A|安|mm|毫米|°C|℃|C|摄氏度)"
)


def _parse_operator(token: str) -> str:
    if token in {"不超过", "不得超过", "不得大于", "不大于", "最多", "<=", "≤"}:
        return "<="
    if token in {"至少", "不得小于", "不小于", "最少", ">=", "≥", "大于等于"}:
        return ">="
    raise CompileError(f"不支持的比较关系：{token}")


def _to_base(value: float, unit: str, dimension: str) -> tuple[float, str]:
    if dimension == "length":
        return value, "mm"
    if dimension == "voltage":
        if unit in {"mV", "毫伏"}:
            return value / 1000.0, "V"
        return value, "V"
    if dimension == "current":
        if unit in {"mA", "毫安"}:
            return value / 1000.0, "A"
        return value, "A"
    if dimension == "temperature":
        return value, "°C"
    raise CompileError(f"不支持的量纲：{dimension}")


def compile_requirement(text: str, rule_id: str = "REQ-001") -> CompiledRequirement:
    """Compile the deliberately small, documented natural-language subset.

    The compiler accepts quantities and common Chinese comparison phrases. It
    never invents a rule when target or metric is unsupported.
    """

    normalized = " ".join(text.strip().split())
    if not normalized:
        raise CompileError("规则文本为空")
    operator_match = re.search(_OPERATOR_PATTERN, normalized, flags=re.IGNORECASE)
    if not operator_match:
        raise CompileError("未找到“不超过/至少/<=/>=”等比较关系")
    quantity_match = re.search(
        _QUANTITY_PATTERN,
        normalized[operator_match.end() :],
        flags=re.IGNORECASE,
    )
    if not quantity_match:
        raise CompileError("比较关系后缺少带单位的数值")
    operator = _parse_operator(operator_match.group(1))
    raw_value = float(quantity_match.group(1))
    raw_unit = quantity_match.group(2)
    lowered = normalized.lower()

    if ("usb" in lowered and ("长度差" in normalized or "skew" in lowered)) or (
        "d+" in lowered and "d-" in lowered and "长度差" in normalized
    ):
        target, metric, dimension = "usb", "length_delta_mm", "length"
        requires = ("usb.dplus_length_mm", "usb.dminus_length_mm")
    elif ("过孔" in normalized or "via" in lowered) and (
        "焊环" in normalized or "annular" in lowered
    ):
        target, metric, dimension = "via", "annular_ring_mm", "length"
        requires = ("via.drill_mm", "via.pad_mm")
    elif ("走线" in normalized or "trace" in lowered) and (
        "压降" in normalized or "voltage drop" in lowered or "drop" in lowered
    ):
        target, metric, dimension = "trace", "voltage_drop_v", "voltage"
        requires = (
            "trace.current_a",
            "trace.width_mm",
            "trace.copper_thickness_mm",
            "trace.length_mm",
        )
    elif ("走线" in normalized or "trace" in lowered) and (
        "线宽" in normalized or "宽度" in normalized or "width" in lowered
    ):
        target, metric, dimension = "trace", "width_mm", "length"
        requires = ("trace.width_mm",)
    elif ("ldo" in lowered or "线性稳压" in normalized or "稳压器" in normalized) and (
        "结温" in normalized or "junction" in lowered
    ):
        target, metric, dimension = "ldo", "junction_temp_c", "temperature"
        requires = (
            "ldo.input_voltage_max_v",
            "ldo.output_voltage_v",
            "ldo.load_current_a",
            "ldo.theta_ja_c_per_w",
            "environment.ambient_c",
        )
    elif ("ldo" in lowered or "线性稳压" in normalized or "稳压器" in normalized) and (
        "负载电流" in normalized or "输出电流" in normalized or "load current" in lowered
    ):
        target, metric, dimension = "ldo", "load_current_a", "current"
        requires = ("ldo.load_current_a",)
    else:
        raise CompileError("当前基础编译器不支持该对象或指标")

    threshold, unit = _to_base(raw_value, raw_unit, dimension)
    if dimension == "length" and raw_unit not in {"mm", "毫米"}:
        raise CompileError("长度规则请使用 mm")
    if dimension == "voltage" and raw_unit not in {"V", "伏", "mV", "毫伏"}:
        raise CompileError("电压规则请使用 V 或 mV")
    if dimension == "current" and raw_unit not in {"A", "安", "mA", "毫安"}:
        raise CompileError("电流规则请使用 A 或 mA")
    if dimension == "temperature" and raw_unit not in {"°C", "℃", "C", "摄氏度"}:
        raise CompileError("温度规则请使用 °C")

    return CompiledRequirement(
        rule_id=rule_id,
        source_text=normalized,
        target=target,
        metric=metric,
        operator=operator,
        threshold=threshold,
        unit=unit,
        requires=requires,
        verification=("recompute_metric", "compare_operator", "preserve_source_text"),
    )


def _compare(value: float, operator: str, threshold: float) -> bool:
    return value <= threshold if operator == "<=" else value >= threshold


def _metric_values(
    project: dict[str, Any], requirement: CompiledRequirement
) -> list[tuple[str, float | None, list[str]]]:
    from .geometry import polyline_length

    target = requirement.target
    if target == "usb":
        items = project.get("interfaces", {}).get("usb", [])
        values = []
        for item in items:
            plus = item.get("dplus_length_mm")
            minus = item.get("dminus_length_mm")
            if isinstance(plus, (int, float)) and isinstance(minus, (int, float)):
                values.append(
                    (
                        str(item.get("name", "usb")),
                        abs(float(plus) - float(minus)),
                        [],
                    )
                )
            else:
                values.append(
                    (
                        str(item.get("name", "usb")),
                        None,
                        ["dplus_length_mm", "dminus_length_mm"],
                    )
                )
        return values
    if target == "via":
        values = []
        for item in project.get("vias", []):
            drill, pad = item.get("drill_mm"), item.get("pad_mm")
            if isinstance(drill, (int, float)) and isinstance(pad, (int, float)):
                values.append(
                    (
                        str(item.get("id", "via")),
                        (float(pad) - float(drill)) / 2.0,
                        [],
                    )
                )
            else:
                values.append(
                    (str(item.get("id", "via")), None, ["drill_mm", "pad_mm"])
                )
        return values
    if target == "trace" and requirement.metric == "width_mm":
        values = []
        for item in project.get("traces", []):
            width = item.get("width_mm")
            values.append(
                (
                    str(item.get("id", "trace")),
                    float(width) if isinstance(width, (int, float)) else None,
                    [] if isinstance(width, (int, float)) else ["width_mm"],
                )
            )
        return values
    if target == "trace" and requirement.metric == "voltage_drop_v":
        values = []
        fabrication = project.get("fabrication", {})
        for item in project.get("traces", []):
            current = item.get("current_a")
            if not isinstance(current, (int, float)) or float(current) <= 0:
                continue
            width = item.get("width_mm")
            copper = item.get("copper_thickness_mm", fabrication.get("copper_thickness_mm"))
            length = item.get("length_mm")
            if not isinstance(length, (int, float)) and item.get("points"):
                length = polyline_length(item["points"])
            missing = [
                name
                for name, value in (
                    ("width_mm", width),
                    ("copper_thickness_mm", copper),
                    ("length_mm/points", length),
                )
                if not isinstance(value, (int, float))
            ]
            if missing:
                values.append((str(item.get("id", "trace")), None, missing))
                continue
            resistance = (
                0.017241
                * (float(length) / 1000.0)
                / (float(width) * float(copper))
            )
            values.append(
                (
                    str(item.get("id", "trace")),
                    float(current) * resistance,
                    [],
                )
            )
        return values
    if target == "ldo" and requirement.metric == "load_current_a":
        values = []
        for item in project.get("components", []):
            if item.get("kind") != "ldo":
                continue
            current = item.get("params", {}).get("load_current_a")
            values.append(
                (
                    str(item.get("ref", "ldo")),
                    float(current) if isinstance(current, (int, float)) else None,
                    [] if isinstance(current, (int, float)) else ["load_current_a"],
                )
            )
        return values
    if target == "ldo" and requirement.metric == "junction_temp_c":
        from .rules import ldo_junction_temperature

        values = []
        for item in project.get("components", []):
            if item.get("kind") != "ldo":
                continue
            metric = ldo_junction_temperature(project, item)
            values.append(
                (
                    str(item.get("ref", "ldo")),
                    metric["value"],
                    metric["missing"],
                )
            )
        return values
    return []
def evaluate_compiled_requirement(
    project: dict[str, Any], requirement: CompiledRequirement
) -> RuleResult:
    values = _metric_values(project, requirement)
    if not values:
        return RuleResult(
            rule_id=requirement.rule_id,
            title="编译需求",
            category="rule-compiler",
            stage="both",
            severity="error",
            status=Status.NOT_APPLICABLE,
            summary="工程中没有该规则适用的对象",
            evidence=[{"source_text": requirement.source_text}],
        )
    failures: list[tuple[str, float]] = []
    unknowns: list[tuple[str, list[str]]] = []
    evaluated: list[tuple[str, float]] = []
    for name, value, missing in values:
        if value is None:
            unknowns.append((name, missing))
            continue
        evaluated.append((name, value))
        if not _compare(value, requirement.operator, requirement.threshold):
            failures.append((name, value))
    evidence = [
        {
            "source_text": requirement.source_text,
            "target": requirement.target,
            "metric": requirement.metric,
            "operator": requirement.operator,
            "threshold": requirement.threshold,
            "unit": requirement.unit,
        }
    ]
    evidence.extend(
        {"object": name, "value": value, "unit": requirement.unit}
        for name, value in evaluated
    )
    if failures:
        status = Status.FAIL
        summary = f"{len(failures)} 个对象不满足编译需求"
    elif unknowns:
        status = Status.UNKNOWN
        summary = f"{len(unknowns)} 个对象缺少证据，不能判定编译需求"
    else:
        status = Status.PASS
        summary = f"{len(evaluated)} 个对象满足编译需求"
    return RuleResult(
        rule_id=requirement.rule_id,
        title="编译需求",
        category="rule-compiler",
        stage="both",
        severity="error",
        status=status,
        summary=summary,
        evidence=evidence,
        missing=[
            f"{name}: {', '.join(fields)}" for name, fields in unknowns if fields
        ],
    )

