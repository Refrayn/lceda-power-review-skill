from __future__ import annotations

from typing import Any, Iterable

from .core import (
    RuleResult,
    RuleSpec,
    Status,
    as_float,
    base_result,
    cards_by_kind,
    combine_results,
    net_by_name,
    placement_map,
)
from .geometry import (
    distance_to_board_edge,
    inside_rectangle,
    pair_count,
    point_distance,
    polyline_length,
    segment_distance,
    segments_from_points,
)

COPPER_RESISTIVITY_OHM_MM2_PER_M = 0.017241


def _env(project: dict[str, Any]) -> dict[str, Any]:
    value = project.get("environment", {})
    return value if isinstance(value, dict) else {}


def _fabrication(project: dict[str, Any]) -> dict[str, Any]:
    value = project.get("fabrication", {})
    return value if isinstance(value, dict) else {}


def _net_range(
    project: dict[str, Any], net_name: str | None
) -> tuple[float | None, float | None]:
    net = net_by_name(project, net_name)
    if not net:
        return None, None
    minimum = as_float(net.get("voltage_min_v", net.get("voltage_nominal_v")))
    maximum = as_float(net.get("voltage_max_v", net.get("voltage_nominal_v")))
    return minimum, maximum


def _object_result(
    spec: RuleSpec,
    status: Status,
    summary: str,
    evidence: dict[str, Any] | None = None,
    calculation: dict[str, Any] | None = None,
    missing: Iterable[str] = (),
    remediations: Iterable[str] = (),
) -> RuleResult:
    return base_result(
        spec,
        status,
        summary,
        evidence=[evidence] if evidence else [],
        calculations=[calculation] if calculation else [],
        missing=missing,
        remediations=remediations,
    )


def _missing_fields(mapping: dict[str, Any], fields: Iterable[str]) -> list[str]:
    return [field for field in fields if as_float(mapping.get(field)) is None]


# ---------------------------------------------------------------------------
# PowerRule
# ---------------------------------------------------------------------------


def _ldo_current(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "PWR-LDO-CURRENT-001")
    outcomes: list[RuleResult] = []
    for component in cards_by_kind(project, "ldo"):
        ref = str(component.get("ref", "unnamed-LDO"))
        params = component.get("params", {})
        load = as_float(params.get("load_current_a"))
        rated = as_float(params.get("rated_output_a"))
        evidence = {"ref": ref, "file": "components", "load_current_a": load, "rated_output_a": rated}
        missing = []
        if load is None:
            missing.append("params.load_current_a")
        if rated is None:
            missing.append("params.rated_output_a")
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 缺少负载或额定输出电流",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert load is not None and rated is not None
        margin = rated - load
        calculation = {
            "formula": "rated_output_a - load_current_a",
            "margin_a": margin,
        }
        if load > rated:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{ref} 负载电流 {load:g} A 超过额定 {rated:g} A",
                    evidence,
                    calculation,
                    remediations=[
                        "降低该支路最坏负载并重新核算",
                        "选择额定电流更高的稳压器或改用开关供电方案",
                    ],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{ref} 负载电流余量为 {margin:g} A",
                    evidence,
                    calculation,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有线性稳压器")


def _ldo_dropout(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "PWR-LDO-DROPOUT-001")
    outcomes: list[RuleResult] = []
    for component in cards_by_kind(project, "ldo"):
        ref = str(component.get("ref", "unnamed-LDO"))
        params = component.get("params", {})
        nets = component.get("nets", {})
        vin_min, _ = _net_range(project, nets.get("vin"))
        vout = as_float(params.get("output_voltage_v"))
        if vout is None:
            net = net_by_name(project, nets.get("vout"))
            vout = as_float(net.get("voltage_nominal_v")) if net else None
        dropout = as_float(params.get("dropout_v"))
        missing = []
        if vin_min is None:
            missing.append("vin net voltage_min_v")
        if vout is None:
            missing.append("params.output_voltage_v/vout net")
        if dropout is None:
            missing.append("params.dropout_v")
        evidence = {
            "ref": ref,
            "input_net": nets.get("vin"),
            "vin_min_v": vin_min,
            "vout_v": vout,
            "dropout_v": dropout,
        }
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 缺少压差审查参数",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert vin_min is not None and vout is not None and dropout is not None
        required = vout + dropout
        margin = vin_min - required
        calculation = {
            "formula": "vin_min_v - (output_voltage_v + dropout_v)",
            "required_vin_min_v": required,
            "margin_v": margin,
        }
        if margin < 0:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{ref} 最坏输入仅 {vin_min:g} V，低于所需 {required:g} V",
                    evidence,
                    calculation,
                    remediations=[
                        "降低前级电压与输出之间的压差需求或提高最小输入电压",
                        "改用压差更低或拓扑不同的稳压方案",
                    ],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{ref} 最坏输入压差余量为 {margin:g} V",
                    evidence,
                    calculation,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有线性稳压器")


