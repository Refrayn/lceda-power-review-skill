from __future__ import annotations

import heapq
import math
from collections import defaultdict
from typing import Any, Iterable

from .core import (
    RuleResult,
    RuleSpec,
    Status,
    as_float,
    base_result,
    combine_results,
    net_by_name,
    placement_map,
)
from .evidence import EvidenceCard, EvidenceRegistry, DEFAULT_REGISTRY
from .geometry import point_distance, polyline_length, segment_distance, segments_from_points


BUCK_KINDS = {"buck", "synchronous_buck", "buck_converter"}
PROTECTION_KINDS = {"load_switch", "efuse", "fuse", "ideal_diode"}
ADVANCED_KINDS = BUCK_KINDS | PROTECTION_KINDS


def _result(
    spec: RuleSpec,
    status: Status,
    summary: str,
    *,
    evidence: dict[str, Any] | None = None,
    calculations: Iterable[dict[str, Any]] = (),
    missing: Iterable[str] = (),
    remediations: Iterable[str] = (),
) -> RuleResult:
    return base_result(
        spec,
        status,
        summary,
        evidence=[evidence] if evidence else [],
        calculations=list(calculations),
        missing=missing,
        remediations=remediations,
    )


def _card_for(
    component: dict[str, Any], registry: EvidenceRegistry = DEFAULT_REGISTRY
) -> EvidenceCard | None:
    return registry.resolve(component)


def _card_source(card: EvidenceCard, *names: str) -> dict[str, Any]:
    source: dict[str, Any] = {
        "card_id": card.id,
        "manufacturer": card.manufacturer,
        "part_number": card.part_number,
        "document": card.document_number,
        "revision": card.document_revision,
        "url": card.document_url,
    }
    for name in names:
        if card.has(name):
            item = card.get(name)
            source[name] = {
                "value": item.value,
                "unit": item.unit,
                "page": item.page,
                "section": item.section,
            }
    return source


def _environment(project: dict[str, Any]) -> dict[str, Any]:
    value = project.get("environment", {})
    return value if isinstance(value, dict) else {}


def _buck_components(project: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item for item in project.get("components", []) if item.get("kind") in BUCK_KINDS
    ]


def _buck_base_values(
    project: dict[str, Any], component: dict[str, Any], card: EvidenceCard | None
) -> tuple[dict[str, Any], list[str]]:
    params = component.get("params", {})
    nets = component.get("nets", {})
    values: dict[str, Any] = {}

    def from_net(key: str, net_key: str, suffix: str) -> float | None:
        explicit = as_float(params.get(key))
        if explicit is not None:
            return explicit
        net = net_by_name(project, nets.get(net_key))
        return as_float(net.get(suffix)) if net else None

    values["vin_min_v"] = from_net("input_voltage_min_v", "vin", "voltage_min_v")
    values["vin_nom_v"] = from_net("input_voltage_nominal_v", "vin", "voltage_nominal_v")
    values["vin_max_v"] = from_net("input_voltage_max_v", "vin", "voltage_max_v")
    values["vout_v"] = from_net("output_voltage_v", "vout", "voltage_nominal_v")
    values["iout_a"] = as_float(params.get("output_current_a"))
    values["fsw_hz"] = as_float(params.get("switching_frequency_hz"))
    if values["fsw_hz"] is None and card and card.has("fsw_typ_hz"):
        values["fsw_hz"] = card.get("fsw_typ_hz").value
    missing = [
        name
        for name in ("vin_min_v", "vin_nom_v", "vin_max_v", "vout_v", "iout_a", "fsw_hz")
        if values[name] is None
    ]
    return values, missing


def _ripple_values(
    *,
    vin_v: float,
    vout_v: float,
    iout_a: float,
    inductance_h: float,
    fsw_hz: float,
) -> dict[str, float] | None:
    if min(vin_v, vout_v, iout_a, inductance_h, fsw_hz) <= 0:
        return None
    if vin_v <= vout_v:
        return None
    duty = vout_v / vin_v
    ripple = (
        vout_v
        * (vin_v - vout_v)
        / (vin_v * inductance_h * fsw_hz)
    )
    peak = iout_a + ripple / 2.0
    rms = math.sqrt(iout_a**2 + ripple**2 / 12.0)
    return {
        "duty": duty,
        "ripple_current_a": ripple,
        "peak_current_a": peak,
        "inductor_rms_current_a": rms,
    }


# ---------------------------------------------------------------------------
# Synchronous Buck power stage
# ---------------------------------------------------------------------------


