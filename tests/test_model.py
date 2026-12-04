from __future__ import annotations

import unittest

from eltex_sw_plg01_manager.config import DeviceConfig, PlugConfig
from eltex_sw_plg01_manager.model import (
    CURRENT_CODE,
    POWER_CODE,
    RELAY_STATE_CODE,
    RSSI_CODE,
    SNR_CODE,
    VOLTAGE_CODE,
    PlugState,
    RuntimeState,
    SwRly01State,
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

    def test_two_channel_relay_keeps_states_separate(self) -> None:
        relay = SwRly01State(DeviceConfig("node", "relay", type="sw-rly01"))
        self.assertIsNone(relay.channel_1.actual_state)
        self.assertIsNone(relay.channel_2.actual_state)
        self.assertEqual(
            relay.update_report(
                0, RELAY_STATE_CODE, b"1", now_monotonic=1.0, now=10.0
            ),
            ("relay_1",),
        )
        self.assertEqual(
            relay.update_report(
                1, RELAY_STATE_CODE, b"0", now_monotonic=2.0, now=20.0
            ),
            ("relay_2",),
        )
        self.assertTrue(relay.channel_1.actual_state)
        self.assertFalse(relay.channel_2.actual_state)
        self.assertEqual(relay.channel_1.last_report_timestamp, 10.0)
        self.assertEqual(relay.channel_2.last_report_timestamp, 20.0)
        telemetry = relay.telemetry()
        self.assertEqual(
            telemetry["channels"],
            [
                {"channel": 1, "actual_state": True, "last_report_timestamp": 10.0},
                {"channel": 2, "actual_state": False, "last_report_timestamp": 20.0},
            ],
        )
        self.assertNotIn("energy_wh", telemetry)
        self.assertNotIn("relay_closed", telemetry)

    def test_runtime_state_creates_the_relay_model(self) -> None:
        state = RuntimeState.from_configs(
            (DeviceConfig("node", "relay", type="sw-rly01"),)
        )
        self.assertIsInstance(state.devices["node"], SwRly01State)

    def test_two_channel_relay_accepts_diagnostics_only_on_channel_one(self) -> None:
        relay = SwRly01State(DeviceConfig("node", "relay", type="sw-rly01"))
        self.assertEqual(
            relay.update_report(1, RSSI_CODE, b"-10", now_monotonic=1.0),
            (),
        )
        self.assertIsNone(relay.rssi_dbm)
        self.assertEqual(
            relay.update_report(0, RSSI_CODE, b"-36", now_monotonic=2.0),
            ("rssi",),
        )
        self.assertEqual(
            relay.update_report(0, SNR_CODE, b"37", now_monotonic=3.0),
            ("snr",),
        )
        self.assertEqual(relay.rssi_dbm, -36.0)
        self.assertEqual(relay.snr_db, 37.0)


if __name__ == "__main__":
    unittest.main()
