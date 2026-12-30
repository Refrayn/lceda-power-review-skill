from __future__ import annotations

import math
from typing import Any

from .evidence import DEFAULT_REGISTRY
from .topology import enrich_project_with_topology


COPPER_RESISTIVITY = 0.017241
STANDARD_WIDTHS_MM = [0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0, 1.2, 1.5, 2.0, 2.5, 3.0]


def e96_values() -> list[float]:
    mantissas = [
        100, 102, 105, 107, 110, 113, 115, 118, 121, 124, 127, 130,
        133, 137, 140, 143, 147, 150, 154, 158, 162, 165, 169, 174,
        178, 182, 187, 191, 196, 200, 205, 210, 215, 221, 226, 232,
        237, 243, 249, 255, 261, 267, 274, 280, 287, 294, 301, 309,
        316, 324, 332, 340, 348, 357, 365, 374, 383, 392, 402, 412,
        422, 432, 442, 453, 464, 475, 487, 499, 511, 523, 536, 549,
        562, 576, 590, 604, 619, 634, 649, 665, 681, 698, 715, 732,
        750, 768, 787, 806, 825, 845, 866, 887, 909, 931, 953, 976,
    ]
    values: list[float] = []
    for decade in (1e3, 1e4, 1e5, 1e6):
        for mantissa in mantissas:
            value = mantissa / 100.0 * decade
            if 1000.0 <= value <= 1000000.0:
                values.append(value)
    return sorted(set(values))


E96 = e96_values()


def _feedback_output_range(
    vfb_min: float,
    vfb_max: float,
    r_top: float,
    r_bottom: float,
    tolerance: float,
) -> tuple[float, float]:
    minimum = vfb_min * (
        1.0 + r_top * (1.0 - tolerance) / (r_bottom * (1.0 + tolerance))
    )
    maximum = vfb_max * (
        1.0 + r_top * (1.0 + tolerance) / (r_bottom * (1.0 - tolerance))
    )
    return minimum, maximum


