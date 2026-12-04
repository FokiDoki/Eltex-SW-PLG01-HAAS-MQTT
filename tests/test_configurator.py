from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from eltex_sw_plg01_manager.config import load_config
from eltex_sw_plg01_manager.eltex_sw_plg01_configurator import (
    DeviceEntry,
    RegistrarSettings,
    WorkflowError,
    add_device,
    append_device,
    atomic_replace,
    collect_device_entry,
    collect_registrar_settings,
    default_device_id,
    parse_config,
    parse_ip_route_output,
    parse_proc_net_route,
    device_entries,
    print_device_summary,
    registrar_command,
    remove_device,
    restore_config,
    run_registrar,
    validate_manager_config,
)

BASE_CONFIG = """\
[http]
port = 3500

[mqtt]
host = "broker.lan"

[[plugs]]
node_id = "node-1"
id = "first"
default_name = "First plug"

[[plugs]]
node_id = "node-2"
id = "second"
"""


class GatewayDetectionTests(unittest.TestCase):
    def test_linux_ip_route_output(self) -> None:
        gateways = parse_ip_route_output(
            "default via 192.168.4.1 dev wlan0 proto dhcp metric 600\n"
            "default via invalid dev tun0 metric 50\n"
        )
        self.assertEqual(len(gateways), 1)
        self.assertEqual(gateways[0].address, "192.168.4.1")
        self.assertEqual(gateways[0].interface, "wlan0")
        self.assertEqual(gateways[0].metric, 600)

    def test_proc_net_route_output(self) -> None:
        gateways = parse_proc_net_route(
            "Iface Destination Gateway Flags RefCnt Use Metric Mask\n"
            "wlan0 00000000 0104A8C0 0003 0 0 600 00000000\n"
        )
        self.assertEqual(gateways[0].address, "192.168.4.1")
        self.assertEqual(gateways[0].interface, "wlan0")


class ConfigEditingTests(unittest.TestCase):
    def test_validation_uses_adjacent_config_module_in_a_flat_checkout(self) -> None:
        real_import = __import__

        def import_without_installed_package(
            name: str,
            globals: object = None,
            locals: object = None,
            fromlist: tuple[str, ...] = (),
            level: int = 0,
        ) -> object:
            if name == "eltex_sw_plg01_manager.config":
                error = ModuleNotFoundError(
                    "No module named 'eltex_sw_plg01_manager.config'"
                )
                error.name = "eltex_sw_plg01_manager.config"
                raise error
            return real_import(name, globals, locals, fromlist, level)

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("builtins.__import__", side_effect=import_without_installed_package),
        ):
            validate_manager_config(
                BASE_CONFIG,
                Path(directory, "config.toml"),
            )

    def test_default_device_id_uses_the_first_four_node_id_characters(self) -> None:
        self.assertEqual(
            default_device_id("1d9a0442-eda4-4078-89df-7ffa1064296a"),
            "eltex_1d9a",
        )

    def test_append_and_remove_preserve_other_devices(self) -> None:
        appended = append_device(
            BASE_CONFIG,
            DeviceEntry("node-3", "third", "Кухня"),
        )
        entries = device_entries(parse_config(appended))
        self.assertEqual([entry.id for entry in entries], ["first", "second", "third"])
        self.assertIn('default_name = "Кухня"', appended)

        updated = remove_device(appended, 1)
        entries = device_entries(parse_config(updated))
        self.assertEqual([entry.id for entry in entries], ["first", "third"])
        self.assertIn('id = "first"', updated)
        self.assertIn('id = "third"', updated)

    def test_append_relay_to_new_devices_table_writes_its_type(self) -> None:
        source = """\
[mqtt]
host = "broker.lan"
"""
        updated = append_device(
            source,
            DeviceEntry("relay-node", "hall", "Hall relay", "sw-rly01"),
        )
        self.assertIn("[[devices]]", updated)
        self.assertIn('type = "sw-rly01"', updated)
        self.assertEqual(device_entries(parse_config(updated))[0].type, "sw-rly01")

    def test_adding_relay_migrates_legacy_plugs_to_typed_devices(self) -> None:
        updated = append_device(
            BASE_CONFIG,
            DeviceEntry("relay-node", "hall", "Hall relay", "sw-rly01"),
        )
        self.assertNotIn("[[plugs]]", updated)
        self.assertEqual(
            [entry.type for entry in device_entries(parse_config(updated))],
            ["sw-plg01", "sw-plg01", "sw-rly01"],
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "config.toml")
            path.write_text(updated, encoding="utf-8")
            self.assertEqual(len(load_config(path).devices), 3)

    def test_single_device_collection_flow_accepts_sw_rly01(self) -> None:
        with (
            patch(
                "eltex_sw_plg01_manager.eltex_sw_plg01_configurator.UI.choose",
                return_value=1,
            ),
            patch(
                "eltex_sw_plg01_manager.eltex_sw_plg01_configurator.UI.prompt",
                side_effect=["relay-node", "hall", "Hall relay"],
            ),
        ):
            entry = collect_device_entry([])
        self.assertEqual(entry, DeviceEntry("relay-node", "hall", "Hall relay", "sw-rly01"))

    def test_toml_comments_and_unrelated_formatting_are_preserved(self) -> None:
        source = """\
# Manager comment
[mqtt] # broker settings
host = "broker.lan"  # keep this comment

[[plugs]]
node_id = "node-1"
id = "first"
"""
        appended = append_device(source, DeviceEntry("node-2", "second"))
        updated = remove_device(appended, 1)
        self.assertIn("# Manager comment", updated)
        self.assertIn("[mqtt] # broker settings", updated)
        self.assertIn('host = "broker.lan"  # keep this comment', updated)
        self.assertEqual(updated, source)

    def test_removing_the_last_device_produces_a_valid_empty_manager(self) -> None:
        one_device = remove_device(BASE_CONFIG, 1)
        empty = remove_device(one_device, 0)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "config.toml")
            path.write_text(empty, encoding="utf-8")
            self.assertEqual(load_config(path).plugs, ())

    def test_atomic_write_can_be_rolled_back_with_original_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "config.toml")
            original = b"original\n"
            path.write_bytes(original)
            path.chmod(0o640)
            atomic_replace(path, b"updated\n")
            self.assertEqual(path.read_bytes(), b"updated\n")
            restore_config(path, original)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)

    def test_failed_registration_rolls_back_the_manager_config(self) -> None:
        settings = RegistrarSettings(
            home_ssid="Home",
            home_password="secret",
            mqtt_broker="broker.lan:1883",
            mqtt_login="",
            mqtt_password="",
            device_host="192.168.4.1",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "config.toml")
            path.write_text(BASE_CONFIG, encoding="utf-8")
            with (
                patch(
                    "eltex_sw_plg01_manager.eltex_sw_plg01_configurator."
                    "show_device_access_point_instructions",
                    return_value="192.168.4.1",
                ),
                patch(
                    "eltex_sw_plg01_manager.eltex_sw_plg01_configurator."
                    "collect_device_entry",
                    return_value=DeviceEntry("node-3", "third"),
                ),
                patch(
                    "eltex_sw_plg01_manager.eltex_sw_plg01_configurator."
                    "collect_registrar_settings",
                    return_value=settings,
                ),
                patch(
                    "eltex_sw_plg01_manager.eltex_sw_plg01_configurator.run_registrar",
                    return_value=1,
                ),
                patch(
                    "eltex_sw_plg01_manager.eltex_sw_plg01_configurator.UI.confirm",
                    return_value=True,
                ),
                redirect_stdout(io.StringIO()),
                self.assertRaisesRegex(WorkflowError, "did not confirm"),
            ):
                add_device(path, Path("/tmp/plgreg.py"), BASE_CONFIG)
            self.assertEqual(path.read_text(encoding="utf-8"), BASE_CONFIG)


