from __future__ import annotations

import time
import unittest
from unittest.mock import Mock

from eltex_sw_plg01_manager.config import (
    Config,
    HttpConfig,
    ManagerConfig,
    MqttConfig,
    PlugConfig,
)
from eltex_sw_plg01_manager.model import Command, RuntimeState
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


if __name__ == "__main__":
    unittest.main()

