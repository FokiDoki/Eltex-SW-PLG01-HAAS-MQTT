from __future__ import annotations

import json
import unittest

from eltex_sw_plg01_manager.config import DeviceConfig, MqttConfig, PlugConfig
from eltex_sw_plg01_manager.discovery import discovery_payload, discovery_topic


class DiscoveryTests(unittest.TestCase):
    def test_device_discovery_contains_all_components(self) -> None:
        mqtt = MqttConfig(base_topic="plug", discovery_prefix="ha")
        plug = PlugConfig("node-uuid", "kitchen", "Кухня")
        payload = json.loads(discovery_payload(mqtt, plug))
        self.assertEqual(discovery_topic(mqtt, plug), "ha/device/kitchen/config")
        self.assertEqual(payload["device"]["name"], "Кухня")
        self.assertEqual(payload["origin"]["name"], "eltex_device_manager")
        self.assertEqual(payload["availability_mode"], "all")
        self.assertEqual(
            set(payload["components"]),
            {
                "relay",
                "led",
                "energy_wh",
                "power",
                "current",
                "voltage",
                "apparent_power",
                "power_factor",
                "rssi",
                "snr",
                "update_interval",
            },
        )
        expected_names = {
            "relay": "Relay",
            "led": "Relay LED",
            "energy_wh": "Energy",
            "power": "Active power",
            "current": "Current",
            "voltage": "Voltage",
            "apparent_power": "Apparent power",
            "power_factor": "Power factor",
            "rssi": "RSSI",
            "snr": "SNR",
            "update_interval": "Update interval",
        }
        self.assertEqual(
            {
                component_id: component["name"]
                for component_id, component in payload["components"].items()
            },
            expected_names,
        )
        self.assertFalse(payload["components"]["relay"]["optimistic"])
        self.assertEqual(
            payload["components"]["relay"]["default_entity_id"],
            "switch.kitchen_relay",
        )
        self.assertEqual(
            payload["components"]["led"]["default_entity_id"],
            "switch.kitchen_relay_led",
        )
        for component_id in (
            "energy_wh",
            "power",
            "current",
            "voltage",
            "apparent_power",
            "power_factor",
            "rssi",
            "snr",
            "update_interval",
        ):
            self.assertEqual(
                payload["components"][component_id]["default_entity_id"],
                f"sensor.kitchen_{component_id}",
            )
        self.assertTrue(payload["components"]["power"]["force_update"])
        self.assertEqual(
            payload["components"]["energy_wh"]["state_class"],
            "total_increasing",
        )

    def test_device_discovery_generates_a_default_name(self) -> None:
        mqtt = MqttConfig(base_topic="plug", discovery_prefix="ha")
        plug = PlugConfig("node-uuid", "kitchen")
        payload = json.loads(discovery_payload(mqtt, plug))
        self.assertEqual(payload["device"]["name"], "ELTEX SW-PLG01 kitchen")

    def test_two_channel_relay_discovery_contains_only_supported_entities(self) -> None:
        mqtt = MqttConfig(base_topic="devices", discovery_prefix="ha")
        relay = DeviceConfig("relay-node", "hall", type="sw-rly01")
        payload = json.loads(discovery_payload(mqtt, relay))
        self.assertEqual(payload["device"]["model"], "SW-RLY01")
        self.assertEqual(payload["device"]["name"], "ELTEX SW-RLY01 hall")
        self.assertEqual(set(payload["components"]), {"relay_1", "relay_2", "rssi", "snr"})
        self.assertEqual(
            payload["components"]["relay_1"]["command_topic"],
            "devices/hall/relay/1/set",
        )
        self.assertEqual(
            payload["components"]["relay_2"]["state_topic"],
            "devices/hall/state/relay_2",
        )


if __name__ == "__main__":
    unittest.main()