def ldo_junction_temperature(
    project: dict[str, Any], component: dict[str, Any]
) -> dict[str, Any]:
    params = component.get("params", {})
    nets = component.get("nets", {})
    _, vin_max = _net_range(project, nets.get("vin"))
    vout = as_float(params.get("output_voltage_v"))
    if vout is None:
        net = net_by_name(project, nets.get("vout"))
        vout = as_float(net.get("voltage_nominal_v")) if net else None
    load = as_float(params.get("load_current_a"))
    theta = as_float(params.get("theta_ja_c_per_w"))
    ambient = as_float(_env(project).get("ambient_c"))
    quiescent = as_float(params.get("quiescent_current_a"))
    if quiescent is None:
        quiescent = 0.0
    missing = []
    if vin_max is None:
        missing.append("vin net voltage_max_v")
    if vout is None:
        missing.append("output_voltage_v")
    if load is None:
        missing.append("load_current_a")
    if theta is None:
        missing.append("theta_ja_c_per_w")
    if ambient is None:
        missing.append("environment.ambient_c")
    if missing:
        return {
            "value": None,
            "missing": missing,
            "inputs": {},
            "power_w": None,
        }
    assert (
        vin_max is not None
        and vout is not None
        and load is not None
        and theta is not None
        and ambient is not None
    )
    power = max(0.0, vin_max - vout) * load + vin_max * quiescent
    junction = ambient + power * theta
    return {
        "value": junction,
        "missing": [],
        "inputs": {
            "vin_max_v": vin_max,
            "output_voltage_v": vout,
            "load_current_a": load,
            "theta_ja_c_per_w": theta,
            "ambient_c": ambient,
            "quiescent_current_a": quiescent,
        },
        "power_w": power,
    }


def _ldo_thermal(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "PWR-LDO-THERMAL-001")
    outcomes: list[RuleResult] = []
    for component in cards_by_kind(project, "ldo"):
        ref = str(component.get("ref", "unnamed-LDO"))
        metric = ldo_junction_temperature(project, component)
        evidence = {"ref": ref, **metric["inputs"]}
        if metric["value"] is None:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 缺少结温计算所需证据",
                    evidence,
                    missing=metric["missing"],
                )
            )
            continue
        max_tj = as_float(component.get("params", {}).get("max_tj_c"))
        if max_tj is None:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 缺少数据手册允许的最高结温",
                    evidence,
                    {"power_w": metric["power_w"], "junction_temp_c": metric["value"]},
                    missing=["params.max_tj_c"],
                )
            )
            continue
        junction = float(metric["value"])
        margin = max_tj - junction
        calculation = {
            "formula": "p_dissipation_w = max(0, vin_max - vout) * load_current + vin_max * quiescent",
            "power_dissipation_w": metric["power_w"],
            "formula_tj": "junction_temp_c = ambient_c + p_dissipation_w * theta_ja_c_per_w",
            "junction_temp_c": junction,
            "max_tj_c": max_tj,
            "temperature_margin_c": margin,
        }
        evidence["max_tj_c"] = max_tj
        if junction > max_tj:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{ref} 估算结温 {junction:.1f} °C 超过允许 {max_tj:g} °C",
                    evidence,
                    calculation,
                    remediations=[
                        "降低前级输入电压、输出电流或环境温度后重新计算",
                        "改善封装散热与铜面积并采用数据手册对应热阻复算",
                        "改用开关稳压器或分担热耗散",
                    ],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{ref} 估算结温余量为 {margin:.1f} °C",
                    evidence,
                    calculation,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有线性稳压器")


def _inductor_stress(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "PWR-INDUCTOR-001")
    outcomes: list[RuleResult] = []
    for component in cards_by_kind(project, "inductor"):
        ref = str(component.get("ref", "unnamed-inductor"))
        params = component.get("params", {})
        peak = as_float(params.get("peak_current_a"))
        saturation = as_float(params.get("saturation_current_a"))
        rms = as_float(params.get("rms_current_a"))
        rated_rms = as_float(params.get("rated_rms_current_a"))
        if peak is None and rms is None:
            continue
        evidence = {
            "ref": ref,
            "peak_current_a": peak,
            "saturation_current_a": saturation,
            "rms_current_a": rms,
            "rated_rms_current_a": rated_rms,
        }
        missing = []
        for name, value in (
            ("params.peak_current_a", peak),
            ("params.saturation_current_a", saturation),
            ("params.rms_current_a", rms),
            ("params.rated_rms_current_a", rated_rms),
        ):
            if value is None:
                missing.append(name)
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 缺少电感应力参数",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert (
            peak is not None
            and saturation is not None
            and rms is not None
            and rated_rms is not None
        )
        failures = []
        if peak >= saturation:
            failures.append("峰值电流达到或超过饱和电流")
        if rms > rated_rms:
            failures.append("有效值电流超过温升额定值")
        calculations = [
            {
                "formula": "saturation_current_a - peak_current_a",
                "saturation_margin_a": saturation - peak,
            },
            {
                "formula": "rated_rms_current_a - rms_current_a",
                "rms_margin_a": rated_rms - rms,
            },
        ]
        if failures:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{ref}：" + "；".join(failures),
                    evidence,
                    calculations[0],
                    remediations=["选择饱和电流和温升额定值更高的电感并重新核算纹波"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{ref} 的峰值与有效值电流均未超过声明额定值",
                    evidence,
                    calculations[0],
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有功率电感")


def _trace_voltage_drop(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "PWR-TRACE-DROP-001")
    outcomes: list[RuleResult] = []
    copper_default = as_float(_fabrication(project).get("copper_thickness_mm"))
    for trace in project.get("traces", []):
        current = as_float(trace.get("current_a"))
        if current is None or current <= 0:
            continue
        trace_id = str(trace.get("id", "unnamed-trace"))
        width = as_float(trace.get("width_mm"))
        copper = as_float(trace.get("copper_thickness_mm", copper_default))
        length = as_float(trace.get("length_mm"))
        if length is None and trace.get("points"):
            length = polyline_length(trace["points"])
        max_drop = as_float(trace.get("max_voltage_drop_v"))
        evidence = {
            "trace_id": trace_id,
            "net": trace.get("net"),
            "current_a": current,
            "width_mm": width,
            "copper_thickness_mm": copper,
            "length_mm": length,
            "max_voltage_drop_v": max_drop,
        }
        missing = []
        for name, value in (
            ("width_mm", width),
            ("copper_thickness_mm", copper),
            ("length_mm/points", length),
            ("max_voltage_drop_v", max_drop),
        ):
            if value is None:
                missing.append(name)
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{trace_id} 缺少压降审查参数",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert (
            width is not None
            and copper is not None
            and length is not None
            and max_drop is not None
        )
        cross_section = width * copper
        resistance = (
            COPPER_RESISTIVITY_OHM_MM2_PER_M * (length / 1000.0) / cross_section
        )
        drop = current * resistance
        calculation = {
            "formula_r": "rho * (length_mm / 1000) / (width_mm * copper_thickness_mm)",
            "resistivity_ohm_mm2_per_m": COPPER_RESISTIVITY_OHM_MM2_PER_M,
            "resistance_ohm": resistance,
            "formula_drop": "current_a * resistance_ohm",
            "voltage_drop_v": drop,
            "max_voltage_drop_v": max_drop,
            "margin_v": max_drop - drop,
        }
        if drop > max_drop:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{trace_id} 压降 {drop:.4f} V 超过预算 {max_drop:.4f} V",
                    evidence,
                    calculation,
                    remediations=[
                        "加宽该网络走线或增加并联铜皮/路径",
                        "缩短大电流路径或提高铜厚",
                    ],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{trace_id} 压降余量为 {max_drop - drop:.4f} V",
                    evidence,
                    calculation,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="没有声明电流预算的走线")


