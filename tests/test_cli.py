from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

from helpers import CASE1, CASE3, ROOT


class CliTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        return subprocess.run(
            [sys.executable, "-m", "lceda_power_review", *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def test_audit_json_has_stable_exit_code(self) -> None:
        result = self.run_cli("audit", str(CASE1), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["exit_code"], 0)
        self.assertEqual(payload["counts"]["PASS"], 25)

    def test_failed_audit_returns_one(self) -> None:
        result = self.run_cli("audit", str(CASE3), "--json")
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertGreater(payload["counts"]["FAIL"], 0)

    def test_compile_outputs_json(self) -> None:
        result = self.run_cli("compile", "过孔焊环至少 0.15 mm", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["metric"], "annular_ring_mm")
        self.assertEqual(payload["threshold"], 0.15)


if __name__ == "__main__":
    unittest.main()