def _buck_operating(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-OPERATING-001")
    outcomes: list[RuleResult] = []
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        card = _card_for(component)
        if card is None:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 缺少可追溯的器件证据卡",
                    evidence={"ref": ref},
                    missing=["evidence_card"],
                )
            )
            continue
        values, missing = _buck_base_values(project, component, card)
        evidence = {"ref": ref, **values, "source": _card_source(card, "vin_rec_min_v", "vin_rec_max_v", "max_recommended_duty_ratio")}
        card_missing = [
            name
            for name in ("vin_rec_min_v", "vin_rec_max_v", "uvlo_wake_max_v", "max_recommended_duty_ratio")
            if not card.has(name)
        ]
        missing.extend(f"card.{name}" for name in card_missing)
        if missing:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 缺少工作范围或证据卡参数",
                    evidence=evidence,
                    missing=missing,
                )
            )
            continue
        vin_min = float(values["vin_min_v"])
        vin_max = float(values["vin_max_v"])
        vout = float(values["vout_v"])
        rec_min = card.get("vin_rec_min_v").value
        rec_max = card.get("vin_rec_max_v").value
        uvlo_max = card.get("uvlo_wake_max_v").value
        max_duty = card.get("max_recommended_duty_ratio").value
        duty = vout / vin_min if vin_min > 0 else float("inf")
        problems: list[str] = []
        if vin_min < rec_min:
            problems.append(f"最小输入 {vin_min:g} V 低于推荐下限 {rec_min:g} V")
        if vin_max > rec_max:
            problems.append(f"最大输入 {vin_max:g} V 超过推荐上限 {rec_max:g} V")
        if vin_min <= vout:
            problems.append("最小输入不高于目标输出，Buck 无法维持稳压")
        if vin_min <= uvlo_max:
            problems.append(f"最小输入不足以覆盖最大 UVLO 唤醒阈值 {uvlo_max:g} V")
        if duty > max_duty:
            problems.append(f"最坏占空比 {duty:.3f} 超过推荐上限 {max_duty:g}")
        calculations = [
            {"formula": "D = Vout / Vin_min", "duty_max": duty, "limit": max_duty},
            {"formula": "Vin_min - max(UVLO_wake)", "uvlo_margin_v": vin_min - uvlo_max},
        ]
        if problems:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 工作范围存在 {len(problems)} 个问题",
                    evidence=evidence,
                    calculations=calculations,
                    missing=problems,
                    remediations=["限制输入范围、选择合适拓扑或更换工作范围更宽的转换器"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 输入范围、UVLO 与最大占空比满足证据卡约束",
                    evidence=evidence,
                    calculations=calculations,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


def _buck_feedback(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-FEEDBACK-001")
    outcomes: list[RuleResult] = []
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        card = _card_for(component)
        if card is None or not all(card.has(name) for name in ("vfb_min_v", "vfb_typ_v", "vfb_max_v")):
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 缺少反馈基准证据卡",
                    evidence={"ref": ref},
                    missing=["evidence_card.vfb"],
                )
            )
            continue
        params = component.get("params", {})
        feedback = params.get("feedback", {})
        r_top = as_float(feedback.get("top_ohm"))
        r_bottom = as_float(feedback.get("bottom_ohm"))
        tolerance = as_float(feedback.get("resistor_tolerance"))
        base_values, _ = _buck_base_values(project, component, card)
        target = as_float(base_values.get("vout_v"))
        allowed_tol = as_float(params.get("output_voltage_tolerance"))
        missing = []
        for name, value in (
            ("feedback.top_ohm", r_top),
            ("feedback.bottom_ohm", r_bottom),
            ("feedback.resistor_tolerance", tolerance),
            ("params.output_voltage_v", target),
            ("params.output_voltage_tolerance", allowed_tol),
        ):
            if value is None:
                missing.append(name)
        evidence = {
            "ref": ref,
            "r_top_ohm": r_top,
            "r_bottom_ohm": r_bottom,
            "resistor_tolerance": tolerance,
            "target_v": target,
            "allowed_tolerance": allowed_tol,
            "source": _card_source(card, "vfb_min_v", "vfb_typ_v", "vfb_max_v"),
        }
        if missing:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 反馈分压或容差信息不完整",
                    evidence=evidence,
                    missing=missing,
                )
            )
            continue
        assert (
            r_top is not None
            and r_bottom is not None
            and tolerance is not None
            and target is not None
            and allowed_tol is not None
        )
        nominal = card.get("vfb_typ_v").value * (1.0 + r_top / r_bottom)
        vmin = card.get("vfb_min_v").value * (
            1.0 + r_top * (1.0 - tolerance) / (r_bottom * (1.0 + tolerance))
        )
        vmax = card.get("vfb_max_v").value * (
            1.0 + r_top * (1.0 + tolerance) / (r_bottom * (1.0 - tolerance))
        )
        allowed_min = target * (1.0 - allowed_tol)
        allowed_max = target * (1.0 + allowed_tol)
        calculations = [
            {"formula": "Vout = VFB * (1 + Rtop / Rbottom)", "nominal_v": nominal},
            {
                "formula": "worst-case VFB and resistor tolerance",
                "predicted_min_v": vmin,
                "predicted_max_v": vmax,
                "allowed_min_v": allowed_min,
                "allowed_max_v": allowed_max,
            },
        ]
        if vmin < allowed_min or vmax > allowed_max:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 最坏反馈输出范围 {vmin:.3f}–{vmax:.3f} V 超出目标允许范围",
                    evidence=evidence,
                    calculations=calculations,
                    remediations=["从厂商推荐阻值或 E 系列中选择新的 Rtop/Rbottom 并重新做容差分析"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 最坏反馈输出范围满足目标",
                    evidence=evidence,
                    calculations=calculations,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


def _buck_inductor(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-INDUCTOR-001")
    outcomes: list[RuleResult] = []
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        card = _card_for(component)
        values, missing = _buck_base_values(project, component, card)
        params = component.get("params", {})
        inductor = params.get("inductor", {})
        inductance = as_float(inductor.get("inductance_h"))
        saturation = as_float(inductor.get("saturation_current_a"))
        rated_rms = as_float(inductor.get("rated_rms_current_a"))
        margin = as_float(params.get("required_saturation_margin", 0.0))
        for name, value in (
            ("params.inductor.inductance_h", inductance),
            ("params.inductor.saturation_current_a", saturation),
            ("params.inductor.rated_rms_current_a", rated_rms),
            ("params.required_saturation_margin", margin),
        ):
            if value is None:
                missing.append(name)
        evidence = {
            "ref": ref,
            "inductor": inductor,
            "fsw_hz": values.get("fsw_hz"),
            "vin_max_v": values.get("vin_max_v"),
            "vout_v": values.get("vout_v"),
            "iout_a": values.get("iout_a"),
            "required_saturation_margin": margin,
        }
        if missing:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 电感最坏纹波参数不完整",
                    evidence=evidence,
                    missing=missing,
                )
            )
            continue
        assert inductance is not None and saturation is not None and rated_rms is not None
        ripple = _ripple_values(
            vin_v=float(values["vin_max_v"]),
            vout_v=float(values["vout_v"]),
            iout_a=float(values["iout_a"]),
            inductance_h=inductance,
            fsw_hz=float(values["fsw_hz"]),
        )
        if ripple is None:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 输入不高于输出，无法作为正常 Buck 工作",
                    evidence=evidence,
                    missing=["valid Vin > Vout and positive L/fsw"],
                )
            )
            continue
        required_sat = ripple["peak_current_a"] * (1.0 + float(margin or 0.0))
        calculations = [
            {
                "formula": "ΔIL = Vout*(Vin_max-Vout)/(Vin_max*L*fsw)",
                **ripple,
            },
            {
                "formula": "peak*(1+margin) <= Isat",
                "required_saturation_a": required_sat,
                "saturation_current_a": saturation,
                "saturation_margin_a": saturation - required_sat,
            },
            {
                "formula": "IL_rms <= rated_rms",
                "rms_margin_a": rated_rms - ripple["inductor_rms_current_a"],
            },
        ]
        if required_sat > saturation or ripple["inductor_rms_current_a"] > rated_rms:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 最坏电感峰值或有效值电流超过额定",
                    evidence=evidence,
                    calculations=calculations,
                    remediations=["增大电感值、提高饱和/温升电流额定值或降低最坏负载"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 电感纹波、峰值和有效值电流满足额定与声明裕量",
                    evidence=evidence,
                    calculations=calculations,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


def _buck_capacitor_data(
    params: dict[str, Any], key: str
) -> tuple[list[dict[str, float]], list[str]]:
    raw = params.get(key)
    missing: list[str] = []
    if not isinstance(raw, list) or not raw:
        return [], [f"params.{key}"]
    output: list[dict[str, float]] = []
    for index, item in enumerate(raw):
        values = {
            "count": as_float(item.get("count", 1)),
            "effective_capacitance_f": as_float(
                item.get("effective_capacitance_f", item.get("capacitance_f"))
            ),
            "rated_voltage_v": as_float(item.get("rated_voltage_v")),
            "esr_ohm": as_float(item.get("esr_ohm")),
            "ripple_current_rms_a": as_float(item.get("ripple_current_rms_a")),
        }
        for name, value in values.items():
            if value is None:
                missing.append(f"params.{key}[{index}].{name}")
        if all(value is not None for value in values.values()):
            output.append({name: float(value) for name, value in values.items()})  # type: ignore[arg-type]
    return output, missing


def _buck_output_caps(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-CAP-OUTPUT-001")
    outcomes: list[RuleResult] = []
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        card = _card_for(component)
        values, missing = _buck_base_values(project, component, card)
        params = component.get("params", {})
        inductor = params.get("inductor", {})
        inductance = as_float(inductor.get("inductance_h"))
        caps, cap_missing = _buck_capacitor_data(params, "output_capacitors")
        missing.extend(cap_missing)
        if inductance is None:
            missing.append("params.inductor.inductance_h")
        max_ripple = as_float(params.get("max_output_ripple_v"))
        derating = as_float(params.get("max_voltage_derating_ratio"))
        if max_ripple is None:
            missing.append("params.max_output_ripple_v")
        if derating is None:
            missing.append("params.max_voltage_derating_ratio")
        evidence = {
            "ref": ref,
            "output_capacitors": caps,
            "max_output_ripple_v": max_ripple,
            "max_voltage_derating_ratio": derating,
            "fsw_hz": values.get("fsw_hz"),
        }
        if missing:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 输出电容证据不完整",
                    evidence=evidence,
                    missing=missing,
                )
            )
            continue
        assert inductance is not None and max_ripple is not None and derating is not None
        ripple = _ripple_values(
            vin_v=float(values["vin_max_v"]),
            vout_v=float(values["vout_v"]),
            iout_a=float(values["iout_a"]),
            inductance_h=inductance,
            fsw_hz=float(values["fsw_hz"]),
        )
        if ripple is None:
            outcomes.append(
                _result(spec, Status.FAIL, f"{ref} 无法建立 Buck 纹波模型", evidence=evidence)
            )
            continue
        total_c = sum(cap["count"] * cap["effective_capacitance_f"] for cap in caps)
        esr_parallel = 1.0 / sum(cap["count"] / cap["esr_ohm"] for cap in caps)
        ripple_v = ripple["ripple_current_a"] * esr_parallel + ripple["ripple_current_a"] / (
            8.0 * float(values["fsw_hz"]) * total_c
        )
        icout_rms = ripple["ripple_current_a"] / math.sqrt(12.0)
        rating_rms = sum(cap["count"] * cap["ripple_current_rms_a"] for cap in caps)
        max_v_ratio = max(
            float(values["vout_v"]) / cap["rated_voltage_v"] for cap in caps
        )
        problems = []
        if ripple_v > max_ripple:
            problems.append(f"输出纹波 {ripple_v * 1000:.2f} mV 超过 {max_ripple * 1000:.2f} mV")
        if icout_rms > rating_rms:
            problems.append("输出电容 RMS 纹波电流超过并联额定")
        if max_v_ratio > derating:
            problems.append(f"输出电容电压利用率 {max_v_ratio:.3f} 超过降额上限 {derating:g}")
        calculations = [
            {
                "formula": "Ceff=sum(n*Ceff); ESR=1/sum(n/ESR); ΔV=ΔIL*ESR+ΔIL/(8*fsw*Ceff)",
                "total_effective_capacitance_f": total_c,
                "parallel_esr_ohm": esr_parallel,
                "output_ripple_v": ripple_v,
            },
            {
                "formula": "Icout_rms=ΔIL/sqrt(12)",
                "icout_rms_a": icout_rms,
                "combined_rating_a": rating_rms,
            },
            {"formula": "Vout/Vrated", "max_voltage_utilization": max_v_ratio},
        ]
        if problems:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 输出电容存在 {len(problems)} 个问题",
                    evidence=evidence,
                    calculations=calculations,
                    missing=problems,
                    remediations=["增加低 ESR/低偏压衰减电容、选择更高耐压或增大总有效容值"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 输出纹波、RMS 电流和电压降额满足声明边界",
                    evidence=evidence,
                    calculations=calculations,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


def _buck_input_caps(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-CAP-INPUT-001")
    outcomes: list[RuleResult] = []
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        card = _card_for(component)
        values, missing = _buck_base_values(project, component, card)
        params = component.get("params", {})
        inductor = params.get("inductor", {})
        inductance = as_float(inductor.get("inductance_h"))
        caps, cap_missing = _buck_capacitor_data(params, "input_capacitors")
        missing.extend(cap_missing)
        if inductance is None:
            missing.append("params.inductor.inductance_h")
        derating = as_float(params.get("max_voltage_derating_ratio"))
        if derating is None:
            missing.append("params.max_voltage_derating_ratio")
        if card and card.has("input_decoupling_min_f"):
            min_ceramic = card.get("input_decoupling_min_f").value
        else:
            min_ceramic = None
            missing.append("card.input_decoupling_min_f")
        evidence = {
            "ref": ref,
            "input_capacitors": caps,
            "max_voltage_derating_ratio": derating,
            "recommended_min_decoupling_f": min_ceramic,
            "source": _card_source(card, "input_decoupling_min_f") if card else {},
        }
        if missing:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 输入电容证据不完整",
                    evidence=evidence,
                    missing=missing,
                )
            )
            continue
        assert inductance is not None and derating is not None and min_ceramic is not None
        worst_i = 0.0
        worst_point: dict[str, Any] = {}
        for vin_key in ("vin_min_v", "vin_nom_v", "vin_max_v"):
            ripple = _ripple_values(
                vin_v=float(values[vin_key]),
                vout_v=float(values["vout_v"]),
                iout_a=float(values["iout_a"]),
                inductance_h=inductance,
                fsw_hz=float(values["fsw_hz"]),
            )
            if ripple is None:
                continue
            iin_rms = math.sqrt(
                float(values["iout_a"]) ** 2
                * ripple["duty"]
                * (1.0 - ripple["duty"])
                + ripple["ripple_current_a"] ** 2 / 12.0
            )
            if iin_rms > worst_i:
                worst_i = iin_rms
                worst_point = {"vin_v": values[vin_key], **ripple, "icin_rms_a": iin_rms}
        total_effective = sum(cap["count"] * cap["effective_capacitance_f"] for cap in caps)
        rating_rms = sum(cap["count"] * cap["ripple_current_rms_a"] for cap in caps)
        max_v_ratio = max(float(values["vin_max_v"]) / cap["rated_voltage_v"] for cap in caps)
        problems = []
        if worst_i > rating_rms:
            problems.append("输入电容 RMS 电流超过并联额定")
        if max_v_ratio > derating:
            problems.append(f"输入电容电压利用率 {max_v_ratio:.3f} 超过降额上限 {derating:g}")
        if total_effective < min_ceramic:
            problems.append(f"有效输入容值 {total_effective * 1e6:.1f} µF 低于厂商建议 {min_ceramic * 1e6:.1f} µF")
        calculations = [
            {"formula": "worst RMS over Vin corners", **worst_point},
            {
                "formula": "Icin_rms <= sum(cap ripple rating)",
                "combined_rating_a": rating_rms,
                "margin_a": rating_rms - worst_i,
            },
            {"formula": "Vin_max / Vrated", "max_voltage_utilization": max_v_ratio},
            {"formula": "sum(effective capacitance) vs recommendation", "total_effective_f": total_effective},
        ]
        if problems:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 输入电容存在 {len(problems)} 个问题",
                    evidence=evidence,
                    calculations=calculations,
                    missing=problems,
                    remediations=["增加低 ESR 输入陶瓷电容、提高耐压并复核直流偏压后的有效容值"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 输入电容有效容值、RMS 电流与降额满足边界",
                    evidence=evidence,
                    calculations=calculations,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


def _buck_loss_thermal(project: dict[str, Any], registry: EvidenceRegistry = DEFAULT_REGISTRY) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-LOSS-THERMAL-001")
    outcomes: list[RuleResult] = []
    environment = _environment(project)
    ambient = as_float(environment.get("ambient_c"))
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        card = _card_for(component, registry)
        values, missing = _buck_base_values(project, component, card)
        params = component.get("params", {})
        inductor = params.get("inductor", {})
        inductance = as_float(inductor.get("inductance_h"))
        dcr = as_float(inductor.get("dcr_ohm"))
        core_loss = as_float(inductor.get("core_loss_w"))
        switching_loss = as_float(params.get("switching_loss_w"))
        tempco = as_float(params.get("mosfet_tempco_per_c"))
        caps_out, mo = _buck_capacitor_data(params, "output_capacitors")
        caps_in, mi = _buck_capacitor_data(params, "input_capacitors")
        missing.extend(mo)
        missing.extend(mi)
        for name, value in (
            ("environment.ambient_c", ambient),
            ("params.inductor.inductance_h", inductance),
            ("params.inductor.dcr_ohm", dcr),
            ("params.inductor.core_loss_w", core_loss),
            ("params.switching_loss_w", switching_loss),
            ("params.mosfet_tempco_per_c", tempco),
            ("card.rds_on_high_typ_ohm", card.get("rds_on_high_typ_ohm").value if card and card.has("rds_on_high_typ_ohm") else None),
            ("card.rds_on_low_typ_ohm", card.get("rds_on_low_typ_ohm").value if card and card.has("rds_on_low_typ_ohm") else None),
            ("card.theta_ja_c_per_w", card.get("theta_ja_c_per_w").value if card and card.has("theta_ja_c_per_w") else None),
            ("card.tj_rec_max_c", card.get("tj_rec_max_c").value if card and card.has("tj_rec_max_c") else None),
            ("card.iq_typ_a", card.get("iq_typ_a").value if card and card.has("iq_typ_a") else None),
        ):
            if value is None:
                missing.append(name)
        evidence = {
            "ref": ref,
            "ambient_c": ambient,
            "inductor": inductor,
            "switching_loss_w": switching_loss,
            "mosfet_tempco_per_c": tempco,
            "source": _card_source(
                card,
                "rds_on_high_typ_ohm",
                "rds_on_low_typ_ohm",
                "theta_ja_c_per_w",
                "tj_rec_max_c",
                "iq_typ_a",
                "fsw_typ_hz",
            )
            if card
            else {},
        }
        if missing:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 损耗或热模型证据不完整",
                    evidence=evidence,
                    missing=missing,
                )
            )
            continue
        assert (
            ambient is not None
            and inductance is not None
            and dcr is not None
            and core_loss is not None
            and switching_loss is not None
            and tempco is not None
            and card is not None
        )
        vin = float(values["vin_max_v"])
        vout = float(values["vout_v"])
        iout = float(values["iout_a"])
        fsw = float(values["fsw_hz"])
        ripple = _ripple_values(
            vin_v=vin,
            vout_v=vout,
            iout_a=iout,
            inductance_h=inductance,
            fsw_hz=fsw,
        )
        if ripple is None:
            outcomes.append(
                _result(spec, Status.FAIL, f"{ref} 无法建立损耗模型", evidence=evidence)
            )
            continue
        duty = ripple["duty"]
        il_rms2 = ripple["inductor_rms_current_a"] ** 2
        ircout = ripple["ripple_current_a"] / math.sqrt(12.0)
        total_cout = sum(cap["count"] * cap["effective_capacitance_f"] for cap in caps_out)
        esrout = 1.0 / sum(cap["count"] / cap["esr_ohm"] for cap in caps_out)
        esrin = 1.0 / sum(cap["count"] / cap["esr_ohm"] for cap in caps_in)
        icin = math.sqrt(iout**2 * duty * (1.0 - duty) + ripple["ripple_current_a"] ** 2 / 12.0)
        rh25 = card.get("rds_on_high_typ_ohm").value
        rl25 = card.get("rds_on_low_typ_ohm").value
        theta = card.get("theta_ja_c_per_w").value
        tj_limit = card.get("tj_rec_max_c").value
        iq = card.get("iq_typ_a").value
        junction = ambient
        loss_breakdown: dict[str, float] = {}
        for _ in range(30):
            factor = max(0.2, 1.0 + tempco * (junction - 25.0))
            rh = rh25 * factor
            rl = rl25 * factor
            p_hs = il_rms2 * duty * rh
            p_ls = il_rms2 * (1.0 - duty) * rl
            p_dcr = iout**2 * dcr
            p_iq = vin * iq
            p_cout = ircout**2 * esrout
            p_cin = icin**2 * esrin
            p_total = p_hs + p_ls + p_dcr + core_loss + switching_loss + p_iq + p_cout + p_cin
            new_junction = ambient + p_total * theta
            if abs(new_junction - junction) < 0.01:
                junction = new_junction
                break
            junction = new_junction
        loss_breakdown = {
            "high_side_conduction_w": p_hs,
            "low_side_conduction_w": p_ls,
            "inductor_dcr_w": p_dcr,
            "inductor_core_w": core_loss,
            "switching_w": switching_loss,
            "quiescent_w": p_iq,
            "output_cap_esr_w": p_cout,
            "input_cap_esr_w": p_cin,
            "total_loss_w": p_total,
        }
        pout = vout * iout
        efficiency = pout / (pout + p_total)
        calculations = [
            {
                "formula": "loss = P_hs + P_ls + P_L_DCR + P_core + P_sw + P_iq + P_ESR",
                **loss_breakdown,
            },
            {
                "formula": "Tj = ambient + Ploss * theta_ja; Rds(T) = R25*(1+tempco*(Tj-25))",
                "junction_temp_c": junction,
                "recommended_limit_c": tj_limit,
                "temperature_margin_c": tj_limit - junction,
            },
            {
                "formula": "eta = Pout / (Pout + Ploss)",
                "output_power_w": pout,
                "estimated_efficiency": efficiency,
            },
        ]
        if junction > tj_limit:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 估算结温 {junction:.1f} °C 超过推荐上限 {tj_limit:g} °C",
                    evidence=evidence,
                    calculations=calculations,
                    remediations=["降低导通/开关损耗、改善铜面积与热过孔或选择更高效率器件"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 估算结温余量 {tj_limit - junction:.1f} °C，已知损耗效率约 {efficiency * 100:.1f}%",
                    evidence=evidence,
                    calculations=calculations,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


def _buck_current_limit(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-CURRENT-LIMIT-001")
    outcomes: list[RuleResult] = []
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        card = _card_for(component)
        values, missing = _buck_base_values(project, component, card)
        if card is None or not card.has("current_limit_min_a"):
            missing.append("evidence_card.current_limit_min_a")
        evidence = {
            "ref": ref,
            "iout_max_a": values.get("iout_a"),
            "source": _card_source(card, "current_limit_min_a", "current_limit_typ_a") if card else {},
        }
        if missing:
            outcomes.append(
                _result(spec, Status.UNKNOWN, f"{ref} 缺少限流证据", evidence=evidence, missing=missing)
            )
            continue
        assert card is not None
        iout = float(values["iout_a"])
        ilimit_min = card.get("current_limit_min_a").value
        margin = ilimit_min - iout
        calculation = {
            "formula": "minimum current-limit specification - declared DC output current",
            "margin_a": margin,
        }
        if iout > ilimit_min:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 额定输出 {iout:g} A 超过最小限流规格 {ilimit_min:g} A",
                    evidence=evidence,
                    calculations=[calculation],
                    remediations=["降低额定输出电流或选择限流下限更高的转换器"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 额定直流输出相对最小限流规格余量 {margin:g} A",
                    evidence=evidence,
                    calculations=[calculation],
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


# ---------------------------------------------------------------------------
# Buck physical layout
# ---------------------------------------------------------------------------


def _physical_tracks(project: dict[str, Any], net: str) -> list[dict[str, Any]]:
    output = []
    for trace in project.get("traces", []):
        if trace.get("net") != net or not trace.get("points"):
            continue
        width = as_float(trace.get("width_mm"))
        if width is None:
            continue
        output.append({**trace, "width_mm": width, "length_mm": polyline_length(trace["points"])})
    return output


def _buck_layout_hotloop(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-LAYOUT-HOTLOOP-001")
    placements = placement_map(project)
    outcomes: list[RuleResult] = []
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        layout = component.get("params", {}).get("layout", {})
        cin_refs = layout.get("input_cap_refs", [])
        cout_refs = layout.get("output_cap_refs", [])
        cin_limit = as_float(layout.get("max_input_cap_distance_mm"))
        cout_limit = as_float(layout.get("max_output_cap_distance_mm"))
        missing = []
        source = placements.get(ref)
        if source is None:
            missing.append(f"placement[{ref}]")
        if not cin_refs:
            missing.append("layout.input_cap_refs")
        if not cout_refs:
            missing.append("layout.output_cap_refs")
        if cin_limit is None:
            missing.append("layout.max_input_cap_distance_mm")
        if cout_limit is None:
            missing.append("layout.max_output_cap_distance_mm")
        distances: dict[str, float] = {}
        source_point = (
            (float(source["x_mm"]), float(source["y_mm"])) if source else None
        )
        for target_ref in [*cin_refs, *cout_refs]:
            target = placements.get(target_ref)
            if source_point is None or target is None:
                missing.append(f"placement[{target_ref}]")
                continue
            distances[target_ref] = point_distance(
                source_point, (float(target["x_mm"]), float(target["y_mm"]))
            )
        evidence = {
            "ref": ref,
            "input_cap_refs": cin_refs,
            "output_cap_refs": cout_refs,
            "max_input_cap_distance_mm": cin_limit,
            "max_output_cap_distance_mm": cout_limit,
        }
        if missing:
            outcomes.append(
                _result(spec, Status.UNKNOWN, f"{ref} 热环路布局证据不完整", evidence=evidence, missing=missing)
            )
            continue
        assert cin_limit is not None and cout_limit is not None
        problems = []
        for target in cin_refs:
            if distances[target] > cin_limit:
                problems.append(f"输入电容 {target} 距离 {distances[target]:.2f} mm 超过 {cin_limit:g} mm")
        for target in cout_refs:
            if distances[target] > cout_limit:
                problems.append(f"输出电容 {target} 距离 {distances[target]:.2f} mm 超过 {cout_limit:g} mm")
        calculations = [
            {"formula": "euclidean(center distance)", "distances_mm": distances}
        ]
        if problems:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 高频去耦布局存在 {len(problems)} 个距离问题",
                    evidence=evidence,
                    calculations=calculations,
                    missing=problems,
                    remediations=["把输入与输出陶瓷电容贴近对应 VIN/GND 和 VOUT/GND 回路并缩短大电流铜路径"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 输入与输出电容均满足声明的热环路距离",
                    evidence=evidence,
                    calculations=calculations,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


def _buck_layout_switch_node(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-LAYOUT-SW-001")
    outcomes: list[RuleResult] = []
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        layout = component.get("params", {}).get("layout", {})
        sw_net = layout.get("switch_net", "SW")
        max_area = as_float(layout.get("max_switch_copper_area_mm2"))
        tracks = _physical_tracks(project, sw_net)
        evidence = {
            "ref": ref,
            "switch_net": sw_net,
            "max_switch_copper_area_mm2": max_area,
            "track_count": len(tracks),
        }
        if max_area is None or not tracks:
            missing = []
            if max_area is None:
                missing.append("layout.max_switch_copper_area_mm2")
            if not tracks:
                missing.append(f"physical copper on net {sw_net}")
            outcomes.append(
                _result(spec, Status.UNKNOWN, f"{ref} 开关节点铜面积证据不足", evidence=evidence, missing=missing)
            )
            continue
        area = sum(track["length_mm"] * track["width_mm"] for track in tracks)
        margins = [{"track": track.get("id"), "area_mm2": track["length_mm"] * track["width_mm"]} for track in tracks]
        calculation = {
            "formula": "sum(length_mm * width_mm)",
            "area_mm2": area,
            "limit_mm2": max_area,
            "margin_mm2": max_area - area,
            "tracks": margins,
        }
        if area > max_area:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 开关节点铜面积 {area:.2f} mm² 超过声明上限 {max_area:g} mm²",
                    evidence=evidence,
                    calculations=[calculation],
                    remediations=["缩短高 dv/dt SW 铜皮并把电感靠近 SW 引脚，保持载流能力的同时减小辐射面积"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 开关节点铜面积余量 {max_area - area:.2f} mm²",
                    evidence=evidence,
                    calculations=[calculation],
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


def _buck_feedback_layout(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-LAYOUT-FEEDBACK-001")
    outcomes: list[RuleResult] = []
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        layout = component.get("params", {}).get("layout", {})
        fb_net = layout.get("feedback_net", "VFB")
        sw_net = layout.get("switch_net", "SW")
        max_length = as_float(layout.get("max_feedback_trace_length_mm"))
        min_clearance = as_float(layout.get("min_feedback_to_switch_clearance_mm"))
        fb_tracks = _physical_tracks(project, fb_net)
        sw_tracks = _physical_tracks(project, sw_net)
        evidence = {
            "ref": ref,
            "feedback_net": fb_net,
            "switch_net": sw_net,
            "max_feedback_trace_length_mm": max_length,
            "min_feedback_to_switch_clearance_mm": min_clearance,
            "feedback_track_count": len(fb_tracks),
            "switch_track_count": len(sw_tracks),
        }
        missing = []
        if max_length is None:
            missing.append("layout.max_feedback_trace_length_mm")
        if min_clearance is None:
            missing.append("layout.min_feedback_to_switch_clearance_mm")
        if not fb_tracks:
            missing.append(f"physical copper on net {fb_net}")
        if not sw_tracks:
            missing.append(f"physical copper on net {sw_net}")
        if missing:
            outcomes.append(
                _result(spec, Status.UNKNOWN, f"{ref} 反馈布局证据不完整", evidence=evidence, missing=missing)
            )
            continue
        assert max_length is not None and min_clearance is not None
        length = sum(track["length_mm"] for track in fb_tracks)
        minimum_observed: float | None = None
        for fb in fb_tracks:
            for sw in sw_tracks:
                if fb.get("layer") != sw.get("layer"):
                    continue
                for a, b in segments_from_points(fb["points"]):
                    for c, d in segments_from_points(sw["points"]):
                        distance = (
                            segment_distance(a, b, c, d)
                            - float(fb["width_mm"]) / 2.0
                            - float(sw["width_mm"]) / 2.0
                        )
                        minimum_observed = (
                            distance
                            if minimum_observed is None
                            else min(minimum_observed, distance)
                        )
        if minimum_observed is None:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 反馈与开关铜不在同层，无法计算间距",
                    evidence=evidence,
                    missing=["same-layer feedback/switch geometry"],
                )
            )
            continue
        problems = []
        if length > max_length:
            problems.append(f"反馈铜长 {length:.2f} mm 超过 {max_length:g} mm")
        if minimum_observed < min_clearance:
            problems.append(f"反馈到开关铜最小间距 {minimum_observed:.2f} mm 小于 {min_clearance:g} mm")
        calculations = [
            {"formula": "sum(feedback segment length)", "feedback_length_mm": length, "limit_mm": max_length},
            {
                "formula": "segment clearance - half widths",
                "minimum_clearance_mm": minimum_observed,
                "required_mm": min_clearance,
            },
        ]
        if problems:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 反馈布局存在 {len(problems)} 个问题",
                    evidence=evidence,
                    calculations=calculations,
                    missing=problems,
                    remediations=["把反馈分压靠近 FB 引脚、缩小 VFB 节点面积并远离 SW/电感噪声源"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 反馈铜长度和与开关铜间距满足声明边界",
                    evidence=evidence,
                    calculations=calculations,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


def _round_point(point: Iterable[float], layer: Any) -> tuple[int, int, str]:
    values = list(point)
    return (round(float(values[0]) * 1000), round(float(values[1]) * 1000), str(layer))


def _widest_path(
    project: dict[str, Any], net: str, start: list[float], end: list[float]
) -> float | None:
    tracks = _physical_tracks(project, net)
    if not tracks:
        return None
    graph: dict[tuple[int, int, str], list[tuple[tuple[int, int, str], float]]] = defaultdict(list)
    for track in tracks:
        points = track["points"]
        layer = track.get("layer", 1)
        width = float(track["width_mm"])
        for first, second in zip(points, points[1:]):
            a = _round_point(first, layer)
            b = _round_point(second, layer)
            graph[a].append((b, width))
            graph[b].append((a, width))
    for via in project.get("vias", []):
        if via.get("net") != net or "x_mm" not in via or "y_mm" not in via:
            continue
        width = float(via.get("pad_mm") or 0)
        a = _round_point((via["x_mm"], via["y_mm"]), 1)
        b = _round_point((via["x_mm"], via["y_mm"]), 2)
        graph[a].append((b, width))
        graph[b].append((a, width))
    layers = {node[2] for node in graph}
    starts = [node for node in graph if abs(node[0] - round(start[0] * 1000)) <= 2 and abs(node[1] - round(start[1] * 1000)) <= 2]
    targets = {node for node in graph if abs(node[0] - round(end[0] * 1000)) <= 2 and abs(node[1] - round(end[1] * 1000)) <= 2}
    if not starts or not targets:
        return None
    best: dict[tuple[int, int, str], float] = {}
    heap: list[tuple[float, tuple[int, int, str]]] = []
    for node in starts:
        best[node] = float("inf")
        heapq.heappush(heap, (-best[node], node))
    while heap:
        negative_width, node = heapq.heappop(heap)
        width = -negative_width
        if width < best.get(node, -1):
            continue
        if node in targets:
            return width
        for neighbor, edge_width in graph[node]:
            candidate = min(width, edge_width)
            if candidate > best.get(neighbor, -1):
                best[neighbor] = candidate
                heapq.heappush(heap, (-candidate, neighbor))
    return None


def _buck_return_paths(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-LAYOUT-RETURN-001")
    outcomes: list[RuleResult] = []
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        layout = component.get("params", {}).get("layout", {})
        paths = layout.get("return_paths", [])
        if not paths:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 未声明需要验证的返回路径",
                    evidence={"ref": ref},
                    missing=["layout.return_paths"],
                )
            )
            continue
        for index, path in enumerate(paths):
            name = str(path.get("name", f"return-{index + 1}"))
            net = path.get("net", "GND")
            start = path.get("start_mm")
            end = path.get("end_mm")
            minimum = as_float(path.get("min_width_mm"))
            evidence = {
                "ref": ref,
                "path": name,
                "net": net,
                "start_mm": start,
                "end_mm": end,
                "min_width_mm": minimum,
            }
            if not isinstance(start, list) or len(start) != 2 or not isinstance(end, list) or len(end) != 2 or minimum is None:
                outcomes.append(
                    _result(spec, Status.UNKNOWN, f"{ref} 返回路径 {name} 定义不完整", evidence=evidence, missing=["valid start/end/min_width"])
                )
                continue
            bottleneck = _widest_path(project, net, start, end)
            if bottleneck is None:
                outcomes.append(
                    _result(
                        spec,
                        Status.FAIL,
                        f"{ref} 在 {net} 铜层中找不到从起点到终点的连续返回路径",
                        evidence=evidence,
                        remediations=["补齐同网铜线/过孔连接，避免返回电流被迫绕行或跨分割"],
                    )
                )
            elif bottleneck < minimum:
                outcomes.append(
                    _result(
                        spec,
                        Status.FAIL,
                        f"{ref} 返回路径 {name} 最窄铜宽 {bottleneck:.3f} mm 小于 {minimum:g} mm",
                        evidence=evidence,
                        calculations=[{"formula": "widest-path bottleneck", "bottleneck_mm": bottleneck}],
                        remediations=["加宽返回路径细颈或增加并联铜/热过孔并重新做网络求解"],
                    )
                )
            else:
                outcomes.append(
                    _result(
                        spec,
                        Status.PASS,
                        f"{ref} 返回路径 {name} 连续且瓶颈宽度余量 {bottleneck - minimum:.3f} mm",
                        evidence=evidence,
                        calculations=[{"formula": "widest-path bottleneck", "bottleneck_mm": bottleneck}],
                    )
                )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有同步 Buck 转换器")


# ---------------------------------------------------------------------------
# Protection and load switch
# ---------------------------------------------------------------------------


def _protection_components(project: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item for item in project.get("components", []) if item.get("kind") in PROTECTION_KINDS
    ]


def _protection_coordination(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "PWR-PROTECTION-COORD-001")
    outcomes: list[RuleResult] = []
    for component in _protection_components(project):
        ref = str(component.get("ref", "PROTECTION"))
        kind = component.get("kind")
        params = component.get("params", {})
        evidence = {"ref": ref, "kind": kind, **params}
        if kind == "fuse":
            normal = as_float(params.get("normal_current_a"))
            hold = as_float(params.get("hold_current_a"))
            fault = as_float(params.get("fault_current_min_a"))
            trip_max = as_float(params.get("trip_current_max_a"))
            vin_max = as_float(params.get("max_voltage_v"))
            vrated = as_float(params.get("rated_voltage_v"))
            derating = as_float(params.get("current_derating_ratio"))
            missing = [
                name
                for name, value in (
                    ("normal_current_a", normal),
                    ("hold_current_a", hold),
                    ("fault_current_min_a", fault),
                    ("trip_current_max_a", trip_max),
                    ("max_voltage_v", vin_max),
                    ("rated_voltage_v", vrated),
                    ("current_derating_ratio", derating),
                )
                if value is None
            ]
            if missing:
                outcomes.append(
                    _result(spec, Status.UNKNOWN, f"{ref} 保险丝协调参数不足", evidence=evidence, missing=missing)
                )
                continue
            assert all(
                value is not None
                for value in (normal, hold, fault, trip_max, vin_max, vrated, derating)
            )
            problems = []
            if normal > hold * derating:
                problems.append("正常电流超过降额后的保持电流")
            if trip_max >= fault:
                problems.append("保险丝最大动作电流不低于最小故障电流，故障可能无法及时切断")
            if vin_max > vrated:
                problems.append("最大输入电压超过保险丝额定")
            calculations = [
                {"formula": "normal <= hold*derating", "allowed_normal_a": hold * derating, "margin_a": hold * derating - normal},
                {"formula": "trip_max < fault_min", "coordination_margin_a": fault - trip_max},
                {"formula": "Vin_max <= Vrated", "voltage_margin_v": vrated - vin_max},
            ]
            if problems:
                outcomes.append(
                    _result(
                        spec,
                        Status.FAIL,
                        f"{ref} 保险丝与负载/故障电流不协调",
                        evidence=evidence,
                        calculations=calculations,
                        missing=problems,
                        remediations=["选择保持电流、动作曲线和分断能力匹配的保险丝或改用有源限流"],
                    )
                )
            else:
                outcomes.append(
                    _result(spec, Status.PASS, f"{ref} 保险丝正常、故障与电压协调满足声明边界", evidence=evidence, calculations=calculations)
                )
        elif kind in {"load_switch", "efuse"}:
            normal = as_float(params.get("normal_current_a"))
            rated = as_float(params.get("rated_current_a"))
            derating = as_float(params.get("current_derating_ratio"))
            fault = as_float(params.get("fault_current_min_a"))
            limit = as_float(params.get("current_limit_max_a"))
            missing = [
                name
                for name, value in (
                    ("normal_current_a", normal),
                    ("rated_current_a", rated),
                    ("current_derating_ratio", derating),
                    ("fault_current_min_a", fault),
                    ("current_limit_max_a", limit),
                )
                if value is None
            ]
            if missing:
                outcomes.append(
                    _result(spec, Status.UNKNOWN, f"{ref} 负载开关/电子保险丝协调参数不足", evidence=evidence, missing=missing)
                )
                continue
            assert all(value is not None for value in (normal, rated, derating, fault, limit))
            problems = []
            if normal > rated * derating:
                problems.append("正常电流超过降额额定")
            if limit > fault:
                problems.append("最大限流值高于最小故障电流，保护边界不闭合")
            calculations = [
                {"formula": "normal <= rated*derating", "allowed_normal_a": rated * derating},
                {"formula": "current_limit_max <= fault_min", "coordination_margin_a": fault - limit},
            ]
            if problems:
                outcomes.append(
                    _result(
                        spec,
                        Status.FAIL,
                        f"{ref} 与下游故障电流保护边界不闭合",
                        evidence=evidence,
                        calculations=calculations,
                        missing=problems,
                        remediations=["降低限流阈值、提高故障源能力或选择额定电流更高的器件"],
                    )
                )
            else:
                outcomes.append(
                    _result(spec, Status.PASS, f"{ref} 正常电流和限流边界与下游协调", evidence=evidence, calculations=calculations)
                )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 的 {kind} 保护协调模型尚未实现",
                    evidence=evidence,
                    missing=["supported protection coordination model"],
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有负载开关、电子保险丝或保险丝")


ADVANCED_RULES: list[RuleSpec] = [
    RuleSpec("BUCK-OPERATING-001", "同步 Buck 输入范围、UVLO 与占空比", "buck", "schematic", "blocker", _buck_operating),
    RuleSpec("BUCK-FEEDBACK-001", "同步 Buck 反馈分压最坏误差", "buck", "schematic", "blocker", _buck_feedback),
    RuleSpec("BUCK-INDUCTOR-001", "同步 Buck 电感纹波与应力", "buck", "schematic", "blocker", _buck_inductor),
    RuleSpec("BUCK-CAP-OUTPUT-001", "同步 Buck 输出电容纹波、RMS 与降额", "buck", "schematic", "blocker", _buck_output_caps),
    RuleSpec("BUCK-CAP-INPUT-001", "同步 Buck 输入电容 RMS、容值与降额", "buck", "schematic", "blocker", _buck_input_caps),
    RuleSpec("BUCK-LOSS-THERMAL-001", "同步 Buck 损耗、效率与结温", "buck", "both", "blocker", _buck_loss_thermal),
    RuleSpec("BUCK-CURRENT-LIMIT-001", "同步 Buck 额定输出与最小限流", "buck", "schematic", "blocker", _buck_current_limit),
    RuleSpec("BUCK-LAYOUT-HOTLOOP-001", "同步 Buck 输入输出高频环路距离", "buck", "pcb", "error", _buck_layout_hotloop),
    RuleSpec("BUCK-LAYOUT-SW-001", "同步 Buck 开关节点铜面积", "buck", "pcb", "error", _buck_layout_switch_node),
    RuleSpec("BUCK-LAYOUT-FEEDBACK-001", "同步 Buck 反馈铜长度与间距", "buck", "pcb", "error", _buck_feedback_layout),
    RuleSpec("BUCK-LAYOUT-RETURN-001", "同步 Buck 返回路径连续性与瓶颈", "buck", "pcb", "blocker", _buck_return_paths),
    RuleSpec("PWR-PROTECTION-COORD-001", "保护器件与负载/故障电流协调", "power", "schematic", "blocker", _protection_coordination),
]

