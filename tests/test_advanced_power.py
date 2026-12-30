from __future__ import annotations

import copy
import json
import unittest

from lceda_power_review.core import Status
from lceda_power_review.engine import audit_project
from lceda_power_review.evidence import EvidenceError, EvidenceRegistry, parse_evidence_card
from lceda_power_review.topology import enrich_project_with_topology
from lceda_power_review.repairs import generate_repair_candidates

from helpers import ROOT, load_json


BUCK = ROOT / "examples" / "advanced_buck" / "tps563201_5v_to_3p3.json"


def buck_project() -> dict:
    return copy.deepcopy(load_json(BUCK))


def results_by_id(project: dict):
    return {item.rule_id: item for item in audit_project(project).results}


class EvidenceCardTests(unittest.TestCase):
    def test_builtin_tps563201_card_has_page_bound_values(self) -> None:
        registry = EvidenceRegistry.builtin()
        card = registry.resolve({"manufacturer_part": "TPS563201DDCR"})
        self.assertIsNotNone(card)
        assert card is not None
        self.assertEqual(card.document_number, "SLVSD90B")
        self.assertEqual(card.document_revision, "B")
        self.assertEqual(card.get("rds_on_high_typ_ohm").page, 6)
        self.assertEqual(card.get("theta_ja_c_per_w").page, 5)
        self.assertEqual(card.get("max_recommended_duty_ratio").page, 19)

    def test_card_without_page_is_rejected(self) -> None:
        payload = load_json(ROOT / "src" / "lceda_power_review" / "cards" / "ti_tps563201_revb.json")
        payload["parameters"]["theta_ja_c_per_w"].pop("page")
        with self.assertRaises(EvidenceError):
            parse_evidence_card(payload)


class BaselineBuckTests(unittest.TestCase):
    def test_complete_buck_fixture_passes_all_advanced_rules(self) -> None:
        report = audit_project(buck_project())
        by_id = {item.rule_id: item for item in report.results}
        advanced = [
            item
            for item in report.results
            if item.rule_id.startswith("BUCK-")
            or item.rule_id in {
                "PWR-PROTECTION-COORD-001",
                "PWR-INRUSH-ENERGY-001",
                "PWR-HOLDUP-001",
            }
        ]
        self.assertEqual(len(advanced), 15)
        self.assertTrue(all(item.status is Status.PASS for item in advanced))
        self.assertEqual(report.exit_code, 0)
        inductor = by_id["BUCK-INDUCTOR-001"].calculations[0]
        self.assertAlmostEqual(inductor["ripple_current_a"], 1.03448, places=4)
        self.assertAlmostEqual(inductor["peak_current_a"], 2.51724, places=4)
        thermal = by_id["BUCK-LOSS-THERMAL-001"].calculations[1]
        self.assertGreater(thermal["junction_temp_c"], 25)
        self.assertLess(thermal["junction_temp_c"], 125)

    def test_missing_card_keeps_buck_unknown(self) -> None:
        project = buck_project()
        project["components"][0].pop("evidence_card_id")
        project["components"][0]["manufacturer_part"] = "UNKNOWN-BUCK"
        project["components"][0]["value"] = "UNKNOWN-BUCK"
        self.assertIs(results_by_id(project)["BUCK-OPERATING-001"].status, Status.UNKNOWN)

    def test_topology_inference_identifies_buck_passives_from_nets(self) -> None:
        project = buck_project()
        project["components"][0]["params"].pop("feedback")
        project["components"][0]["params"].pop("inductor")
        project["components"][0]["params"].pop("input_capacitors")
        project["components"][0]["params"].pop("output_capacitors")
        project["components"][0]["params"]["layout"].pop("input_cap_refs")
        project["components"][0]["params"]["layout"].pop("output_cap_refs")
        project["components"].extend(
            [
                {
                    "ref": "L1",
                    "kind": "inductor",
                    "raw_pin_nets": {"1": "SW", "2": "3V3"},
                    "params": {"inductance_h": 2.2e-6, "dcr_ohm": 0.02, "core_loss_w": 0.03, "saturation_current_a": 5, "rated_rms_current_a": 4},
                },
                {"ref": "CIN1", "kind": "capacitor", "raw_pin_nets": {"1": "VIN_5V", "2": "GND"}, "params": {"effective_capacitance_f": 10e-6}},
                {"ref": "COUT1", "kind": "capacitor", "raw_pin_nets": {"1": "3V3", "2": "GND"}, "params": {"effective_capacitance_f": 22e-6}},
                {"ref": "R1", "kind": "resistor", "raw_pin_nets": {"1": "3V3", "2": "VFB"}, "params": {"resistance_ohm": 33200, "tolerance": 0.01}},
                {"ref": "R2", "kind": "resistor", "raw_pin_nets": {"1": "VFB", "2": "GND"}, "params": {"resistance_ohm": 10000, "tolerance": 0.01}},
                {"ref": "CBOOT1", "kind": "capacitor", "raw_pin_nets": {"1": "VBST", "2": "SW"}, "params": {"capacitance_f": 0.1e-6}},
            ]
        )
        project["components"][0]["nets"].update({"vfb": "VFB", "vbst": "VBST"})
        enriched = enrich_project_with_topology(project)
        stage = enriched["power_topology"]["stages"][0]
        self.assertEqual(stage["inductor_ref"], "L1")
        self.assertEqual(stage["feedback_top_ref"], "R1")
        self.assertEqual(stage["feedback_bottom_ref"], "R2")
        self.assertEqual(stage["input_cap_refs"], ["CIN1"])
        self.assertEqual(stage["output_cap_refs"], ["COUT1"])
        self.assertEqual(stage["bootstrap_cap_refs"], ["CBOOT1"])
        buck = enriched["components"][0]["params"]
        self.assertEqual(buck["feedback"]["top_ohm"], 33200)
        self.assertEqual(buck["inductor"]["inductance_h"], 2.2e-6)


