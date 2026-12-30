from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from lceda_power_review.cli_adapter import (
    CliAdapterError,
    LcedaCli,
    _decode_envelope,
    sha256_tree,
)
from lceda_power_review.core import Status
from lceda_power_review.engine import audit_project
from lceda_power_review.normalize import normalize_snapshot
from lceda_power_review.topology import enrich_project_with_topology

from helpers import ROOT


EVIDENCE = ROOT / "evidence" / "real-project-buck"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class RealBuckEvidenceTests(unittest.TestCase):
    def audit_snapshot(self, tag: str):
        normalized = normalize_snapshot(
            load_json(EVIDENCE / f"{tag}-snapshot.json"),
            load_json(EVIDENCE / f"{tag}-intent.json"),
        )
        return normalized, audit_project(normalized)

    def test_cli_snapshot_has_complete_buck_topology_and_drc(self) -> None:
        normalized, _ = self.audit_snapshot("after")
        enriched = enrich_project_with_topology(normalized)
        self.assertEqual(enriched["components"][0]["kind"], "buck")
        stage = enriched["power_topology"]["stages"][0]
        self.assertEqual(stage["input_cap_refs"], ["CIN1"])
        self.assertEqual(stage["output_cap_refs"], ["COUT1"])
        self.assertEqual(stage["bootstrap_cap_refs"], ["CBOOT1"])
        self.assertEqual(stage["inductor_ref"], "L1")
        self.assertEqual(stage["feedback_top_ref"], "R1")
        self.assertEqual(stage["feedback_bottom_ref"], "R2")
        self.assertTrue(normalized["provenance"]["drc"]["passed"])
        self.assertEqual(len(normalized["provenance"]["physicalTracks"]), 46)
        self.assertEqual(len(normalized["vias"]), 12)

    def test_before_input_capacitor_fix_fails_with_exit_one(self) -> None:
        normalized, report = self.audit_snapshot("before")
        by_id = {item.rule_id: item for item in report.results}
        self.assertEqual(report.exit_code, 1)
        self.assertEqual(report.counts()["FAIL"], 2)
        self.assertEqual(by_id["BUCK-CAP-INPUT-001"].status, Status.FAIL)
        self.assertEqual(by_id["BUCK-WORST-CASE-001"].status, Status.FAIL)
        self.assertEqual(by_id["BUCK-LOSS-THERMAL-001"].status, Status.PASS)
        self.assertEqual(by_id["BUCK-OPERATING-001"].status, Status.PASS)
        self.assertTrue(normalized["provenance"]["drc"]["passed"])

    def test_after_input_capacitor_fix_passes_all_buck_rules(self) -> None:
        normalized, report = self.audit_snapshot("after")
        by_id = {item.rule_id: item for item in report.results}
        advanced = [item for item in report.results if item.rule_id.startswith("BUCK-")]
        self.assertEqual(len(advanced), 12)
        self.assertTrue(all(item.status is Status.PASS for item in advanced))
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(report.counts()["FAIL"], 0)
        self.assertEqual(report.counts()["UNKNOWN"], 0)
        cin = next(item for item in normalized["components"] if item["ref"] == "CIN1")
        self.assertEqual(cin["value"], "CC0805X5R25V226MN")
        self.assertEqual(cin["params"]["capacitance_f"], 22e-6)
        self.assertEqual(cin["params"]["rated_voltage_v"], 25.0)

    def test_real_layout_rules_use_auto_named_sw_and_vfb_nets(self) -> None:
        enriched_normalized, report = self.audit_snapshot("after")
        enriched = enrich_project_with_topology(enriched_normalized)
        layout = enriched["components"][0]["params"]["layout"]
        self.assertTrue(layout["switch_net"].startswith("$1N"))
        self.assertTrue(layout["feedback_net"].startswith("$1N"))
        by_id = {item.rule_id: item for item in report.results}
        self.assertEqual(by_id["BUCK-LAYOUT-SW-001"].status, Status.PASS)
        self.assertEqual(by_id["BUCK-LAYOUT-FEEDBACK-001"].status, Status.PASS)
        self.assertEqual(by_id["BUCK-LAYOUT-RETURN-001"].status, Status.PASS)

    def test_loss_thermal_result_is_bounded_and_uses_evidence_card(self) -> None:
        _, report = self.audit_snapshot("after")
        thermal = next(item for item in report.results if item.rule_id == "BUCK-LOSS-THERMAL-001")
        self.assertEqual(thermal.status, Status.PASS)
        calculation = thermal.calculations[1]
        self.assertGreater(calculation["junction_temp_c"], 25.0)
        self.assertLess(calculation["junction_temp_c"], 125.0)
        source = thermal.evidence[0]["source"]
        self.assertEqual(source["document"], "SLVSD90B")
        self.assertEqual(source["revision"], "B")


class AdapterSafetyTests(unittest.TestCase):
    def test_unconfirmed_write_and_bad_envelope_are_rejected(self) -> None:
        adapter = LcedaCli.__new__(LcedaCli)
        with self.assertRaises(CliAdapterError):
            adapter.apply_trace_width(
                "session", net="VIN_5V", width_mil=50, confirmed=False
            )
        payload = _decode_envelope('preamble\n{"ok":true,"value":{"x":1}}')
        self.assertEqual(payload["value"], {"x": 1})

    def test_tree_hash_is_content_sensitive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "a.txt").write_text("one", encoding="utf-8")
            first = sha256_tree(root)
            (root / "a.txt").write_text("two", encoding="utf-8")
            self.assertNotEqual(first, sha256_tree(root))


if __name__ == "__main__":
    unittest.main()

