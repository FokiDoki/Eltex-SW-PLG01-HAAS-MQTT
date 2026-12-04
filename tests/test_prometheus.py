from __future__ import annotations

import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from eltex_sw_plg01_manager.config import DeviceConfig, HttpConfig, PlugConfig
from eltex_sw_plg01_manager.http_server import MetricsHttpServer
from eltex_sw_plg01_manager.model import RuntimeState
from eltex_sw_plg01_manager.prometheus import render_metrics


class PrometheusTests(unittest.TestCase):
    def test_all_known_values_and_boolean_format(self) -> None:
        state = RuntimeState.from_configs(
            (PlugConfig("node", "kitchen", 'Kitchen "A"'),)
        )
        plug = state.plugs["node"]
        plug.available = True
        plug.power_w = 12.5
        plug.energy_wh = 1000.0
        plug.relay_closed = True
        plug.led_on = False
        text = render_metrics(state).decode()
        self.assertIn(
            'eltex_sw_plg01_info{node_id="node",plug_id="kitchen"} 1',
            text,
        )
        self.assertNotIn('name="', text)
        self.assertIn('eltex_sw_plg01_power_watts{plug_id="kitchen"} 12.5', text)
        self.assertIn('eltex_sw_plg01_relay_closed{plug_id="kitchen"} 1', text)
        self.assertIn('eltex_sw_plg01_led_on{plug_id="kitchen"} 0', text)
        self.assertIn(
            'eltex_device_info{device_id="kitchen",device_type="sw-plg01",node_id="node"} 1',
            text,
        )
        self.assertIn(
            'eltex_device_relay_closed{channel="1",device_id="kitchen",device_type="sw-plg01"} 1',
            text,
        )
        self.assertNotIn(" True", text)
        self.assertNotIn(" False", text)

    def test_two_channel_relay_uses_generic_metrics_with_channel_label(self) -> None:
        state = RuntimeState.from_configs(
            (DeviceConfig("relay-node", "hall", type="sw-rly01"),)
        )
        relay = state.devices["relay-node"]
        relay.available = True
        relay.channel_1.actual_state = True
        relay.channel_2.actual_state = False
        relay.rssi_dbm = -36.0
        text = render_metrics(state).decode()
        self.assertIn(
            'eltex_device_info{device_id="hall",device_type="sw-rly01",node_id="relay-node"} 1',
            text,
        )
        self.assertIn(
            'eltex_device_relay_closed{channel="1",device_id="hall",device_type="sw-rly01"} 1',
            text,
        )
        self.assertIn(
            'eltex_device_relay_closed{channel="2",device_id="hall",device_type="sw-rly01"} 0',
            text,
        )
        self.assertIn(
            'eltex_device_rssi_dbm{device_id="hall",device_type="sw-rly01"} -36.0',
            text,
        )
        self.assertNotIn('eltex_sw_plg01_info{node_id="relay-node"', text)

    def test_http_server_uses_the_configured_metrics_path(self) -> None:
        state = RuntimeState.from_configs((PlugConfig("node", "plug"),))
        server = MetricsHttpServer(
            HttpConfig(host="127.0.0.1", port=0, metrics_path="/custom-metrics"),
            state,
        )
        server.start()
        port = server.server.server_port
        try:
            with urlopen(
                f"http://127.0.0.1:{port}/custom-metrics",
                timeout=2,
            ) as response:
                self.assertEqual(response.status, 200)
                self.assertIn(
                    b"eltex_device_manager_info",
                    response.read(),
                )
            with self.assertRaises(HTTPError) as context:
                urlopen(f"http://127.0.0.1:{port}/metrics", timeout=2)
            self.assertEqual(context.exception.code, 404)
            context.exception.close()
        finally:
            server.close()


if __name__ == "__main__":
    unittest.main()