class RegistrarCommandTests(unittest.TestCase):
    def settings(self) -> RegistrarSettings:
        return RegistrarSettings(
            home_ssid="Home",
            home_password="secret",
            mqtt_broker="broker.lan:1883",
            mqtt_login="user",
            mqtt_password="mqtt-secret",
            device_host="192.168.4.1",
        )

    def test_required_plgreg_parameters_are_forwarded(self) -> None:
        command = registrar_command(
            Path("/tmp/plgreg.py"),
            DeviceEntry("node", "relay", type="sw-rly01"),
            self.settings(),
        )
        self.assertIn("--ssid", command)
        self.assertIn("--password", command)
        self.assertIn("--mqtt-broker", command)
        self.assertIn("--mqtt-login", command)
        self.assertIn("--mqtt-password", command)
        self.assertIn("--node-id", command)
        self.assertIn("--host", command)
        self.assertNotIn("--port", command)
        self.assertNotIn("--timeout", command)

    def test_registration_prompts_have_no_broker_or_transport_defaults(self) -> None:
        with (
            patch(
                "eltex_sw_plg01_manager.eltex_sw_plg01_configurator.UI.prompt",
                side_effect=["Home", "broker.lan:1883", "user"],
            ) as prompt,
            patch(
                "eltex_sw_plg01_manager.eltex_sw_plg01_configurator.UI.secret",
                side_effect=["wi-fi-secret", "mqtt-secret"],
            ),
        ):
            settings = collect_registrar_settings(
                parse_config(BASE_CONFIG),
                Path("/tmp/config.toml"),
                "192.168.4.1",
            )

        broker_prompt = next(
            call
            for call in prompt.call_args_list
            if call.args[0] == "MQTT broker reachable by the device"
        )
        self.assertNotIn("default", broker_prompt.kwargs)
        labels = [call.args[0] for call in prompt.call_args_list]
        self.assertNotIn("Device setup TCP port", labels)
        self.assertNotIn("Registration timeout in seconds", labels)
        self.assertEqual(settings.mqtt_broker, "broker.lan:1883")

    def test_review_omits_passwords_and_registration_transport_defaults(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            print_device_summary(
                Path("/tmp/config.toml"),
                DeviceEntry("node", "device"),
                self.settings(),
            )
        review = output.getvalue()
        self.assertNotIn("Passwords:", review)
        self.assertNotIn("56684", review)
        self.assertNotIn("timeout", review.lower())

    def test_plgreg_credit_is_printed_after_failed_run(self) -> None:
        events: list[str] = []

        with (
            patch.object(Path, "is_file", return_value=True),
            patch(
                "eltex_sw_plg01_manager.eltex_sw_plg01_configurator.subprocess.run",
                return_value=type("Result", (), {"returncode": 1})(),
            ),
            patch(
                "eltex_sw_plg01_manager.eltex_sw_plg01_configurator.UI.rule",
                side_effect=lambda message: events.append(message),
            ),
            patch(
                "builtins.print",
                side_effect=lambda message: events.append(message),
            ),
        ):
            self.assertEqual(
                run_registrar(
                    Path("/tmp/plgreg.py"),
                    DeviceEntry("node", "device"),
                    self.settings(),
                ),
                1,
            )

        self.assertEqual(events[-2], "END plgreg.py OUTPUT")
        self.assertEqual(
            events[-1],
            "Thanks to Kerd for plgreg.py "
            "(https://github.com/Kerd/eltex_sw_plg01).",
        )


if __name__ == "__main__":
    unittest.main()
