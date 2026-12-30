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
            "tolerance": as_float(
                item.get("tolerance", item.get("capacitance_tolerance", 0.0))
            ),
            "esr_tolerance": as_float(item.get("esr_tolerance", 0.0)),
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


def _buck_worst_case(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "BUCK-WORST-CASE-001")
    outcomes: list[RuleResult] = []
    environment = _environment(project)
    for component in _buck_components(project):
        ref = str(component.get("ref", "BUCK"))
        card = _card_for(component)
        values, missing = _buck_base_values(project, component, card)
        params = component.get("params", {})
        feedback = params.get("feedback", {})
        inductor = params.get("inductor", {})
        inductance = as_float(inductor.get("inductance_h"))
        inductance_tol = as_float(inductor.get("tolerance"))
        saturation = as_float(inductor.get("saturation_current_a"))
        rated_rms = as_float(inductor.get("rated_rms_current_a"))
        dcr = as_float(inductor.get("dcr_ohm"))
        core_loss = as_float(inductor.get("core_loss_w"))
        switching_loss = as_float(params.get("switching_loss_w"))
        tempco = as_float(params.get("mosfet_tempco_per_c"))
        saturation_margin = as_float(params.get("required_saturation_margin", 0.0))
        resistor_tolerance = as_float(feedback.get("resistor_tolerance"))
        load_min = as_float(params.get("output_current_min_a", values.get("iout_a")))
        allowed_output_tol = as_float(params.get("output_voltage_tolerance"))
        max_output_ripple = as_float(params.get("max_output_ripple_v"))
        caps_out, missing_out = _buck_capacitor_data(params, "output_capacitors")
        caps_in, missing_in = _buck_capacitor_data(params, "input_capacitors")
        missing.extend(missing_out)
        missing.extend(missing_in)
        ambient_range = params.get("ambient_range_c", [environment.get("ambient_c")] * 2)
        ambient_min = as_float(ambient_range[0]) if isinstance(ambient_range, list) and len(ambient_range) == 2 else None
        ambient_max = as_float(ambient_range[1]) if isinstance(ambient_range, list) and len(ambient_range) == 2 else None
        required_checks = {
            "params.inductor.inductance_h": inductance,
            "params.inductor.tolerance": inductance_tol,
            "params.inductor.saturation_current_a": saturation,
            "params.inductor.rated_rms_current_a": rated_rms,
            "params.inductor.dcr_ohm": dcr,
            "params.inductor.core_loss_w": core_loss,
            "params.switching_loss_w": switching_loss,
            "params.mosfet_tempco_per_c": tempco,
            "params.feedback.resistor_tolerance": resistor_tolerance,
            "params.output_current_min_a": load_min,
            "params.output_voltage_tolerance": allowed_output_tol,
            "params.max_output_ripple_v": max_output_ripple,
            "params.ambient_range_c[0]": ambient_min,
            "params.ambient_range_c[1]": ambient_max,
            "card.vfb_min_v": card.get("vfb_min_v").value if card and card.has("vfb_min_v") else None,
            "card.vfb_typ_v": card.get("vfb_typ_v").value if card and card.has("vfb_typ_v") else None,
            "card.vfb_max_v": card.get("vfb_max_v").value if card and card.has("vfb_max_v") else None,
            "card.rds_on_high_typ_ohm": card.get("rds_on_high_typ_ohm").value if card and card.has("rds_on_high_typ_ohm") else None,
            "card.rds_on_low_typ_ohm": card.get("rds_on_low_typ_ohm").value if card and card.has("rds_on_low_typ_ohm") else None,
            "card.theta_ja_c_per_w": card.get("theta_ja_c_per_w").value if card and card.has("theta_ja_c_per_w") else None,
            "card.tj_rec_max_c": card.get("tj_rec_max_c").value if card and card.has("tj_rec_max_c") else None,
            "card.iq_typ_a": card.get("iq_typ_a").value if card and card.has("iq_typ_a") else None,
        }
        missing.extend(name for name, value in required_checks.items() if value is None)
        if any(cap["tolerance"] is None or cap["esr_tolerance"] is None for cap in [*caps_out, *caps_in]):
            missing.append("capacitor tolerance/esr_tolerance")
        evidence = {
            "ref": ref,
            "vin_corners_v": [values.get("vin_min_v"), values.get("vin_nom_v"), values.get("vin_max_v")],
            "load_corners_a": [load_min, values.get("iout_a")],
            "ambient_range_c": [ambient_min, ambient_max],
            "inductor_tolerance": inductance_tol,
            "resistor_tolerance": resistor_tolerance,
            "output_capacitors": caps_out,
            "input_capacitors": caps_in,
        }
        if missing:
            outcomes.append(
                _result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 最坏工况模型证据不完整",
                    evidence=evidence,
                    missing=sorted(set(missing)),
                )
            )
            continue
        assert card is not None
        vin_corners = [float(values["vin_min_v"]), float(values["vin_nom_v"]), float(values["vin_max_v"])]
        iout_min = float(load_min)
        iout_max = float(values["iout_a"])
        l_min = float(inductance) * (1.0 - float(inductance_tol))
        l_max = float(inductance) * (1.0 + float(inductance_tol))
        r_top = float(feedback["top_ohm"])
        r_bottom = float(feedback["bottom_ohm"])
        tol = float(resistor_tolerance)
        vfb_min = card.get("vfb_min_v").value
        vfb_typ = card.get("vfb_typ_v").value
        vfb_max = card.get("vfb_max_v").value
        v_ref_min = vfb_typ * (1.0 + r_top * (1.0 - tol) / (r_bottom * (1.0 + tol)))
        v_ref_max = vfb_typ * (1.0 + r_top * (1.0 + tol) / (r_bottom * (1.0 - tol)))
        output_min = vfb_min * (1.0 + r_top * (1.0 - tol) / (r_bottom * (1.0 + tol)))
        output_max = vfb_max * (1.0 + r_top * (1.0 + tol) / (r_bottom * (1.0 - tol)))
        nominal_output = float(values["vout_v"])
        allowed_min = nominal_output * (1.0 - float(allowed_output_tol))
        allowed_max = nominal_output * (1.0 + float(allowed_output_tol))
        ripple_corners = []
        for vin in vin_corners:
            for load in (iout_min, iout_max):
                for inductance_value, label in ((l_min, "min"), (l_max, "max")):
                    solved = _ripple_values(
                        vin_v=vin,
                        vout_v=nominal_output,
                        iout_a=load,
                        inductance_h=inductance_value,
                        fsw_hz=float(values["fsw_hz"]),
                    )
                    if solved:
                        ripple_corners.append(
                            {"vin_v": vin, "iout_a": load, "inductance": label, **solved}
                        )
        ripple_worst = max(ripple_corners, key=lambda item: item["ripple_current_a"])
        peak_worst = max(ripple_corners, key=lambda item: item["peak_current_a"])
        rms_worst = max(ripple_corners, key=lambda item: item["inductor_rms_current_a"])
        total_cout_min = sum(
            cap["count"] * cap["effective_capacitance_f"] * (1.0 - cap["tolerance"])
            for cap in caps_out
        )
        esr_cout_max = 1.0 / sum(
            cap["count"] / (cap["esr_ohm"] * (1.0 + cap["esr_tolerance"]))
            for cap in caps_out
        )
        output_ripple_max = (
            ripple_worst["ripple_current_a"] * esr_cout_max
            + ripple_worst["ripple_current_a"]
            / (8.0 * float(values["fsw_hz"]) * total_cout_min)
        )
        total_cin_min = sum(
            cap["count"] * cap["effective_capacitance_f"] * (1.0 - cap["tolerance"])
            for cap in caps_in
        )
        input_rating = sum(cap["count"] * cap["ripple_current_rms_a"] for cap in caps_in)
        input_rms_corners = []
        for vin in vin_corners:
            solved = _ripple_values(
                vin_v=vin,
                vout_v=nominal_output,
                iout_a=iout_max,
                inductance_h=l_min,
                fsw_hz=float(values["fsw_hz"]),
            )
            if solved:
                current_rms = math.sqrt(
                    iout_max**2 * solved["duty"] * (1.0 - solved["duty"])
                    + solved["ripple_current_a"] ** 2 / 12.0
                )
                input_rms_corners.append({"vin_v": vin, **solved, "icin_rms_a": current_rms})
        input_rms_worst = max(input_rms_corners, key=lambda item: item["icin_rms_a"])
        thermal_corners = []
        esr_cin_max = 1.0 / sum(
            cap["count"] / (cap["esr_ohm"] * (1.0 + cap["esr_tolerance"]))
            for cap in caps_in
        )
        for vin in vin_corners:
            solved = _ripple_values(
                vin_v=vin,
                vout_v=nominal_output,
                iout_a=iout_max,
                inductance_h=l_min,
                fsw_hz=float(values["fsw_hz"]),
            )
            if not solved:
                continue
            duty = solved["duty"]
            il2 = solved["inductor_rms_current_a"] ** 2
            icout = solved["ripple_current_a"] / math.sqrt(12.0)
            icin = math.sqrt(iout_max**2 * duty * (1.0 - duty) + solved["ripple_current_a"] ** 2 / 12.0)
            tj = float(ambient_max)
            for _ in range(30):
                factor = max(0.2, 1.0 + float(tempco) * (tj - 25.0))
                p_hs = il2 * duty * card.get("rds_on_high_typ_ohm").value * factor
                p_ls = il2 * (1.0 - duty) * card.get("rds_on_low_typ_ohm").value * factor
                p_loss = (
                    p_hs + p_ls + iout_max**2 * float(dcr) + float(core_loss)
                    + float(switching_loss) + vin * card.get("iq_typ_a").value
                    + icout**2 * esr_cout_max + icin**2 * esr_cin_max
                )
                new_tj = float(ambient_max) + p_loss * card.get("theta_ja_c_per_w").value
                if abs(new_tj - tj) < 0.01:
                    tj = new_tj
                    break
                tj = new_tj
            pout = nominal_output * iout_max
            thermal_corners.append(
                {
                    "vin_v": vin,
                    "iout_a": iout_max,
                    "ambient_c": ambient_max,
                    "loss_w": p_loss,
                    "junction_temp_c": tj,
                    "efficiency": pout / (pout + p_loss),
                }
            )
        thermal_worst = max(thermal_corners, key=lambda item: item["junction_temp_c"])
        problems: list[str] = []
        if output_min < allowed_min or output_max > allowed_max:
            problems.append(
                f"最坏输出范围 {output_min:.3f}–{output_max:.3f} V 超出 {allowed_min:.3f}–{allowed_max:.3f} V"
            )
        if peak_worst["peak_current_a"] * (1.0 + float(saturation_margin)) > float(saturation):
            problems.append("最坏峰值电感电流超过饱和电流与裕量")
        if rms_worst["inductor_rms_current_a"] > float(rated_rms):
            problems.append("最坏电感 RMS 电流超过温升额定")
        if output_ripple_max > float(max_output_ripple):
            problems.append("最坏输出纹波超过预算")
        if input_rms_worst["icin_rms_a"] > input_rating:
            problems.append("最坏输入电容 RMS 超过并联额定")
        if total_cin_min < card.get("input_decoupling_min_f").value:
            problems.append("容差后的输入有效容值低于推荐值")
        if thermal_worst["junction_temp_c"] > card.get("tj_rec_max_c").value:
            problems.append("最坏工况估算结温超过推荐上限")
        calculations = [
            {
                "formula": "VFB and resistor tolerance envelope",
                "typ_vfb_output_min_v": min(v_ref_min, v_ref_max),
                "typ_vfb_output_max_v": max(v_ref_min, v_ref_max),
                "full_output_min_v": output_min,
                "full_output_max_v": output_max,
                "allowed_min_v": allowed_min,
                "allowed_max_v": allowed_max,
            },
            {
                "formula": "max ripple over Vin/load/inductance corners",
                "corner": ripple_worst,
                "peak_worst": peak_worst,
                "rms_worst": rms_worst,
            },
            {
                "formula": "maximum output ripple with minimum Ceff and maximum ESR",
                "total_output_ceff_min_f": total_cout_min,
                "parallel_output_esr_max_ohm": esr_cout_max,
                "output_ripple_max_v": output_ripple_max,
                "input_rms_worst": input_rms_worst,
                "input_rating_a": input_rating,
            },
            {
                "formula": "maximum self-heated Tj over Vin and ambient corners",
                "worst_corner": thermal_worst,
                "recommended_tj_max_c": card.get("tj_rec_max_c").value,
            },
        ]
        if problems:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 最坏工况发现 {len(problems)} 个越限项",
                    evidence=evidence,
                    calculations=calculations,
                    missing=problems,
                    remediations=[
                        "优先修复说明的最坏工况主导项，再重新运行全部 corner",
                        "不要只提高标称点余量；需要覆盖容差、温度与输入/负载边界",
                    ],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 声明的输入/负载/温度/器件容差组合均满足边界",
                    evidence=evidence,
                    calculations=calculations,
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