class BuckStressFailureTests(unittest.TestCase):
    def test_overvoltage_and_excessive_duty_fail(self) -> None:
        project = buck_project()
        project["nets"][0]["voltage_min_v"] = 4.0
        project["nets"][0]["voltage_max_v"] = 20.0
        self.assertIs(results_by_id(project)["BUCK-OPERATING-001"].status, Status.FAIL)

    def test_wrong_feedback_divider_fails_tolerance(self) -> None:
        project = buck_project()
        project["components"][0]["params"]["feedback"]["top_ohm"] = 54900
        self.assertIs(results_by_id(project)["BUCK-FEEDBACK-001"].status, Status.FAIL)

    def test_small_inductor_fails_peak_and_saturation(self) -> None:
        project = buck_project()
        inductor = project["components"][0]["params"]["inductor"]
        inductor["inductance_h"] = 0.47e-6
        inductor["saturation_current_a"] = 2.0
        result = results_by_id(project)["BUCK-INDUCTOR-001"]
        self.assertIs(result.status, Status.FAIL)
        self.assertGreater(result.calculations[0]["peak_current_a"], 4)

    def test_output_cap_ripple_budget_can_fail(self) -> None:
        project = buck_project()
        project["components"][0]["params"]["max_output_ripple_v"] = 0.003
        self.assertIs(results_by_id(project)["BUCK-CAP-OUTPUT-001"].status, Status.FAIL)

    def test_high_ambient_fails_junction_temperature(self) -> None:
        project = buck_project()
        project["environment"]["ambient_c"] = 120
        result = results_by_id(project)["BUCK-LOSS-THERMAL-001"]
        self.assertIs(result.status, Status.FAIL)
        self.assertGreater(result.calculations[1]["junction_temp_c"], 125)


class BuckLayoutFailureTests(unittest.TestCase):
    def test_far_input_capacitor_fails_hot_loop(self) -> None:
        project = buck_project()
        for placement in project["pcb"]["placements"]:
            if placement["ref"] == "CIN1":
                placement["x_mm"] = 0
                placement["y_mm"] = 0
        self.assertIs(results_by_id(project)["BUCK-LAYOUT-HOTLOOP-001"].status, Status.FAIL)

    def test_large_switch_copper_area_fails(self) -> None:
        project = buck_project()
        project["components"][0]["params"]["layout"]["max_switch_copper_area_mm2"] = 0.5
        self.assertIs(results_by_id(project)["BUCK-LAYOUT-SW-001"].status, Status.FAIL)

    def test_feedback_too_close_to_switch_node_fails(self) -> None:
        project = buck_project()
        project["traces"][1]["points"] = [[5, 0.5], [9, 0.5]]
        self.assertIs(results_by_id(project)["BUCK-LAYOUT-FEEDBACK-001"].status, Status.FAIL)

    def test_broken_ground_return_path_fails(self) -> None:
        project = buck_project()
        project["traces"][2]["points"] = [[0, 0], [3, 0]]
        self.assertIs(results_by_id(project)["BUCK-LAYOUT-RETURN-001"].status, Status.FAIL)