def _via_current(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "PWR-VIA-CURRENT-001")
    outcomes: list[RuleResult] = []
    default_rating = as_float(_fabrication(project).get("rated_current_a_per_via"))
    for via in project.get("vias", []):
        current = as_float(via.get("current_a"))
        if current is None or current <= 0:
            continue
        via_id = str(via.get("id", "unnamed-via"))
        count = as_float(via.get("count", 1))
        rating = as_float(via.get("rated_current_a_per_via", default_rating))
        evidence = {
            "via_id": via_id,
            "net": via.get("net"),
            "current_a": current,
            "count": count,
            "rated_current_a_per_via": rating,
        }
        missing = []
        if count is None or count <= 0:
            missing.append("count")
        if rating is None:
            missing.append("rated_current_a_per_via")
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{via_id} 缺少过孔载流证据",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert count is not None and rating is not None
        required = current / count
        total_rating = count * rating
        calculation = {
            "formula": "current_a / count",
            "current_per_via_a": required,
            "total_declared_rating_a": total_rating,
            "margin_a": total_rating - current,
        }
        if required > rating:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{via_id} 每孔需承载 {required:.3f} A，超过声明值 {rating:.3f} A",
                    evidence,
                    calculation,
                    remediations=["增加并联过孔数量或采用经确认的更高载流过孔设计"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{via_id} 过孔组电流余量为 {total_rating - current:.3f} A",
                    evidence,
                    calculation,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="没有声明电流预算的过孔组")


def _device_stress(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "PWR-DEVICE-STRESS-001")
    outcomes: list[RuleResult] = []
    for component in project.get("components", []):
        if component.get("kind") not in {"switch", "diode", "power_device"}:
            continue
        ref = str(component.get("ref", "unnamed-device"))
        params = component.get("params", {})
        checks = params.get("stress_checks")
        if not isinstance(checks, list) or not checks:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{ref} 缺少电压/电流应力记录",
                    {"ref": ref},
                    missing=["params.stress_checks"],
                )
            )
            continue
        for index, check in enumerate(checks):
            name = str(check.get("name", f"stress-{index + 1}"))
            stress = as_float(check.get("stress"))
            rating = as_float(check.get("rating"))
            unit = str(check.get("unit", ""))
            factor = as_float(check.get("derating_factor", 1.0))
            if stress is None or rating is None or factor is None:
                outcomes.append(
                    _object_result(
                        spec,
                        Status.UNKNOWN,
                        f"{ref} 的 {name} 缺少应力或额定值",
                        {"ref": ref, "check": name},
                        missing=["stress", "rating", "derating_factor"],
                    )
                )
                continue
            allowed = rating * factor
            calculation = {
                "formula": "rating * derating_factor",
                "stress": stress,
                "rating": rating,
                "derating_factor": factor,
                "allowed": allowed,
                "margin": allowed - stress,
                "unit": unit,
            }
            evidence = {"ref": ref, "check": name, **calculation}
            if stress > allowed:
                outcomes.append(
                    _object_result(
                        spec,
                        Status.FAIL,
                        f"{ref} 的 {name} 应力 {stress:g} 超过降额后允许值 {allowed:g} {unit}",
                        evidence,
                        calculation,
                        remediations=["选择额定值更高的器件并重新核对降额边界"],
                    )
                )
            else:
                outcomes.append(
                    _object_result(
                        spec,
                        Status.PASS,
                        f"{ref} 的 {name} 降额余量为 {allowed - stress:g} {unit}",
                        evidence,
                        calculation,
                    )
                )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有开关管、功率二极管或其他待核器件")


