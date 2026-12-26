from __future__ import annotations

import copy
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CASE1 = ROOT / "examples" / "cases" / "case1_normal_5v_to_3v3.json"
CASE2 = ROOT / "examples" / "cases" / "case2_ams1117_overload.json"
CASE3 = ROOT / "examples" / "cases" / "case3_copper_via_underrated.json"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_case1() -> dict:
    return copy.deepcopy(load_json(CASE1))

