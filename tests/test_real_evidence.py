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

from helpers import ROOT


EVIDENCE = ROOT / "evidence" / "real-project"
INTENT = ROOT / "examples" / "eprj3" / "power-review-real-board.review.json"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class RealEvidenceTests(unittest.TestCase):
    def audit_snapshot(self, filename: str):
        normalized = normalize_snapshot(
            load_json(EVIDENCE / filename), load_json(INTENT)
        )
        return normalized, audit_project(normalized)

    def test_real_netlist_maps_ldo_logical_nets(self) -> None:
        normalized, _ = self.audit_snapshot("before-snapshot.json")
        ldo = next(
            item for item in normalized["components"] if item["ref"] == "U1"
        )
        self.assertEqual(ldo["kind"], "ldo")
        self.assertEqual(ldo["nets"]["vin"], "VIN_5V")
        self.assertEqual(ldo["nets"]["vout"], "3V3")
        self.assertEqual(ldo["nets"]["gnd"], "GND")
        self.assertEqual(ldo["params"]["rated_output_a"], 1.0)
        self.assertEqual(ldo["params"]["dropout_v"], 1.3)

    def test_before_fix_fails_voltage_drop_budget(self) -> None:
        normalized, report = self.audit_snapshot("before-snapshot.json")
        by_id = {item.rule_id: item for item in report.results}
        self.assertTrue(normalized["provenance"]["drc"]["passed"])
        self.assertEqual(by_id["PWR-LDO-CURRENT-001"].status, Status.PASS)
        self.assertEqual(by_id["PWR-LDO-DROPOUT-001"].status, Status.PASS)
        self.assertEqual(by_id["PWR-LDO-THERMAL-001"].status, Status.UNKNOWN)
        self.assertEqual(by_id["PWR-TRACE-DROP-001"].status, Status.FAIL)
        drop = by_id["PWR-TRACE-DROP-001"].calculations[0]["voltage_drop_v"]
        self.assertAlmostEqual(drop, 0.01341514, places=6)

    def test_after_fix_passes_drop_but_keeps_unknown_thermal(self) -> None:
        _, report = self.audit_snapshot("after-snapshot.json")
        by_id = {item.rule_id: item for item in report.results}
        self.assertEqual(report.counts()["FAIL"], 0)
        self.assertEqual(by_id["PWR-TRACE-DROP-001"].status, Status.PASS)
        drop = by_id["PWR-TRACE-DROP-001"].calculations[0]["voltage_drop_v"]
        self.assertAlmostEqual(drop, 0.008049084, places=7)
        self.assertEqual(by_id["PWR-LDO-THERMAL-001"].status, Status.UNKNOWN)
        self.assertEqual(report.exit_code, 2)

    def test_applied_fix_records_real_cli_width_change_and_drc(self) -> None:
        applied = load_json(EVIDENCE / "applied-width-fix.json")
        self.assertEqual(applied["net"], "VIN_5V")
        self.assertEqual(len(applied["before"]), 4)
        self.assertTrue(all(item["width"] == 30 for item in applied["before"]))
        self.assertTrue(all(item["width"] == 50 for item in applied["after"]))
        self.assertTrue(applied["drcPassed"])
        self.assertEqual(applied["drcViolationGroups"], 0)


class AdapterSafetyTests(unittest.TestCase):
    def test_envelope_parser_ignores_preamble(self) -> None:
        payload = _decode_envelope('log line\n{"ok":true,"value":{"x":1}} tail')
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["value"], {"x": 1})

    def test_unconfirmed_write_is_refused_before_invocation(self) -> None:
        adapter = LcedaCli.__new__(LcedaCli)
        with self.assertRaises(CliAdapterError):
            adapter.apply_trace_width(
                "session",
                net="VIN_5V",
                width_mil=50,
                confirmed=False,
            )

    def test_tree_hash_is_deterministic_and_content_sensitive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "a.txt").write_text("one", encoding="utf-8")
            first = sha256_tree(root)
            (root / "a.txt").write_text("two", encoding="utf-8")
            second = sha256_tree(root)
            self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()