# ---------------------------------------------------------------------------
# USBGuard
# ---------------------------------------------------------------------------


def _usb_interfaces(project: dict[str, Any]) -> list[dict[str, Any]]:
    return project.get("interfaces", {}).get("usb", [])


def _usb_cc(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "USB-CC-001")
    outcomes: list[RuleResult] = []
    for interface in _usb_interfaces(project):
        name = str(interface.get("name", "usb"))
        role = interface.get("role")
        if role != "sink":
            continue
        rd = as_float(interface.get("cc_rd_ohm"))
        evidence = {"interface": name, "role": role, "cc_rd_ohm": rd}
        if rd is None:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{name} 缺少 Type-C sink 的 Rd 参数",
                    evidence,
                    missing=["cc_rd_ohm"],
                )
            )
            continue
        if 4.59 <= rd <= 5.61:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{name} 的 CC 下拉电阻为 {rd:g} Ω，处于基础检查范围",
                    evidence,
                    {"nominal_ohm": 5.1, "accepted_range_ohm": [4.59, 5.61]},
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{name} 的 CC 下拉电阻 {rd:g} Ω 超出基础检查范围",
                    evidence,
                    {"nominal_ohm": 5.1, "accepted_range_ohm": [4.59, 5.61]},
                    remediations=["按 Type-C sink 角色重新确认 CC 引脚下拉电阻及连接"],
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="没有需要检查 CC 下拉的 USB Type-C sink")


def _usb_vbus(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "USB-VBUS-RANGE-001")
    outcomes: list[RuleResult] = []
    for interface in _usb_interfaces(project):
        name = str(interface.get("name", "usb"))
        values = {
            key: as_float(interface.get(key))
            for key in (
                "vbus_min_v",
                "vbus_max_v",
                "required_vbus_min_v",
                "required_vbus_max_v",
            )
        }
        missing = [key for key, value in values.items() if value is None]
        evidence = {"interface": name, **values}
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{name} 缺少 VBUS 输入范围或需求范围",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert all(value is not None for value in values.values())
        covers_min = values["vbus_min_v"] <= values["required_vbus_min_v"]  # type: ignore[operator]
        covers_max = values["vbus_max_v"] >= values["required_vbus_max_v"]  # type: ignore[operator]
        calculation = {
            "formula": "designed range must cover required range",
            "margin_low_v": values["vbus_min_v"] - values["required_vbus_min_v"],  # type: ignore[operator]
            "margin_high_v": values["vbus_max_v"] - values["required_vbus_max_v"],  # type: ignore[operator]
        }
        if covers_min and covers_max:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{name} 的 VBUS 范围覆盖需求",
                    evidence,
                    calculation,
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{name} 的 VBUS 范围未覆盖需求",
                    evidence,
                    calculation,
                    remediations=["核对限流压降、连接器和下游稳压器的 VBUS 允许输入范围"],
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有 USB 接口范围声明")


