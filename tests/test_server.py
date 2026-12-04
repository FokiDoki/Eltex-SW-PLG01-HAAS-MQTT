from __future__ import annotations

import time
import unittest
from unittest.mock import Mock, call

from eltex_sw_plg01_manager.config import (
    Config,
    HttpConfig,
    ManagerConfig,
    MqttConfig,
    DeviceConfig,
    PlugConfig,
)
from eltex_sw_plg01_manager.model import Command, RELAY_STATE_CODE, RuntimeState
from eltex_sw_plg01_manager.mqtt import Publish
from eltex_sw_plg01_manager.server import Manager


class ServerTimerTests(unittest.TestCase):
    def make_manager(self) -> Manager:
        plug_config = PlugConfig("node", "plug", "Plug")
        manager = object.__new__(Manager)
        manager.config = Config(
            HttpConfig(), MqttConfig(), ManagerConfig(command_timeout_seconds=1.0),
            (plug_config,),
        )
        manager.state = RuntimeState.from_configs((plug_config,))
        manager._poll_relay = Mock()
        manager._publish_availability = Mock()
        manager._publish_command_result = Mock()
        manager._dispatch_next = Mock()
        return manager

    def test_command_timeout_is_isolated_to_the_plug(self) -> None:
        manager = self.make_manager()
        plug = manager.state.plugs["node"]
        plug.next_relay_poll = time.monotonic() + 60
        plug.command_inflight = Command("led", "execute ATLS=on", True)
        plug.command_deadline = time.monotonic() - 1

        # In particular, this must not raise MqttError and reconnect the
        # shared broker session used by all configured plugs.
        manager._check_timers()

        self.assertIsNone(plug.command_inflight)
        self.assertEqual(plug.command_timeouts, 1)
        self.assertEqual(plug.command_failures, 1)
        self.assertGreater(plug.command_quarantine_until, time.monotonic())
        manager._publish_command_result.assert_called_once()


class RelayServerTests(unittest.TestCase):
    def make_manager(self) -> Manager:
        relay_config = DeviceConfig("relay-node", "hall", type="sw-rly01")
        manager = object.__new__(Manager)
        manager.config = Config(
            HttpConfig(),
            MqttConfig(base_topic="devices"),
            ManagerConfig(command_timeout_seconds=1.0),
            (relay_config,),
        )
        manager.state = RuntimeState.from_configs((relay_config,))
        manager.client = Mock()
        relay = manager.state.devices["relay-node"]
        manager._command_topics = {
            "devices/hall/relay/1/set": (relay, "relay", 0),
            "devices/hall/relay/2/set": (relay, "relay", 1),
        }
        return manager

    def test_relay_command_uses_channel_topic_and_report_acknowledgement(self) -> None:
        manager = self.make_manager()
        relay = manager.state.devices["relay-node"]

        manager._handle_control(Publish("devices/hall/relay/2/set", b"ON", 1, False))

        self.assertEqual(relay.command_inflight, Command("relay", "1", True, 1))
        self.assertIsNone(relay.channel_2.actual_state)
        self.assertIn(
            call(
                "dev/cmd/relay-node/1/00250000",
                "1",
                qos=1,
                retain=False,
            ),
            manager.client.publish.call_args_list,
        )

        manager._handle_report(
            relay,
            Publish(
                f"dev/report/relay-node/1/{RELAY_STATE_CODE}",
                b"1",
                1,
                False,
            ),
        )

        self.assertTrue(relay.channel_2.actual_state)
        self.assertIsNone(relay.command_inflight)
        self.assertEqual(relay.command_successes, 1)
        self.assertTrue(
            any(
                args.args[0] == "devices/hall/state/relay_2" and args.args[1] == "ON"
                for args in manager.client.publish.call_args_list
            )
        )

    def test_relay_poll_requests_both_channels(self) -> None:
        manager = self.make_manager()
        relay = manager.state.devices["relay-node"]

        manager._poll_relay(relay)

        self.assertIn(
            call(
                f"dev/cmd/relay-node/0/{RELAY_STATE_CODE}",
                "GET",
                qos=1,
                retain=False,
            ),
            manager.client.publish.call_args_list,
        )
        self.assertIn(
            call(
                f"dev/cmd/relay-node/1/{RELAY_STATE_CODE}",
                "GET",
                qos=1,
                retain=False,
            ),
            manager.client.publish.call_args_list,
        )

    def test_relay_subscriptions_have_two_controls_and_no_plug_event_topic(self) -> None:
        manager = self.make_manager()
        subscriptions = manager._subscriptions()
        self.assertIn("devices/hall/relay/1/set", subscriptions)
        self.assertIn("devices/hall/relay/2/set", subscriptions)
        self.assertIn("sys/event/relay-node/LWT", subscriptions)
        self.assertNotIn("sys/event/relay-node", subscriptions)

    def test_relay_availability_follows_retained_lwt(self) -> None:
        manager = self.make_manager()
        relay = manager.state.devices["relay-node"]

        manager._handle_message(
            Publish("sys/event/relay-node/LWT", b"Online", 1, True)
        )
        self.assertTrue(relay.available)
        self.assertIn(
            call("devices/hall/availability", "online", qos=1, retain=True),
            manager.client.publish.call_args_list,
        )

        manager._handle_message(
            Publish("sys/event/relay-node/LWT", b"Offline", 1, True)
        )
        self.assertFalse(relay.available)
        self.assertIn(
            call("devices/hall/availability", "offline", qos=1, retain=True),
            manager.client.publish.call_args_list,
        )

    def test_relay_availability_does_not_expire_while_idle(self) -> None:
        manager = self.make_manager()
        relay = manager.state.devices["relay-node"]
        relay.available = True
        relay.last_report_monotonic = time.monotonic() - 60
        manager._publish_availability = Mock()

        manager._check_timers()

        manager._publish_availability.assert_not_called()
        self.assertTrue(relay.available)

    def test_relay_command_timeout_marks_device_offline(self) -> None:
        manager = self.make_manager()
        relay = manager.state.devices["relay-node"]
        relay.available = True
        relay.command_inflight = Command("relay", "1", True, 0)
        relay.command_deadline = time.monotonic() - 1
        manager._publish_availability = Mock()

        manager._check_timers()

        manager._publish_availability.assert_called_once_with(relay, False)
        self.assertEqual(relay.command_timeouts, 1)


if __name__ == "__main__":
    unittest.main()