def _inrush_energy(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "PWR-INRUSH-ENERGY-001")
    outcomes: list[RuleResult] = []
    for component in _protection_components(project):
        params = component.get("params", {})
        model = params.get("inrush_model")
        if not isinstance(model, dict):
            continue
        ref = str(component.get("ref", "PROTECTION"))
        fields = {
            "output_capacitance_f": as_float(model.get("output_capacitance_f")),
            "output_voltage_v": as_float(model.get("output_voltage_v")),
            "soft_start_time_s": as_float(model.get("soft_start_time_s")),
            "inrush_current_limit_a": as_float(model.get("inrush_current_limit_a")),
            "i2t_rating_a2s": as_float(model.get("i2t_rating_a2s")),
            "current_derating_ratio": as_float(model.get("current_derating_ratio", 1.0)),
        }
        missing = [name for name, value in fields.items() if value is None]
        evidence = {"ref": ref, **fields}
        if missing:
            outcomes.append(
                _result(spec, Status.UNKNOWN, f"{ref} 启动能量模型不完整", evidence=evidence, missing=missing)
            )
            continue
        c = float(fields["output_capacitance_f"])
        v = float(fields["output_voltage_v"])
        t = float(fields["soft_start_time_s"])
        if c <= 0 or v <= 0 or t <= 0:
            outcomes.append(
                _result(spec, Status.FAIL, f"{ref} 启动能量输入必须为正", evidence=evidence)
            )
            continue
        charge = c * v
        energy = 0.5 * c * v * v
        average_current = charge / t
        inrush_i2t = charge * charge / t
        allowed_current = float(fields["inrush_current_limit_a"]) * float(fields["current_derating_ratio"])
        problems = []
        if average_current > allowed_current:
            problems.append(
                f"软启动平均电流 {average_current:g} A 超过降额限值 {allowed_current:g} A"
            )
        if inrush_i2t > float(fields["i2t_rating_a2s"]):
            problems.append(
                f"启动 I²t {inrush_i2t:g} A²s 超过额定 {fields['i2t_rating_a2s']:g}"
            )
        calculations = [
            {"formula": "Q = C * V", "charge_c": charge},
            {"formula": "E = 0.5 * C * V^2", "energy_j": energy},
            {"formula": "Iavg = Q / t_soft", "average_current_a": average_current, "allowed_a": allowed_current},
            {"formula": "I2t = Q^2 / t_soft", "i2t_a2s": inrush_i2t, "rating_a2s": fields["i2t_rating_a2s"]},
        ]
        if problems:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{ref} 启动能量存在 {len(problems)} 个问题",
                    evidence=evidence,
                    calculations=calculations,
                    missing=problems,
                    remediations=["延长软启动时间、降低输出电容或选择限流/SOA 额定更高的保护器件"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{ref} 启动平均电流与 I²t 均满足声明边界",
                    evidence=evidence,
                    calculations=calculations,
                )
            )
    if not outcomes:
        return combine_results(spec, [], not_applicable_summary="没有提供启动能量模型的负载开关或电子保险丝")
    return combine_results(spec, outcomes, not_applicable_summary="没有提供启动能量模型的负载开关或电子保险丝")


