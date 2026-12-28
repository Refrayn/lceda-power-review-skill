from __future__ import annotations

import copy
from typing import Any


BUCK_KINDS = {"buck", "synchronous_buck", "buck_converter"}


def _component_nets(component: dict[str, Any]) -> set[str]:
    values: set[str] = set()
    for net in component.get("raw_pin_nets", {}).values():
        if net:
            values.add(str(net))
    for pin in component.get("pins", []):
        if pin.get("net"):
            values.add(str(pin["net"]))
    return values


def _is_kind_or_prefix(component: dict[str, Any], kind: str, prefix: str) -> bool:
    ref = str(component.get("ref", "")).upper()
    return component.get("kind") == kind or ref.startswith(prefix)


def _passive_params(component: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(component.get("params", {}))


def enrich_project_with_topology(project: dict[str, Any]) -> dict[str, Any]:
    """Infer power-stage roles from netlist connectivity.

    Explicit parameters win. Topology inference only fills missing component
    relationships and copies declared electrical values from identified
    passive components.
    """

    enriched = copy.deepcopy(project)
    components = enriched.get("components", [])
    topology: dict[str, Any] = {"stages": []}
    for component in components:
        if component.get("kind") not in BUCK_KINDS:
            continue
        nets = component.get("nets", {})
        vin = nets.get("vin")
        vout = nets.get("vout")
        sw = nets.get("sw")
        gnd = nets.get("gnd")
        vfb = nets.get("vfb", nets.get("feedback"))
        vbst = nets.get("vbst", nets.get("bootstrap"))
        if not vout and sw:
            for candidate in components:
                if candidate is component or not _is_kind_or_prefix(candidate, "inductor", "L"):
                    continue
                candidate_nets = _component_nets(candidate)
                if sw in candidate_nets and len(candidate_nets) >= 2:
                    inferred = sorted(candidate_nets - {sw})
                    if len(inferred) == 1:
                        vout = inferred[0]
                        break
        if vout:
            nets["vout"] = vout
        params = component.setdefault("params", {})
        found: dict[str, Any] = {
            "input_cap_refs": [],
            "output_cap_refs": [],
            "bootstrap_cap_refs": [],
            "inductor_ref": None,
            "feedback_top_ref": None,
            "feedback_bottom_ref": None,
        }
        inferred_inductor: dict[str, Any] = {}
        inferred_input: list[dict[str, Any]] = []
        inferred_output: list[dict[str, Any]] = []
        top_values: dict[str, Any] = {}
        bottom_values: dict[str, Any] = {}
        for candidate in components:
            if candidate is component:
                continue
            candidate_nets = _component_nets(candidate)
            ref = str(candidate.get("ref", ""))
            if (
                _is_kind_or_prefix(candidate, "inductor", "L")
                and sw
                and vout
                and {sw, vout}.issubset(candidate_nets)
                and found["inductor_ref"] is None
            ):
                found["inductor_ref"] = ref
                inferred_inductor = _passive_params(candidate)
                inferred_inductor["ref"] = ref
                continue
            if _is_kind_or_prefix(candidate, "capacitor", "C"):
                candidate_params = _passive_params(candidate)
                candidate_params.setdefault("count", 1)
                candidate_params["ref"] = ref
                if vin and gnd and {vin, gnd}.issubset(candidate_nets):
                    found["input_cap_refs"].append(ref)
                    inferred_input.append(candidate_params)
                elif vout and gnd and {vout, gnd}.issubset(candidate_nets):
                    found["output_cap_refs"].append(ref)
                    inferred_output.append(candidate_params)
                elif vbst and sw and {vbst, sw}.issubset(candidate_nets):
                    found["bootstrap_cap_refs"].append(ref)
                continue
            if _is_kind_or_prefix(candidate, "resistor", "R"):
                candidate_params = _passive_params(candidate)
                if vout and vfb and {vout, vfb}.issubset(candidate_nets):
                    found["feedback_top_ref"] = ref
                    top_values = candidate_params
                elif vfb and gnd and {vfb, gnd}.issubset(candidate_nets):
                    found["feedback_bottom_ref"] = ref
                    bottom_values = candidate_params
        if inferred_inductor:
            inductor = params.setdefault("inductor", {})
            for key, value in inferred_inductor.items():
                inductor.setdefault(key, value)
        if inferred_input and not params.get("input_capacitors"):
            params["input_capacitors"] = inferred_input
        if inferred_output and not params.get("output_capacitors"):
            params["output_capacitors"] = inferred_output
        if top_values or bottom_values:
            feedback = params.setdefault("feedback", {})
            if "resistance_ohm" in top_values:
                feedback.setdefault("top_ohm", top_values["resistance_ohm"])
            if "top_ohm" in top_values:
                feedback.setdefault("top_ohm", top_values["top_ohm"])
            if "resistance_ohm" in bottom_values:
                feedback.setdefault("bottom_ohm", bottom_values["resistance_ohm"])
            if "bottom_ohm" in bottom_values:
                feedback.setdefault("bottom_ohm", bottom_values["bottom_ohm"])
            tolerance_values = [
                value
                for value in (
                    top_values.get("tolerance"),
                    bottom_values.get("tolerance"),
                )
                if value is not None
            ]
            if tolerance_values:
                feedback.setdefault(
                    "resistor_tolerance", max(float(v) for v in tolerance_values)
                )
        layout = params.setdefault("layout", {})
        if sw:
            layout.setdefault("switch_net", sw)
        if vfb:
            layout.setdefault("feedback_net", vfb)
        if found["input_cap_refs"]:
            layout.setdefault("input_cap_refs", found["input_cap_refs"])
        if found["output_cap_refs"]:
            layout.setdefault("output_cap_refs", found["output_cap_refs"])
        topology["stages"].append(
            {"ref": component.get("ref"), "kind": "synchronous_buck", **found}
        )
    enriched["power_topology"] = topology
    return enriched

