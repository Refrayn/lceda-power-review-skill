from __future__ import annotations

import unittest
from pathlib import Path

from lceda_power_review.blocks import (
    BlockError,
    instantiate_block,
    load_block,
    validate_block,
)
from lceda_power_review.compiler import CompileError, compile_requirement

from helpers import ROOT


class CompilerTests(unittest.TestCase):
    def test_compiles_length_constraint(self) -> None:
        rule = compile_requirement("USB D+ 与 D- 长度差不超过 3 mm")
        self.assertEqual(rule.target, "usb")
        self.assertEqual(rule.metric, "length_delta_mm")
        self.assertEqual(rule.operator, "<=")
        self.assertEqual(rule.threshold, 3.0)
        self.assertEqual(rule.unit, "mm")

    def test_compiles_millivolt_constraint(self) -> None:
        rule = compile_requirement("走线压降不得超过 100 mV")
        self.assertEqual((rule.target, rule.metric), ("trace", "voltage_drop_v"))
        self.assertEqual(rule.threshold, 0.1)
        self.assertEqual(rule.unit, "V")

    def test_compiles_current_and_temperature(self) -> None:
        current = compile_requirement("LDO 输出电流不得超过 800 mA")
        temp = compile_requirement("LDO 结温至少 0 °C")
        self.assertEqual((current.metric, current.threshold), ("load_current_a", 0.8))
        self.assertEqual((temp.metric, temp.threshold), ("junction_temp_c", 0.0))

    def test_rejects_unsupported_rule(self) -> None:
        with self.assertRaises(CompileError):
            compile_requirement("天线增益至少 2 dBi")


class BlockTests(unittest.TestCase):
    BLOCK = ROOT / "examples" / "blocks" / "usb_protected_ldo_5v_to_3v3.json"

    def test_block_loads_and_instantiates_with_typed_parameters(self) -> None:
        block = load_block(self.BLOCK)
        result = instantiate_block(
            block,
            {
                "vin_net": "USB_5V",
                "vout_net": "MCU_3V3",
                "load_current_a": 0.25,
                "max_ldo_current_a": 0.8,
            },
        )
        component = result["fragment"]["components"][0]
        self.assertEqual(component["nets"]["vin"], "USB_5V")
        self.assertEqual(component["nets"]["vout"], "MCU_3V3")
        self.assertEqual(component["params"]["load_current_a"], 0.25)
        self.assertEqual(len(result["compiled_requirements"]), 2)
        self.assertTrue(result["revalidation"]["required"])

    def test_block_rejects_out_of_range_parameter(self) -> None:
        with self.assertRaises(BlockError):
            instantiate_block(load_block(self.BLOCK), {"load_current_a": 1.2})

    def test_block_rejects_unknown_parameter(self) -> None:
        with self.assertRaises(BlockError):
            instantiate_block(load_block(self.BLOCK), {"mystery": 1})

    def test_invalid_block_is_rejected(self) -> None:
        with self.assertRaises(BlockError):
            validate_block({"id": "broken"})


if __name__ == "__main__":
    unittest.main()

