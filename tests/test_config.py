from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from eltex_sw_plg01_manager.config import ConfigError, load_config


VALID_CONFIG = """
[http]
port = 3500

[mqtt]
host = "broker.lan"

[[plugs]]
node_id = "node-1"
id = "kitchen"
default_name = "Kitchen"
"""


class ConfigTests(unittest.TestCase):
    def load(self, content: str):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "config.toml")
            path.write_text(content, encoding="utf-8")
            return load_config(path)

    def test_defaults_and_plug_defaults(self) -> None:
        config = self.load(VALID_CONFIG)
        self.assertEqual(config.http.host, "127.0.0.1")
        self.assertEqual(config.http.port, 3500)
        self.assertEqual(config.mqtt.host, "broker.lan")
        self.assertEqual(config.plugs[0].default_name, "Kitchen")
        self.assertEqual(config.plugs[0].discovery_name, "Kitchen")
        self.assertEqual(config.plugs[0].report_interval_ms, 1000)
        self.assertEqual(config.plugs[0].availability_timeout_ms, 5000)

    def test_default_name_is_optional_and_generated_from_id(self) -> None:
        config = self.load(VALID_CONFIG.replace('default_name = "Kitchen"\n', ""))
        self.assertIsNone(config.plugs[0].default_name)
        self.assertEqual(
            config.plugs[0].discovery_name,
            "ELTEX SW-PLG01 kitchen",
        )

    def test_legacy_name_is_accepted_as_default_name(self) -> None:
        config = self.load(
            VALID_CONFIG.replace('default_name = "Kitchen"', 'name = "Kitchen"')
        )
        self.assertEqual(config.plugs[0].default_name, "Kitchen")

    def test_default_name_and_legacy_name_are_mutually_exclusive(self) -> None:
        with self.assertRaisesRegex(ConfigError, "mutually exclusive"):
            self.load(VALID_CONFIG + 'name = "Legacy"\n')

    def test_no_plugs_is_valid_for_an_empty_manager(self) -> None:
        config = self.load(VALID_CONFIG.split("[[plugs]]", 1)[0])
        self.assertEqual(config.plugs, ())

    def test_devices_accept_a_mixed_plug_and_two_channel_relay(self) -> None:
        config = self.load(
            VALID_CONFIG.split("[[plugs]]", 1)[0]
            + """
[[devices]]
type = "sw-plg01"
node_id = "plug-node"
id = "plug"

[[devices]]
type = "sw-rly01"
node_id = "relay-node"
id = "relay"
"""
        )
        self.assertEqual([device.type for device in config.devices], ["sw-plg01", "sw-rly01"])
        self.assertEqual(config.devices[1].discovery_name, "ELTEX SW-RLY01 relay")
        self.assertEqual(config.devices[1].report_interval_ms, 0)
        self.assertEqual(config.devices[1].relay_poll_interval_ms, 1000)
        self.assertEqual(config.devices[1].availability_timeout_ms, 5000)

    def test_relay_accepts_poll_interval_but_rejects_report_interval(self) -> None:
        config = self.load(
            VALID_CONFIG.split("[[plugs]]", 1)[0]
            + """
[[devices]]
type = "sw-rly01"
node_id = "relay-node"
id = "relay"
relay_poll_interval_ms = 2500
"""
        )
        self.assertEqual(config.devices[0].relay_poll_interval_ms, 2500)

        with self.assertRaisesRegex(ConfigError, "not supported by sw-rly01"):
            self.load(
                VALID_CONFIG.split("[[plugs]]", 1)[0]
                + """
[[devices]]
type = "sw-rly01"
node_id = "relay-node"
id = "relay"
report_interval_ms = 1000
"""
            )

    def test_devices_and_legacy_plugs_cannot_be_mixed(self) -> None:
        with self.assertRaisesRegex(ConfigError, "cannot be configured together"):
            self.load(
                VALID_CONFIG
                + """
[[devices]]
type = "sw-rly01"
node_id = "relay-node"
id = "relay"
"""
            )

    def test_duplicate_id_is_rejected(self) -> None:
        with self.assertRaisesRegex(ConfigError, "duplicate plugs.id"):
            self.load(
                VALID_CONFIG
                + """
[[plugs]]
node_id = "node-2"
id = "kitchen"
default_name = "Other"
"""
            )

    def test_unknown_option_is_rejected(self) -> None:
        with self.assertRaisesRegex(ConfigError, "unknown option"):
            self.load(VALID_CONFIG.replace("port = 3500", "porrt = 3500"))

    def test_topic_wildcard_is_rejected(self) -> None:
        with self.assertRaisesRegex(ConfigError, "without wildcards"):
            self.load(VALID_CONFIG.replace('host = "broker.lan"', 'base_topic = "x/#"'))


if __name__ == "__main__":
    unittest.main()