def _holdup(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in ADVANCED_RULES if rule.rule_id == "PWR-HOLDUP-001")
    outcomes: list[RuleResult] = []
    for index, event in enumerate(project.get("hold_up", []), start=1):
        name = str(event.get("name", f"hold-up-{index}"))
        fields = {
            "capacitance_effective_f": as_float(event.get("capacitance_effective_f")),
            "voltage_start_v": as_float(event.get("voltage_start_v")),
            "voltage_end_v": as_float(event.get("voltage_end_v")),
            "load_power_w": as_float(event.get("load_power_w")),
            "efficiency": as_float(event.get("efficiency", 1.0)),
            "required_hold_time_s": as_float(event.get("required_hold_time_s")),
        }
        missing = [field for field, value in fields.items() if value is None]
        evidence = {"name": name, **fields}
        if missing:
            outcomes.append(
                _result(spec, Status.UNKNOWN, f"{name} 掉电保持模型不完整", evidence=evidence, missing=missing)
            )
            continue
        c = float(fields["capacitance_effective_f"])
        vstart = float(fields["voltage_start_v"])
        vend = float(fields["voltage_end_v"])
        power = float(fields["load_power_w"])
        efficiency = float(fields["efficiency"])
        required_time = float(fields["required_hold_time_s"])
        if c <= 0 or power <= 0 or efficiency <= 0 or vstart <= vend:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{name} 的电容、负载、效率或电压下降范围定义无效",
                    evidence=evidence,
                )
            )
            continue
        stored_energy = 0.5 * c * (vstart * vstart - vend * vend) * efficiency
        hold_time = stored_energy / power
        required_c = 2.0 * power * required_time / (
            efficiency * (vstart * vstart - vend * vend)
        )
        calculations = [
            {
                "formula": "Eavailable = 0.5*Ceff*(Vstart^2-Vend^2)*eta",
                "usable_energy_j": stored_energy,
            },
            {
                "formula": "thold = Eavailable / Pload",
                "available_hold_time_s": hold_time,
                "required_hold_time_s": required_time,
                "time_margin_s": hold_time - required_time,
            },
            {
                "formula": "Creq = 2*P*t / (eta*(Vstart^2-Vend^2))",
                "required_effective_capacitance_f": required_c,
            },
        ]
        if hold_time < required_time:
            outcomes.append(
                _result(
                    spec,
                    Status.FAIL,
                    f"{name} 可用保持时间 {hold_time * 1000:.2f} ms 低于需求 {required_time * 1000:.2f} ms",
                    evidence=evidence,
                    calculations=calculations,
                    remediations=["增加有效储能电容、降低输入截止前的负载功率或提高转换效率"],
                )
            )
        else:
            outcomes.append(
                _result(
                    spec,
                    Status.PASS,
                    f"{name} 掉电保持时间余量 {(hold_time - required_time) * 1000:.2f} ms",
                    evidence=evidence,
                    calculations=calculations,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有掉电保持事件")


ADVANCED_RULES: list[RuleSpec] = [
    RuleSpec("BUCK-OPERATING-001", "同步 Buck 输入范围、UVLO 与占空比", "buck", "schematic", "blocker", _buck_operating),
    RuleSpec("BUCK-FEEDBACK-001", "同步 Buck 反馈分压最坏误差", "buck", "schematic", "blocker", _buck_feedback),
    RuleSpec("BUCK-INDUCTOR-001", "同步 Buck 电感纹波与应力", "buck", "schematic", "blocker", _buck_inductor),
    RuleSpec("BUCK-CAP-OUTPUT-001", "同步 Buck 输出电容纹波、RMS 与降额", "buck", "schematic", "blocker", _buck_output_caps),
    RuleSpec("BUCK-CAP-INPUT-001", "同步 Buck 输入电容 RMS、容值与降额", "buck", "schematic", "blocker", _buck_input_caps),
    RuleSpec("BUCK-LOSS-THERMAL-001", "同步 Buck 损耗、效率与结温", "buck", "both", "blocker", _buck_loss_thermal),
    RuleSpec("BUCK-CURRENT-LIMIT-001", "同步 Buck 额定输出与最小限流", "buck", "schematic", "blocker", _buck_current_limit),
    RuleSpec("BUCK-WORST-CASE-001", "同步 Buck 多工况与容差包络", "buck", "both", "blocker", _buck_worst_case),
    RuleSpec("BUCK-LAYOUT-HOTLOOP-001", "同步 Buck 输入输出高频环路距离", "buck", "pcb", "error", _buck_layout_hotloop),
    RuleSpec("BUCK-LAYOUT-SW-001", "同步 Buck 开关节点铜面积", "buck", "pcb", "error", _buck_layout_switch_node),
    RuleSpec("BUCK-LAYOUT-FEEDBACK-001", "同步 Buck 反馈铜长度与间距", "buck", "pcb", "error", _buck_feedback_layout),
    RuleSpec("BUCK-LAYOUT-RETURN-001", "同步 Buck 返回路径连续性与瓶颈", "buck", "pcb", "blocker", _buck_return_paths),
    RuleSpec("PWR-PROTECTION-COORD-001", "保护器件与负载/故障电流协调", "power", "schematic", "blocker", _protection_coordination),
    RuleSpec("PWR-INRUSH-ENERGY-001", "软启动浪涌电流与 I²t 能量", "power", "schematic", "blocker", _inrush_energy),
    RuleSpec("PWR-HOLDUP-001", "掉电保持时间与有效储能", "power", "both", "blocker", _holdup),
]

