from __future__ import annotations

import unittest

from lceda_power_review.core import Status
from lceda_power_review.engine import audit_project

from helpers import load_case1


def by_id(project: dict, rule_id: str):
    return {item.rule_id: item for item in audit_project(project).results}[rule_id]


class PowerAndEvidenceTests(unittest.TestCase):
    def test_missing_ldo_thermal_evidence_is_unknown(self) -> None:
        project = load_case1()
        project["components"][0]["params"].pop("theta_ja_c_per_w")
        result = by_id(project, "PWR-LDO-THERMAL-001")
        self.assertIs(result.status, Status.UNKNOWN)
        self.assertIn("theta_ja_c_per_w", result.missing)

    def test_inductor_saturation_boundary_fails(self) -> None:
        project = load_case1()
        project["components"][1]["params"]["peak_current_a"] = 1.5
        self.assertIs(by_id(project, "PWR-INDUCTOR-001").status, Status.FAIL)

    def test_device_stress_uses_explicit_derating_factor(self) -> None:
        project = load_case1()
        project["components"][2]["params"]["stress_checks"][0]["stress"] = 25
        self.assertIs(by_id(project, "PWR-DEVICE-STRESS-001").status, Status.FAIL)


class UsbRuleTests(unittest.TestCase):
    def test_bad_cc_resistor_fails(self) -> None:
        project = load_case1()
        project["interfaces"]["usb"][0]["cc_rd_ohm"] = 10
        self.assertIs(by_id(project, "USB-CC-001").status, Status.FAIL)

    def test_vbus_range_must_cover_requirement(self) -> None:
        project = load_case1()
        project["interfaces"]["usb"][0]["vbus_min_v"] = 4.8
        self.assertIs(by_id(project, "USB-VBUS-RANGE-001").status, Status.FAIL)

    def test_usb_pair_delta_fails_above_limit(self) -> None:
        project = load_case1()
        project["interfaces"]["usb"][0]["dplus_length_mm"] = 27
        self.assertIs(by_id(project, "USB-PAIR-001").status, Status.FAIL)

    def test_hub_total_current_fails_above_ocp(self) -> None:
        project = load_case1()
        project["interfaces"]["usb"][1]["port_current_a"] = 0.6
        self.assertIs(by_id(project, "USB-OCP-001").status, Status.FAIL)


class BootLayoutFabTests(unittest.TestCase):
    def test_boot_strap_conflict_and_wrong_usb_mapping_fail(self) -> None:
        project = load_case1()
        assignment = project["mcu"][0]["assignments"][0]
        assignment["external_pull"] = "weak_down"
        project["mcu"][0]["assignments"][2]["gpio"] = 18
        self.assertIs(by_id(project, "BOOT-STRAP-001").status, Status.FAIL)
        self.assertIs(by_id(project, "BOOT-PINMAP-001").status, Status.FAIL)

    def test_duplicate_gpio_fails_pin_contract(self) -> None:
        project = load_case1()
        project["mcu"][0]["assignments"][1]["gpio"] = 20
        self.assertIs(by_id(project, "BOOT-PINMAP-001").status, Status.FAIL)

    def test_decapacitor_too_far_fails_layout_distance(self) -> None:
        project = load_case1()
        for placement in project["pcb"]["placements"]:
            if placement["ref"] == "C1":
                placement["x_mm"] = 30
        self.assertIs(by_id(project, "LAYOUT-DISTANCE-001").status, Status.FAIL)

    def test_component_in_keepout_fails(self) -> None:
        project = load_case1()
        project["pcb"]["keepout_zones"][0]["x_max"] = 6
        self.assertIs(by_id(project, "LAYOUT-KEEPOUT-001").status, Status.FAIL)

    def test_trace_inside_board_edge_fails_fab(self) -> None:
        project = load_case1()
        project["vias"][0]["x_mm"] = 0.4
        project["vias"][0]["pad_mm"] = 0.6
        self.assertIs(by_id(project, "FAB-BOARD-EDGE-001").status, Status.FAIL)

    def test_missing_fab_limit_is_unknown(self) -> None:
        project = load_case1()
        project["fabrication"].pop("min_trace_width_mm")
        self.assertIs(by_id(project, "FAB-TRACE-WIDTH-001").status, Status.UNKNOWN)


if __name__ == "__main__":
    unittest.main()

