from __future__ import annotations

import unittest

from lceda_power_review.core import Status
from lceda_power_review.engine import audit_project, load_project

from helpers import CASE1, CASE2, CASE3


class EngineCaseTests(unittest.TestCase):
    def test_normal_case_passes_all_builtin_and_compiled_rules(self) -> None:
        report = audit_project(load_project(CASE1))
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(report.counts()["FAIL"], 0)
        self.assertEqual(report.counts()["UNKNOWN"], 0)
        self.assertEqual(report.counts()["PASS"], 25)

    def test_ams1117_overload_fails_current_dropout_thermal_and_requirement(self) -> None:
        report = audit_project(load_project(CASE2))
        by_id = {item.rule_id: item for item in report.results}
        self.assertEqual(report.exit_code, 1)
        self.assertIs(by_id["PWR-LDO-CURRENT-001"].status, Status.FAIL)
        self.assertIs(by_id["PWR-LDO-DROPOUT-001"].status, Status.FAIL)
        self.assertIs(by_id["PWR-LDO-THERMAL-001"].status, Status.FAIL)
        self.assertIs(by_id["REQ-001"].status, Status.FAIL)
        thermal = by_id["PWR-LDO-THERMAL-001"]
        self.assertGreater(thermal.calculations[0]["junction_temp_c"], 125)

    def test_copper_and_via_case_fails_expected_rules(self) -> None:
        report = audit_project(load_project(CASE3))
        failed = {item.rule_id for item in report.results if item.status is Status.FAIL}
        self.assertEqual(report.exit_code, 1)
        self.assertTrue(
            {
                "PWR-TRACE-DROP-001",
                "PWR-VIA-CURRENT-001",
                "FAB-TRACE-WIDTH-001",
                "FAB-CLEARANCE-001",
                "FAB-VIA-ANNULAR-001",
                "FAB-BOARD-EDGE-001",
                "REQ-001",
            }.issubset(failed)
        )

    def test_stage_filter_omits_other_stage_rules(self) -> None:
        report = audit_project(load_project(CASE1), stage="schematic")
        stages = {item.stage for item in report.results}
        self.assertNotIn("pcb", stages)
        self.assertTrue(stages.issubset({"schematic", "both"}))


if __name__ == "__main__":
    unittest.main()

