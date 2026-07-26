from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from paho.mqtt import client as paho

from eltex_sw_plg01_manager.mqtt import MqttClient, MqttError, Publish


class MqttAdapterTests(unittest.TestCase):
    def make_client(self) -> tuple[MqttClient, Mock]:
        backend = Mock()
        backend.connect.return_value = paho.MQTT_ERR_SUCCESS
        backend.loop.return_value = paho.MQTT_ERR_SUCCESS
        backend.subscribe.return_value = (paho.MQTT_ERR_SUCCESS, 1)
        backend.publish.return_value = SimpleNamespace(rc=paho.MQTT_ERR_SUCCESS)
        backend.disconnect.return_value = paho.MQTT_ERR_SUCCESS
        backend.socket.return_value = None
        with patch(
            "eltex_sw_plg01_manager.mqtt.paho.Client",
            return_value=backend,
        ):
            client = MqttClient(
                "broker.lan",
                1883,
                "manager",
                "user",
                "secret",
                30,
                timeout=0.1,
            )
        return client, backend

    def test_connection_uses_v311_credentials_and_retained_will(self) -> None:
        client, backend = self.make_client()

        def connect_callback(*_args: object, **_kwargs: object) -> int:
            client._on_connect(
                backend, None, None, SimpleNamespace(is_failure=False), None
            )
            return paho.MQTT_ERR_SUCCESS

        backend.loop.side_effect = connect_callback
        client.connect("manager/status", "offline")

        backend.username_pw_set.assert_called_once_with("user", "secret")
        backend.will_set.assert_called_once_with(
            "manager/status", "offline", qos=1, retain=True
        )
        backend.connect.assert_called_once_with("broker.lan", 1883, 30)

    def test_incoming_message_is_converted_to_publish(self) -> None:
        client, backend = self.make_client()
        client._connected = True
        client._on_message(
            backend,
            None,
            SimpleNamespace(
                topic="dev/report/node/code",
                payload=b"12.5",
                qos=1,
                retain=False,
            ),
        )
        self.assertEqual(
            client.receive(),
            Publish("dev/report/node/code", b"12.5", 1, False),
        )

    def test_publish_and_subscribe_errors_are_reported(self) -> None:
        client, backend = self.make_client()
        backend.publish.return_value = SimpleNamespace(rc=paho.MQTT_ERR_NO_CONN)
        with self.assertRaisesRegex(MqttError, "publish"):
            client.publish("topic", "payload", qos=1)

        backend.subscribe.return_value = (paho.MQTT_ERR_NO_CONN, None)
        with self.assertRaisesRegex(MqttError, "subscribe"):
            client.subscribe(("one", "two"))


if __name__ == "__main__":
    unittest.main()
