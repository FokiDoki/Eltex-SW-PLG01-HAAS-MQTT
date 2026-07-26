from __future__ import annotations

import unittest

from eltex_sw_plg01_manager.config import PlugConfig
from eltex_sw_plg01_manager.model import (
    CURRENT_CODE,
    POWER_CODE,
    RELAY_STATE_CODE,
    VOLTAGE_CODE,
    PlugState,
)


class ModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plug = PlugState(PlugConfig("node", "plug", "Plug"))

    def test_measurement_conversion_and_derived_values(self) -> None:
        self.assertEqual(
            self.plug.update_report(CURRENT_CODE, b"500", now_monotonic=1.0),
            ("current",),
        )
        self.plug.update_report(POWER_CODE, b"100000", now_monotonic=1.0)
        fields = self.plug.update_report(
            VOLTAGE_CODE, b"230000", now_monotonic=2.0
        )
        self.assertIn("apparent_power", fields)
        self.assertAlmostEqual(self.plug.current_a or 0, 0.5)
        self.assertAlmostEqual(self.plug.voltage_v or 0, 230.0)
        self.assertAlmostEqual(self.plug.apparent_power_va or 0, 115.0)
        self.assertAlmostEqual(self.plug.power_factor or 0, 100.0 / 115.0)

    def test_voltage_interval_uses_voltage_reports(self) -> None:
        self.plug.update_report(VOLTAGE_CODE, b"230000", now_monotonic=10.0)
        fields = self.plug.update_report(
            VOLTAGE_CODE, b"231000", now_monotonic=11.25
        )
        self.assertIn("update_interval", fields)
        self.assertEqual(self.plug.update_interval_seconds, 1.25)

    def test_actual_relay_state(self) -> None:
        self.assertEqual(
            self.plug.update_report(RELAY_STATE_CODE, b"1", now_monotonic=1.0),
            ("relay",),
        )
        self.assertTrue(self.plug.relay_closed)
        self.assertEqual(
            self.plug.update_report(RELAY_STATE_CODE, b"bad", now_monotonic=2.0),
            (),
        )
        self.assertEqual(self.plug.parse_errors, 1)

    def test_telemetry_does_not_claim_a_user_facing_name(self) -> None:
        self.assertNotIn("name", self.plug.telemetry())


if __name__ == "__main__":
    unittest.main()