def _usb_pair(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "USB-PAIR-001")
    outcomes: list[RuleResult] = []
    for interface in _usb_interfaces(project):
        name = str(interface.get("name", "usb"))
        plus = as_float(interface.get("dplus_length_mm"))
        minus = as_float(interface.get("dminus_length_mm"))
        limit = as_float(interface.get("max_length_delta_mm"))
        missing = []
        if plus is None:
            missing.append("dplus_length_mm")
        if minus is None:
            missing.append("dminus_length_mm")
        if limit is None:
            missing.append("max_length_delta_mm")
        evidence = {
            "interface": name,
            "dplus_length_mm": plus,
            "dminus_length_mm": minus,
            "max_length_delta_mm": limit,
        }
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{name} 缺少差分线长度或设计限值",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert plus is not None and minus is not None and limit is not None
        delta = abs(plus - minus)
        calculation = {
            "formula": "abs(dplus_length_mm - dminus_length_mm)",
            "length_delta_mm": delta,
            "limit_mm": limit,
            "margin_mm": limit - delta,
        }
        if delta > limit:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{name} 差分线长度差 {delta:g} mm 超过设计限值 {limit:g} mm",
                    evidence,
                    calculation,
                    remediations=["在保持差分对拓扑和回流完整的前提下补偿较短一侧长度"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{name} 差分线长度差余量为 {limit - delta:g} mm",
                    evidence,
                    calculation,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有 USB 差分对长度声明")


def _usb_esd(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "USB-ESD-PLACEMENT-001")
    outcomes: list[RuleResult] = []
    for interface in _usb_interfaces(project):
        if interface.get("esd_distance_mm") is None and interface.get("esd_ref") is None:
            continue
        name = str(interface.get("name", "usb"))
        distance = as_float(interface.get("esd_distance_mm"))
        limit = as_float(interface.get("max_esd_distance_mm"))
        evidence = {
            "interface": name,
            "esd_ref": interface.get("esd_ref"),
            "esd_distance_mm": distance,
            "max_esd_distance_mm": limit,
        }
        missing = []
        if distance is None:
            missing.append("esd_distance_mm")
        if limit is None:
            missing.append("max_esd_distance_mm")
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{name} 缺少 ESD 布局距离证据",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert distance is not None and limit is not None
        if distance > limit:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{name} 的 ESD 器件距离 {distance:g} mm 超过布局限值",
                    evidence,
                    {"distance_mm": distance, "limit_mm": limit, "margin_mm": limit - distance},
                    remediations=["将 ESD 器件靠近连接器并保持先经过保护的走线顺序"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{name} 的 ESD 布局距离余量为 {limit - distance:g} mm",
                    evidence,
                    {"distance_mm": distance, "limit_mm": limit, "margin_mm": limit - distance},
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有声明 USB ESD 布局约束")


def _usb_overcurrent(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "USB-OCP-001")
    outcomes: list[RuleResult] = []
    for interface in _usb_interfaces(project):
        if interface.get("role") != "hub" and interface.get("port_count") is None:
            continue
        name = str(interface.get("name", "usb"))
        ports = as_float(interface.get("port_count"))
        each = as_float(interface.get("port_current_a"))
        limit = as_float(interface.get("overcurrent_limit_a"))
        evidence = {
            "interface": name,
            "port_count": ports,
            "port_current_a": each,
            "overcurrent_limit_a": limit,
        }
        missing = []
        if ports is None:
            missing.append("port_count")
        if each is None:
            missing.append("port_current_a")
        if limit is None:
            missing.append("overcurrent_limit_a")
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{name} 缺少每口电流或过流限值",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert ports is not None and each is not None and limit is not None
        total = ports * each
        calculation = {
            "formula": "port_count * port_current_a",
            "total_required_a": total,
            "overcurrent_limit_a": limit,
            "margin_a": limit - total,
        }
        if total > limit:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{name} 总下游电流 {total:g} A 超过过流限值 {limit:g} A",
                    evidence,
                    calculation,
                    remediations=["提高输入限流/过流保护能力，或按总预算重新分配各端口电流"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{name} 总下游电流余量为 {limit - total:g} A",
                    evidence,
                    calculation,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有 USB Hub 或多口汇总电流声明")


# ---------------------------------------------------------------------------
# BootPin
# ---------------------------------------------------------------------------


def _mcu_items(project: dict[str, Any]) -> list[dict[str, Any]]:
    value = project.get("mcu", [])
    return value if isinstance(value, list) else [value]


def _boot_pinmap(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "BOOT-PINMAP-001")
    outcomes: list[RuleResult] = []
    for mcu in _mcu_items(project):
        ref = str(mcu.get("ref", "MCU"))
        assignments = mcu.get("assignments", [])
        reserved = {int(pin) for pin in mcu.get("reserved_gpios", [])}
        used: dict[int, list[dict[str, Any]]] = {}
        problems: list[str] = []
        for assignment in assignments:
            gpio = assignment.get("gpio")
            if not isinstance(gpio, int):
                problems.append(f"功能 {assignment.get('function')} 缺少整数 GPIO")
                continue
            used.setdefault(gpio, []).append(assignment)
            if gpio in reserved:
                problems.append(f"GPIO{gpio} 同时属于保留脚")
        for gpio, entries in used.items():
            if len(entries) > 1:
                functions = ", ".join(str(item.get("function", "?")) for item in entries)
                problems.append(f"GPIO{gpio} 被重复分配：{functions}")
        by_function = {
            assignment.get("function"): assignment for assignment in assignments
        }
        for requirement in mcu.get("requirements", []):
            function = requirement.get("function")
            expected = requirement.get("gpio")
            actual = by_function.get(function)
            if actual is None:
                problems.append(f"缺少必需功能 {function}")
            elif actual.get("gpio") != expected:
                problems.append(
                    f"功能 {function} 应使用 GPIO{expected}，当前为 GPIO{actual.get('gpio')}"
                )
        evidence = {
            "mcu": ref,
            "assignments": assignments,
            "reserved_gpios": sorted(reserved),
            "requirements": mcu.get("requirements", []),
        }
        if problems:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{ref} 引脚契约存在 {len(problems)} 个问题",
                    evidence,
                    remediations=problems,
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{ref} 的引脚分配、保留脚与必需功能一致",
                    evidence,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有 MCU 引脚契约")


def _boot_straps(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "BOOT-STRAP-001")
    outcomes: list[RuleResult] = []
    for mcu in _mcu_items(project):
        for assignment in mcu.get("assignments", []):
            if not assignment.get("strapping"):
                continue
            ref = f"{mcu.get('ref', 'MCU')}.GPIO{assignment.get('gpio')}"
            required = assignment.get("required_level")
            observed = assignment.get("external_pull", "none")
            evidence = {
                "pin": ref,
                "strapping": True,
                "required_level": required,
                "external_pull": observed,
            }
            if required not in {"high", "low", "floating"}:
                outcomes.append(
                    _object_result(
                        spec,
                        Status.UNKNOWN,
                        f"{ref} 缺少启动采样电平要求",
                        evidence,
                        missing=["required_level"],
                    )
                )
                continue
            conflict = False
            if required == "high" and observed in {"weak_down", "strong_down", "low"}:
                conflict = True
            elif required == "low" and observed in {"weak_up", "strong_up", "high"}:
                conflict = True
            elif required == "floating" and observed in {"strong_up", "strong_down"}:
                conflict = True
            if conflict:
                outcomes.append(
                    _object_result(
                        spec,
                        Status.FAIL,
                        f"{ref} 要求 {required}，外部偏置为 {observed}",
                        evidence,
                        remediations=["调整外部上下拉或更换到不冲突的 GPIO，并重新核对上电启动模式"],
                    )
                )
            else:
                outcomes.append(
                    _object_result(
                        spec,
                        Status.PASS,
                        f"{ref} 的外部偏置与启动采样要求一致",
                        evidence,
                    )
                )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有启动配置脚声明")


# ---------------------------------------------------------------------------
# LayoutPolicy
# ---------------------------------------------------------------------------


def _layout_constraints(project: dict[str, Any]) -> list[dict[str, Any]]:
    return project.get("layout_constraints", [])


def _layout_distance(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "LAYOUT-DISTANCE-001")
    placements = placement_map(project)
    outcomes: list[RuleResult] = []
    for constraint in _layout_constraints(project):
        if constraint.get("kind") != "max_distance":
            continue
        name = str(constraint.get("id", "layout-distance"))
        from_ref, to_ref = constraint.get("from"), constraint.get("to")
        limit = as_float(constraint.get("max_distance_mm"))
        source = placements.get(from_ref)
        target = placements.get(to_ref)
        missing = []
        if source is None:
            missing.append(f"placement[{from_ref}]")
        if target is None:
            missing.append(f"placement[{to_ref}]")
        if limit is None:
            missing.append("max_distance_mm")
        evidence = {
            "constraint": name,
            "from": from_ref,
            "to": to_ref,
            "max_distance_mm": limit,
            "reason": constraint.get("reason"),
        }
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{name} 缺少布局坐标或距离限值",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert source is not None and target is not None and limit is not None
        distance = point_distance(
            (float(source["x_mm"]), float(source["y_mm"])),
            (float(target["x_mm"]), float(target["y_mm"])),
        )
        calculation = {
            "formula": "euclidean_distance",
            "distance_mm": distance,
            "limit_mm": limit,
            "margin_mm": limit - distance,
        }
        if distance > limit:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{name} 距离 {distance:.2f} mm 超过 {limit:g} mm",
                    evidence,
                    calculation,
                    remediations=["将两个对象移近并重新核对走线通道、禁布区和装配间距"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{name} 距离余量为 {limit - distance:.2f} mm",
                    evidence,
                    calculation,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有最大布局距离约束")


def _layout_ordered_path(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "LAYOUT-ORDERED-PATH-001")
    placements = placement_map(project)
    outcomes: list[RuleResult] = []
    for constraint in _layout_constraints(project):
        if constraint.get("kind") != "ordered_path":
            continue
        name = str(constraint.get("id", "ordered-path"))
        refs = constraint.get("refs", [])
        limit = as_float(constraint.get("max_step_distance_mm"))
        missing_refs = [ref for ref in refs if ref not in placements]
        evidence = {
            "constraint": name,
            "refs": refs,
            "max_step_distance_mm": limit,
            "reason": constraint.get("reason"),
        }
        if len(refs) < 2 or limit is None or missing_refs:
            missing = []
            if len(refs) < 2:
                missing.append("ordered refs (<2)")
            if limit is None:
                missing.append("max_step_distance_mm")
            missing.extend(f"placement[{ref}]" for ref in missing_refs)
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{name} 缺少顺序路径所需布局证据",
                    evidence,
                    missing=missing,
                )
            )
            continue
        steps = []
        for source_ref, target_ref in zip(refs, refs[1:]):
            source = placements[source_ref]
            target = placements[target_ref]
            distance = point_distance(
                (float(source["x_mm"]), float(source["y_mm"])),
                (float(target["x_mm"]), float(target["y_mm"])),
            )
            steps.append(
                {"from": source_ref, "to": target_ref, "distance_mm": distance}
            )
        worst = max(steps, key=lambda step: step["distance_mm"])
        calculation = {
            "formula": "max(adjacent euclidean distances)",
            "steps": steps,
            "worst_step": worst,
            "limit_mm": limit,
            "margin_mm": limit - worst["distance_mm"],
        }
        if worst["distance_mm"] > limit:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{name} 的 {worst['from']} -> {worst['to']} 步长超过 {limit:g} mm",
                    evidence,
                    calculation,
                    remediations=["按声明顺序重新摆放相邻功能对象并避免保护器件被输入支路绕过"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{name} 所有相邻步长均满足布局顺序限值",
                    evidence,
                    calculation,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有顺序布局路径约束")


def _layout_keepout(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "LAYOUT-KEEPOUT-001")
    placements = placement_map(project)
    outcomes: list[RuleResult] = []
    for zone in project.get("pcb", {}).get("keepout_zones", []):
        zone_id = str(zone.get("id", "keepout"))
        allowed = set(zone.get("allowed_refs", []))
        missing = [
            key
            for key in ("x_min", "x_max", "y_min", "y_max")
            if as_float(zone.get(key)) is None
        ]
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{zone_id} 缺少禁布区边界",
                    {"zone": zone_id},
                    missing=missing,
                )
            )
            continue
        violations = []
        for ref, placement in placements.items():
            if ref in allowed:
                continue
            point = (float(placement["x_mm"]), float(placement["y_mm"]))
            if inside_rectangle(point, zone):
                violations.append(ref)
        evidence = {"zone": zone_id, "allowed_refs": sorted(allowed), "violations": violations}
        if violations:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{zone_id} 内发现未允许对象：{', '.join(violations)}",
                    evidence,
                    remediations=["移动未允许器件到禁布区外并重新运行间距和碰撞检查"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{zone_id} 内没有未允许器件",
                    evidence,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有布局禁布区")


# ---------------------------------------------------------------------------
# FabPolicy
# ---------------------------------------------------------------------------


def _fab_min(project: dict[str, Any], key: str) -> float | None:
    return as_float(_fabrication(project).get(key))


def _fab_trace_width(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "FAB-TRACE-WIDTH-001")
    minimum = _fab_min(project, "min_trace_width_mm")
    traces = project.get("traces", [])
    if not traces:
        return combine_results(
            spec, [], not_applicable_summary="工程中没有走线"
        )
    outcomes: list[RuleResult] = []
    for trace in traces:
        trace_id = str(trace.get("id", "unnamed-trace"))
        width = as_float(trace.get("width_mm"))
        evidence = {"trace": trace_id, "width_mm": width, "minimum_mm": minimum}
        if minimum is None:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{trace_id} 缺少制造最小线宽",
                    evidence,
                    missing=["fabrication.min_trace_width_mm"],
                )
            )
        elif width is None:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{trace_id} 缺少实际线宽",
                    evidence,
                    missing=["width_mm"],
                )
            )
        elif width < minimum:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{trace_id} 线宽 {width:g} mm 小于制造下限 {minimum:g} mm",
                    evidence,
                    remediations=["加宽到板厂允许的最小线宽以上并复查相邻间距"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{trace_id} 线宽余量为 {width - minimum:g} mm",
                    evidence,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有走线")


def _fab_clearance(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "FAB-CLEARANCE-001")
    minimum = _fab_min(project, "min_clearance_mm")
    segments = []
    for trace in project.get("traces", []):
        width = as_float(trace.get("width_mm"))
        if width is None or not trace.get("points"):
            continue
        for start, end in segments_from_points(trace["points"]):
            segments.append(
                {
                    "trace": trace.get("id"),
                    "net": trace.get("net"),
                    "layer": trace.get("layer"),
                    "width_mm": width,
                    "start": start,
                    "end": end,
                }
            )
    if not segments or minimum is None:
        return combine_results(
            spec, [], not_applicable_summary="没有带完整几何和制造间距的走线"
        )
    outcomes: list[RuleResult] = []
    for index, first in enumerate(segments):
        for second in segments[index + 1 :]:
            if (
                first["trace"] == second["trace"]
                or first["net"] == second["net"]
                or first["layer"] != second["layer"]
            ):
                continue
            centre = segment_distance(
                first["start"], first["end"], second["start"], second["end"]
            )
            clearance = centre - first["width_mm"] / 2.0 - second["width_mm"] / 2.0
            pair_name = f"{first['trace']}::{second['trace']}"
            evidence = {
                "pair": pair_name,
                "layer": first["layer"],
                "net_a": first["net"],
                "net_b": second["net"],
                "clearance_mm": clearance,
                "minimum_mm": minimum,
            }
            if clearance < minimum:
                outcomes.append(
                    _object_result(
                        spec,
                        Status.FAIL,
                        f"{pair_name} 间距 {clearance:.3f} mm 小于制造下限 {minimum:g} mm",
                        evidence,
                        remediations=["移动相关走线或缩小线宽至满足制造间距与电气要求"],
                    )
                )
            else:
                outcomes.append(
                    _object_result(
                        spec,
                        Status.PASS,
                        f"{pair_name} 间距余量为 {clearance - minimum:.3f} mm",
                        evidence,
                    )
                )
    return combine_results(spec, outcomes, not_applicable_summary="没有不同网络的同层走线对")


def _fab_via_ring(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "FAB-VIA-ANNULAR-001")
    minimum = _fab_min(project, "min_via_annular_ring_mm")
    vias = project.get("vias", [])
    if not vias:
        return combine_results(spec, [], not_applicable_summary="工程中没有过孔")
    outcomes: list[RuleResult] = []
    for via in vias:
        via_id = str(via.get("id", "unnamed-via"))
        drill = as_float(via.get("drill_mm"))
        pad = as_float(via.get("pad_mm"))
        evidence = {
            "via": via_id,
            "drill_mm": drill,
            "pad_mm": pad,
            "minimum_annular_mm": minimum,
        }
        missing = []
        if drill is None:
            missing.append("drill_mm")
        if pad is None:
            missing.append("pad_mm")
        if minimum is None:
            missing.append("fabrication.min_via_annular_ring_mm")
        if missing:
            outcomes.append(
                _object_result(
                    spec,
                    Status.UNKNOWN,
                    f"{via_id} 缺少焊环计算参数",
                    evidence,
                    missing=missing,
                )
            )
            continue
        assert drill is not None and pad is not None and minimum is not None
        ring = (pad - drill) / 2.0
        calculation = {"formula": "(pad_mm - drill_mm) / 2", "annular_ring_mm": ring}
        if ring < minimum:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{via_id} 焊环 {ring:.3f} mm 小于制造下限 {minimum:g} mm",
                    evidence,
                    calculation,
                    remediations=["增大焊盘或减小钻孔，并在板厂工艺允许范围内选择标准过孔"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{via_id} 焊环余量为 {ring - minimum:.3f} mm",
                    evidence,
                    calculation,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="工程中没有过孔")


def _fab_edge(project: dict[str, Any]) -> RuleResult:
    spec = next(rule for rule in BUILTIN_RULES if rule.rule_id == "FAB-BOARD-EDGE-001")
    minimum = _fab_min(project, "min_board_edge_clearance_mm")
    board = project.get("pcb", {}).get("board", {})
    width = as_float(board.get("width_mm"))
    height = as_float(board.get("height_mm"))
    objects = []
    for placement in project.get("pcb", {}).get("placements", []):
        objects.append(
            (
                f"component:{placement.get('ref')}",
                (float(placement["x_mm"]), float(placement["y_mm"])),
                0.0,
                placement,
            )
        )
    for via in project.get("vias", []):
        if "x_mm" in via and "y_mm" in via:
            pad = as_float(via.get("pad_mm")) or 0.0
            objects.append(
                (f"via:{via.get('id')}", (float(via["x_mm"]), float(via["y_mm"])), pad / 2.0, via)
            )
    if not objects or width is None or height is None or minimum is None:
        return combine_results(
            spec, [], not_applicable_summary="没有带完整坐标、板框和边距要求的对象"
        )
    outcomes: list[RuleResult] = []
    for name, point, radius, _ in objects:
        edge = distance_to_board_edge(point, width, height) - radius
        evidence = {"object": name, "edge_clearance_mm": edge, "minimum_mm": minimum}
        if edge < minimum:
            outcomes.append(
                _object_result(
                    spec,
                    Status.FAIL,
                    f"{name} 到板边净距 {edge:.3f} mm 小于 {minimum:g} mm",
                    evidence,
                    remediations=["将对象向板内移动并核对安装孔、铣边公差和装配禁布区"],
                )
            )
        else:
            outcomes.append(
                _object_result(
                    spec,
                    Status.PASS,
                    f"{name} 到板边净距余量为 {edge - minimum:.3f} mm",
                    evidence,
                )
            )
    return combine_results(spec, outcomes, not_applicable_summary="没有可检查板边净距的对象")


BUILTIN_RULES: list[RuleSpec] = [
    RuleSpec("PWR-LDO-CURRENT-001", "LDO 输出电流额定值", "power", "schematic", "error", _ldo_current),
    RuleSpec("PWR-LDO-DROPOUT-001", "LDO 最坏压差", "power", "schematic", "blocker", _ldo_dropout),
    RuleSpec("PWR-LDO-THERMAL-001", "LDO 功耗与结温", "power", "schematic", "blocker", _ldo_thermal),
    RuleSpec("PWR-INDUCTOR-001", "功率电感电流应力", "power", "schematic", "blocker", _inductor_stress),
    RuleSpec("PWR-DEVICE-STRESS-001", "功率器件电压电流降额", "power", "schematic", "blocker", _device_stress),
    RuleSpec("PWR-TRACE-DROP-001", "电源走线压降", "power", "pcb", "blocker", _trace_voltage_drop),
    RuleSpec("PWR-VIA-CURRENT-001", "过孔组载流", "power", "pcb", "blocker", _via_current),
    RuleSpec("USB-CC-001", "Type-C sink CC 下拉", "usb", "schematic", "blocker", _usb_cc),
    RuleSpec("USB-VBUS-RANGE-001", "USB VBUS 输入范围", "usb", "both", "error", _usb_vbus),
    RuleSpec("USB-PAIR-001", "USB 差分对长度差", "usb", "pcb", "error", _usb_pair),
    RuleSpec("USB-ESD-PLACEMENT-001", "USB ESD 布局距离", "usb", "pcb", "error", _usb_esd),
    RuleSpec("USB-OCP-001", "USB 下游总电流与过流限值", "usb", "schematic", "blocker", _usb_overcurrent),
    RuleSpec("BOOT-PINMAP-001", "MCU 引脚契约与冲突", "boot", "schematic", "blocker", _boot_pinmap),
    RuleSpec("BOOT-STRAP-001", "MCU 启动配置脚偏置", "boot", "schematic", "blocker", _boot_straps),
    RuleSpec("LAYOUT-DISTANCE-001", "关键对象最大距离", "layout", "pcb", "error", _layout_distance),
    RuleSpec("LAYOUT-ORDERED-PATH-001", "顺序布局路径", "layout", "pcb", "error", _layout_ordered_path),
    RuleSpec("LAYOUT-KEEPOUT-001", "布局禁布区", "layout", "pcb", "blocker", _layout_keepout),
    RuleSpec("FAB-TRACE-WIDTH-001", "制造最小线宽", "fabrication", "pcb", "blocker", _fab_trace_width),
    RuleSpec("FAB-CLEARANCE-001", "同层不同网络间距", "fabrication", "pcb", "blocker", _fab_clearance),
    RuleSpec("FAB-VIA-ANNULAR-001", "过孔焊环宽度", "fabrication", "pcb", "blocker", _fab_via_ring),
    RuleSpec("FAB-BOARD-EDGE-001", "器件和过孔板边净距", "fabrication", "pcb", "error", _fab_edge),
]