def _feedback_candidates(project: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for component in project.get("components", []):
        if component.get("kind") not in {"buck", "synchronous_buck", "buck_converter"}:
            continue
        card = DEFAULT_REGISTRY.resolve(component)
        if card is None or not all(card.has(name) for name in ("vfb_min_v", "vfb_typ_v", "vfb_max_v")):
            continue
        params = component.get("params", {})
        feedback = params.get("feedback", {})
        target = params.get("output_voltage_v")
        if target is None:
            vout_net = component.get("nets", {}).get("vout")
            for net in project.get("nets", []):
                if net.get("name") == vout_net:
                    target = net.get("voltage_nominal_v")
                    break
        allowed = params.get("output_voltage_tolerance")
        tolerance = feedback.get("resistor_tolerance")
        current_top = feedback.get("top_ohm")
        current_bottom = feedback.get("bottom_ohm")
        if not all(isinstance(value, (int, float)) for value in (target, allowed, tolerance, current_top, current_bottom)):
            continue
        target = float(target)
        allowed = float(allowed)
        tolerance = float(tolerance)
        current_top = float(current_top)
        current_bottom = float(current_bottom)
        allowed_min = target * (1.0 - allowed)
        allowed_max = target * (1.0 + allowed)
        current_min, current_max = _feedback_output_range(
            card.get("vfb_min_v").value,
            card.get("vfb_max_v").value,
            current_top,
            current_bottom,
            tolerance,
        )
        current_nominal = card.get("vfb_typ_v").value * (1.0 + current_top / current_bottom)
        current_error = abs(current_nominal - target)
        current_passes = current_min >= allowed_min and current_max <= allowed_max
        candidates: list[tuple[float, float, float, float]] = []
        # Keep the lower resistor fixed to minimize BOM and layout changes.
        for r_top in E96:
            vmin, vmax = _feedback_output_range(
                card.get("vfb_min_v").value,
                card.get("vfb_max_v").value,
                r_top,
                current_bottom,
                tolerance,
            )
            if vmin < allowed_min or vmax > allowed_max:
                continue
            nominal = card.get("vfb_typ_v").value * (1.0 + r_top / current_bottom)
            error = abs(nominal - target)
            candidates.append((error, abs(r_top / current_bottom - current_top / current_bottom), r_top, vmin))
        candidates.sort()
        if not candidates:
            continue
        best = candidates[0]
        if current_passes and best[0] >= current_error - 1e-9:
            continue
        if abs(best[2] - current_top) < 1e-9:
            continue
        output.append(
            {
                "id": f"REPAIR-FB-{component.get('ref', 'BUCK')}-001",
                "rule_id": "BUCK-FEEDBACK-001",
                "target": component.get("ref"),
                "action": "replace_feedback_resistor",
                "current": {"top_ohm": current_top, "bottom_ohm": current_bottom},
                "proposed": {
                    "top_ohm": best[2],
                    "bottom_ohm": current_bottom,
                    "worst_output_min_v": best[3],
                },
                "estimated_improvement": {
                    "nominal_error_before_v": current_error,
                    "nominal_error_after_v": best[0],
                },
                "requires_cli_approval": True,
                "executable_with_existing_command": False,
                "note": "仅生成 E96 候选，不自动写入原理图或 BOM。",
            }
        )
    return output


def _input_capacitor_candidates(project: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for component in project.get("components", []):
        if component.get("kind") not in {"buck", "synchronous_buck", "buck_converter"}:
            continue
        card = DEFAULT_REGISTRY.resolve(component)
        if card is None or not card.has("input_decoupling_min_f"):
            continue
        required = card.get("input_decoupling_min_f").value
        caps = component.get("params", {}).get("input_capacitors", [])
        if not isinstance(caps, list) or not caps:
            continue
        current_effective = 0.0
        min_effective_per_cap = 0.0
        current_count = 0.0
        valid = True
        for cap in caps:
            count = cap.get("count", 1)
            capacitance = cap.get("effective_capacitance_f", cap.get("capacitance_f"))
            tolerance = cap.get("tolerance", cap.get("capacitance_tolerance", 0.0))
            if not all(isinstance(v, (int, float)) for v in (count, capacitance, tolerance)):
                valid = False
                break
            current_count += float(count)
            current_effective += float(count) * float(capacitance)
            min_effective_per_cap = max(
                min_effective_per_cap, float(capacitance) * (1.0 - float(tolerance))
            )
        if not valid or min_effective_per_cap <= 0 or current_effective >= required:
            continue
        required_count = math.ceil(required / min_effective_per_cap)
        added = max(1, required_count - int(round(current_count)))
        output.append(
            {
                "id": f"REPAIR-CIN-{component.get('ref', 'BUCK')}-001",
                "rule_id": "BUCK-CAP-INPUT-001",
                "target": component.get("ref"),
                "action": "add_or_upgrade_input_capacitor",
                "current": {
                    "declared_effective_capacitance_f": current_effective,
                    "required_f": required,
                },
                "proposed": {
                    "additional_same_type_count": added,
                    "minimum_total_count": required_count,
                    "minimum_total_effective_f": required_count * min_effective_per_cap,
                },
                "estimated_improvement": {
                    "capacitance_gap_f": required - current_effective,
                },
                "requires_cli_approval": True,
                "executable_with_existing_command": False,
                "note": "优先增加并联电容；也可替换为更高容值、更高耐压且偏压衰减更小的器件。",
            }
        )
    return output


def _copper_candidates(project: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    fabrication = project.get("fabrication", {})
    default_copper = fabrication.get("copper_thickness_mm")
    for trace in project.get("traces", []):
        current = trace.get("current_a")
        max_drop = trace.get("max_voltage_drop_v")
        width = trace.get("width_mm")
        length = trace.get("length_mm")
        copper = trace.get("copper_thickness_mm", default_copper)
        if not all(isinstance(v, (int, float)) for v in (current, max_drop, width, length, copper)):
            continue
        if float(current) <= 0 or float(max_drop) <= 0 or float(copper) <= 0:
            continue
        required_width = (
            COPPER_RESISTIVITY
            * (float(length) / 1000.0)
            * float(current)
            / (float(copper) * float(max_drop))
        )
        resistance = COPPER_RESISTIVITY * (float(length) / 1000.0) / (
            float(width) * float(copper)
        )
        current_drop = float(current) * resistance
        if current_drop <= float(max_drop):
            continue
        proposed = next(
            (value for value in STANDARD_WIDTHS_MM if value >= required_width),
            math.ceil(required_width * 100.0) / 100.0,
        )
        if proposed <= float(width):
            proposed = round(float(width) + 0.05, 2)
        output.append(
            {
                "id": f"REPAIR-WIDTH-{trace.get('id', 'TRACE')}-001",
                "rule_id": "PWR-TRACE-DROP-001",
                "target": trace.get("id"),
                "action": "widen_copper_trace",
                "current": {
                    "net": trace.get("net"),
                    "width_mm": width,
                    "voltage_drop_v": current_drop,
                    "max_voltage_drop_v": max_drop,
                },
                "proposed": {
                    "width_mm": proposed,
                    "width_mil": round(proposed / 0.0254, 1),
                    "required_width_mm": required_width,
                },
                "estimated_improvement": {
                    "voltage_drop_after_v": current_drop * float(width) / proposed,
                    "margin_after_v": float(max_drop) - current_drop * float(width) / proposed,
                },
                "requires_cli_approval": True,
                "executable_with_existing_command": trace.get("layer") != "combined",
            }
        )
    return output


def _via_candidates(project: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for via in project.get("vias", []):
        current = via.get("current_a")
        count = via.get("count", 1)
        rating = via.get("rated_current_a_per_via")
        if not all(isinstance(v, (int, float)) for v in (current, count, rating)):
            continue
        if float(rating) <= 0 or float(count) <= 0:
            continue
        required = math.ceil(float(current) / float(rating))
        if required <= float(count):
            continue
        output.append(
            {
                "id": f"REPAIR-VIA-{via.get('id', 'VIA')}-001",
                "rule_id": "PWR-VIA-CURRENT-001",
                "target": via.get("id"),
                "action": "add_parallel_vias",
                "current": {"net": via.get("net"), "count": count, "current_a": current},
                "proposed": {
                    "minimum_total_count": required,
                    "additional_count": required - int(round(float(count))),
                },
                "estimated_improvement": {
                    "current_per_via_after_a": float(current) / required,
                    "declared_rating_per_via_a": rating,
                },
                "requires_cli_approval": True,
                "executable_with_existing_command": False,
            }
        )
    return output


def _holdup_candidates(project: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for index, event in enumerate(project.get("hold_up", []), start=1):
        name = str(event.get("name", f"hold-up-{index}"))
        fields = {
            "capacitance_effective_f": event.get("capacitance_effective_f"),
            "voltage_start_v": event.get("voltage_start_v"),
            "voltage_end_v": event.get("voltage_end_v"),
            "load_power_w": event.get("load_power_w"),
            "efficiency": event.get("efficiency", 1.0),
            "required_hold_time_s": event.get("required_hold_time_s"),
        }
        if not all(isinstance(value, (int, float)) for value in fields.values()):
            continue
        c = float(fields["capacitance_effective_f"])
        vstart = float(fields["voltage_start_v"])
        vend = float(fields["voltage_end_v"])
        power = float(fields["load_power_w"])
        efficiency = float(fields["efficiency"])
        required_time = float(fields["required_hold_time_s"])
        if power <= 0 or efficiency <= 0 or vstart <= vend:
            continue
        available_energy = 0.5 * c * (vstart * vstart - vend * vend) * efficiency
        available_time = available_energy / power
        if available_time >= required_time:
            continue
        required_c = 2.0 * power * required_time / (
            efficiency * (vstart * vstart - vend * vend)
        )
        output.append(
            {
                "id": f"REPAIR-HOLDUP-{index:03d}",
                "rule_id": "PWR-HOLDUP-001",
                "target": name,
                "action": "increase_effective_holdup_capacitance",
                "current": {
                    "capacitance_effective_f": c,
                    "available_hold_time_s": available_time,
                },
                "proposed": {
                    "minimum_effective_capacitance_f": required_c,
                    "additional_effective_f": max(0.0, required_c - c),
                },
                "estimated_improvement": {
                    "required_hold_time_s": required_time,
                    "time_gap_s": required_time - available_time,
                },
                "requires_cli_approval": False,
                "executable_with_existing_command": False,
            }
        )
    return output


def generate_repair_candidates(project: dict[str, Any]) -> list[dict[str, Any]]:
    enriched = enrich_project_with_topology(project)
    candidates: list[dict[str, Any]] = []
    candidates.extend(_feedback_candidates(enriched))
    candidates.extend(_input_capacitor_candidates(enriched))
    candidates.extend(_copper_candidates(project))
    candidates.extend(_via_candidates(project))
    candidates.extend(_holdup_candidates(project))
    return candidates

