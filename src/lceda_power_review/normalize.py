from __future__ import annotations

import re
from typing import Any


MIL_TO_MM = 0.0254


def _first_number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str):
        return None
    match = re.search(r"-?\d+(?:\.\d+)?", value)
    return float(match.group(0)) if match else None


def _quantity(value: Any, unit: str) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str):
        return None
    match = re.search(
        rf"(-?\d+(?:\.\d+)?)\s*(p|n|µ|u|m|k|M)?\s*{re.escape(unit)}",
        value,
    )
    if not match:
        return None
    number = float(match.group(1))
    prefix = match.group(2) or ""
    scale = {
        "p": 1e-12,
        "n": 1e-9,
        "µ": 1e-6,
        "u": 1e-6,
        "m": 1e-3,
        "k": 1e3,
        "M": 1e6,
        "": 1.0,
    }[prefix]
    return number * scale


def _infer_kind(reference: str, props: dict[str, Any]) -> str:
    identity = " ".join(
        str(props.get(key, ""))
        for key in ("DeviceName", "Manufacturer Part", "Value", "LCSC Part Name")
    ).upper()
    if "AMS1117" in identity or "LDO" in identity or "稳压" in identity:
        return "ldo"
    if any(code in identity for code in ("TPS563201", "TPS563208")):
        return "buck"
    if reference.upper().startswith("F"):
        return "fuse"
    if reference.upper().startswith("L"):
        return "inductor"
    if reference.upper().startswith("C"):
        return "capacitor"
    if reference.upper().startswith("R"):
        return "resistor"
    if reference.upper().startswith("D"):
        return "diode"
    return "component"