class ProtectionTests(unittest.TestCase):
    def test_fuse_not_coordinated_with_fault_current_fails(self) -> None:
        project = buck_project()
        project["components"][1]["params"]["normal_current_a"] = 2.8
        project["components"][1]["params"]["trip_current_max_a"] = 8.0
        self.assertIs(results_by_id(project)["PWR-PROTECTION-COORD-001"].status, Status.FAIL)

    def test_inrush_energy_can_fail_when_soft_start_is_too_fast(self) -> None:
        project = buck_project()
        project["components"][2]["params"]["inrush_model"]["soft_start_time_s"] = 0.0002
        result = results_by_id(project)["PWR-INRUSH-ENERGY-001"]
        self.assertIs(result.status, Status.FAIL)

    def test_hold_up_can_fail_when_energy_is_insufficient(self) -> None:
        project = buck_project()
        project["hold_up"][0]["capacitance_effective_f"] = 50e-6
        self.assertIs(results_by_id(project)["PWR-HOLDUP-001"].status, Status.FAIL)


class WorstCaseAndRepairTests(unittest.TestCase):
    def test_worst_case_uses_declared_thermal_and_component_tolerances(self) -> None:
        project = buck_project()
        project["components"][0]["params"]["ambient_range_c"] = [25, 125]
        result = results_by_id(project)["BUCK-WORST-CASE-001"]
        self.assertIs(result.status, Status.FAIL)
        self.assertTrue(any("结温" in item for item in result.missing))

    def test_worst_case_missing_inductor_tolerance_is_unknown(self) -> None:
        project = buck_project()
        project["components"][0]["params"]["inductor"].pop("tolerance")
        self.assertIs(results_by_id(project)["BUCK-WORST-CASE-001"].status, Status.UNKNOWN)

    def test_repair_planner_enumerates_e96_feedback_candidate(self) -> None:
        project = buck_project()
        project["components"][0]["params"]["feedback"]["top_ohm"] = 54900
        candidates = generate_repair_candidates(project)
        feedback = [item for item in candidates if item["rule_id"] == "BUCK-FEEDBACK-001"]
        self.assertEqual(len(feedback), 1)
        self.assertLess(feedback[0]["proposed"]["top_ohm"], 54900)
        self.assertEqual(feedback[0]["proposed"]["bottom_ohm"], 10000)

    def test_repair_planner_suggests_input_capacitor_and_copper_changes(self) -> None:
        project = buck_project()
        input_cap = project["components"][0]["params"]["input_capacitors"][0]
        input_cap["count"] = 1
        input_cap["effective_capacitance_f"] = 6e-6
        copper = load_json(ROOT / "examples" / "cases" / "case3_copper_via_underrated.json")
        cap_actions = {item["action"] for item in generate_repair_candidates(project)}
        copper_actions = {item["action"] for item in generate_repair_candidates(copper)}
        self.assertIn("add_or_upgrade_input_capacitor", cap_actions)
        self.assertIn("widen_copper_trace", copper_actions)
        self.assertIn("add_parallel_vias", copper_actions)

    def test_load_switch_limit_above_fault_current_fails(self) -> None:
        project = buck_project()
        project["components"].append(
            {
                "ref": "U2",
                "kind": "load_switch",
                "params": {
                    "normal_current_a": 2.0,
                    "rated_current_a": 3.0,
                    "current_derating_ratio": 0.8,
                    "fault_current_min_a": 3.5,
                    "current_limit_max_a": 4.0,
                },
            }
        )
        self.assertIs(results_by_id(project)["PWR-PROTECTION-COORD-001"].status, Status.FAIL)


if __name__ == "__main__":
    unittest.main()