def normalize_snapshot(
    snapshot: dict[str, Any], intent: dict[str, Any]
) -> dict[str, Any]:
    """Convert real LCEDA CLI exports plus declared intent into review facts."""

    netlist = snapshot["netlist"]
    pcb = snapshot["pcb"]
    netlist_components = netlist.get("components", {})

    components: list[dict[str, Any]] = []
    for key, raw in netlist_components.items():
        props = raw.get("props", {})
        reference = str(props.get("Designator") or key)
        kind = _infer_kind(reference, props)
        pins = raw.get("pinInfoMap", {})
        raw_pin_nets = {
            str(pin.get("name", number)): pin.get("net")
            for number, pin in pins.items()
            if pin.get("net")
        }
        nets: dict[str, Any] = {}
        if kind == "ldo":
            for number, pin in pins.items():
                pin_name = str(pin.get("name", number)).upper()
                net_name = pin.get("net")
                if not net_name:
                    continue
                if "VIN" in pin_name or pin_name in {"IN", "INPUT"}:
                    nets["vin"] = net_name
                elif "VOUT" in pin_name or pin_name in {"OUT", "OUTPUT"}:
                    nets["vout"] = net_name
                elif "GND" in pin_name or "ADJ" in pin_name or pin_name in {"VSS", "GROUND"}:
                    nets["gnd"] = net_name
                elif pin_name in {"EN", "ENABLE"}:
                    nets["en"] = net_name
        elif kind == "buck":
            for number, pin in pins.items():
                pin_name = str(pin.get("name", number)).upper()
                net_name = pin.get("net")
                if not net_name:
                    continue
                if pin_name in {"VIN", "IN"}:
                    nets["vin"] = net_name
                elif pin_name == "SW":
                    nets["sw"] = net_name
                elif pin_name in {"VFB", "FB", "FEEDBACK"}:
                    nets["vfb"] = net_name
                elif pin_name in {"VBST", "BOOT", "BST"}:
                    nets["vbst"] = net_name
                elif pin_name in {"EN", "ENABLE"}:
                    nets["en"] = net_name
                elif pin_name in {"GND", "AGND", "PGND", "VSS"}:
                    nets["gnd"] = net_name
        else:
            nets = raw_pin_nets
        pin_list = [
            {
                "number": str(number),
                "name": pin.get("name"),
                "net": pin.get("net"),
            }
            for number, pin in pins.items()
        ]
        params: dict[str, Any] = {}
        output_voltage = _first_number(props.get("Output Voltage"))
        output_current = _first_number(props.get("Output Current"))
        dropout = _first_number(props.get("Voltage Dropout"))
        if output_voltage is not None:
            params["output_voltage_v"] = output_voltage
        if output_current is not None:
            params["rated_output_a"] = output_current
        if dropout is not None:
            params["dropout_v"] = dropout
        if kind == "inductor":
            inductance = _quantity(props.get("Value"), "H")
            rated_current = _quantity(props.get("Current Rating"), "A")
            saturation = _quantity(props.get("Current - Saturation(Isat)"), "A")
            dcr = _quantity(props.get("DC Resistance(DCR)"), "Ω")
            for key, value in (
                ("inductance_h", inductance),
                ("rated_rms_current_a", rated_current),
                ("saturation_current_a", saturation),
                ("dcr_ohm", dcr),
            ):
                if value is not None:
                    params[key] = value
        elif kind == "capacitor":
            capacitance = _quantity(props.get("Value"), "F")
            rated_voltage = _quantity(props.get("Voltage Rating"), "V")
            if capacitance is not None:
                params["capacitance_f"] = capacitance
            if rated_voltage is not None:
                params["rated_voltage_v"] = rated_voltage
        elif kind == "resistor":
            resistance = _quantity(props.get("Value"), "Ω")
            if resistance is not None:
                params["resistance_ohm"] = resistance
            tolerance_text = props.get("Tolerance")
            if isinstance(tolerance_text, str):
                tolerance = _first_number(tolerance_text)
                if tolerance is not None:
                    params["tolerance"] = tolerance / 100.0
        if "tolerance" not in params and isinstance(props.get("Tolerance"), str):
            tolerance = _first_number(props.get("Tolerance"))
            if tolerance is not None:
                params["tolerance"] = tolerance / 100.0
        params.update(intent.get("component_params", {}).get(reference, {}))
        component = {
            "ref": reference,
            "kind": kind,
            "value": props.get("Manufacturer Part")
            or props.get("Value")
            or props.get("DeviceName"),
            "manufacturer_part": props.get("Manufacturer Part"),
            "nets": nets,
            "raw_pin_nets": raw_pin_nets,
            "pins": pin_list,
            "params": params,
            "source": {
                "supplierPart": props.get("Supplier Part"),
                "supplierFootprint": props.get("Supplier Footprint"),
                "datasheet": props.get("Datasheet"),
                "uniqueId": props.get("Unique ID"),
            },
        }
        if reference in intent.get("evidence_card_ids", {}):
            component["evidence_card_id"] = intent["evidence_card_ids"][reference]
        components.append(component)

    fabrication = dict(intent.get("fabrication", {}))
    physical_tracks: list[dict[str, Any]] = []
    for track in pcb.get("tracks", []):
        start = (track["startXMil"] * MIL_TO_MM, track["startYMil"] * MIL_TO_MM)
        end = (track["endXMil"] * MIL_TO_MM, track["endYMil"] * MIL_TO_MM)
        length = ((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5
        width = track["widthMil"] * MIL_TO_MM
        physical_tracks.append(
            {
                "id": track["id"],
                "net": track["net"],
                "layer": track["layer"],
                "width_mm": width,
                "length_mm": length,
                "points": [list(start), list(end)],
            }
        )
    traces: list[dict[str, Any]] = [dict(track) for track in physical_tracks]

    aggregate = intent.get("aggregate_traces", {})
    for net, budget in aggregate.items():
        selected = [
            track for track in physical_tracks if track["net"] == net and track["width_mm"] > 0
        ]
        if not selected:
            continue
        minimum_width = min(track["width_mm"] for track in selected)
        equivalent_length = sum(
            track["length_mm"] * minimum_width / track["width_mm"]
            for track in selected
        )
        item: dict[str, Any] = {
            "id": f"PWR-PATH-{net}",
            "net": net,
            "layer": "combined",
            "width_mm": minimum_width,
            "length_mm": equivalent_length,
            "segment_count": len(selected),
        }
        for key in ("current_a", "max_voltage_drop_v"):
            if key in budget:
                item[key] = budget[key]
        traces.append(item)

    vias: list[dict[str, Any]] = []
    for raw in pcb.get("vias", []):
        via = {
            "id": raw["id"],
            "net": raw["net"],
            "count": 1,
            "drill_mm": raw["holeDiameterMil"] * MIL_TO_MM,
            "pad_mm": raw["diameterMil"] * MIL_TO_MM,
            "x_mm": raw["xMil"] * MIL_TO_MM,
            "y_mm": raw["yMil"] * MIL_TO_MM,
        }
        budgets = aggregate.get(raw["net"], {})
        if "rated_current_a_per_via" in budgets:
            via["rated_current_a_per_via"] = budgets["rated_current_a_per_via"]
        vias.append(via)

    placements = [
        {
            "ref": item["designator"],
            "x_mm": item["xMil"] * MIL_TO_MM,
            "y_mm": item["yMil"] * MIL_TO_MM,
            "rotation": item.get("rotation", 0),
        }
        for item in pcb.get("components", [])
    ]

    return {
        "project": {
            "name": intent.get("name")
            or snapshot["projectInfo"].get("friendlyName")
            or "lceda-project",
            "stage": "both",
            "source": "lceda-pro-cli",
        },
        "environment": intent.get("environment", {}),
        "nets": intent.get("nets", []),
        "components": components,
        "interfaces": intent.get("interfaces", {}),
        "mcu": intent.get("mcu", []),
        "fabrication": fabrication,
        "pcb": {
            "board": intent.get("board", {}),
            "placements": placements,
            "keepout_zones": intent.get("keepout_zones", []),
        },
        "layout_constraints": intent.get("layout_constraints", []),
        "traces": traces,
        "vias": vias,
        "requirements": intent.get("requirements", []),
        "provenance": {
            **snapshot["provenance"],
            "drc": pcb.get("drc", {}),
            "bomCsvPresent": bool(snapshot.get("bomCsv")),
            "physicalTrackCount": len(physical_tracks),
            "physicalTracks": physical_tracks,
            "pcbComponents": pcb.get("components", []),
        },
    }

