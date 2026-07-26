"""Synchronous manager adapter around the Eclipse Paho MQTT client."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from paho.mqtt import client as paho


class MqttError(RuntimeError):
    """Raised for MQTT connection, subscription, or transport errors."""


@dataclass(frozen=True)
class Publish:
    topic: str
    payload: bytes
    qos: int
    retain: bool


class MqttClient:
    """Expose Paho through the manager's single-threaded event-loop interface."""

    def __init__(
        self,
        host: str,
        port: int,
        client_id: str,
        username: str,
        password: str,
        keepalive: int,
        timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        self.keepalive = keepalive
        self.timeout = timeout
        self._messages: deque[Publish] = deque()
        self._connected = False
        self._closing = False
        self._connection_error: str | None = None
        self._subscription_error: str | None = None
        self._client = paho.Client(
            callback_api_version=paho.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            clean_session=True,
            protocol=paho.MQTTv311,
            reconnect_on_failure=False,
        )
        self._client.connect_timeout = timeout
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._client.on_subscribe = self._on_subscribe
        if username:
            self._client.username_pw_set(username, password or None)

    @staticmethod
    def _reason_failed(reason_code: object) -> bool:
        return bool(getattr(reason_code, "is_failure", False))

    def _on_connect(
        self,
        _client: paho.Client,
        _userdata: object,
        _flags: object,
        reason_code: object,
        _properties: object,
    ) -> None:
        if self._reason_failed(reason_code):
            self._connection_error = f"broker rejected the connection: {reason_code}"
            return
        self._connected = True
        self._connection_error = None

    def _on_disconnect(
        self,
        _client: paho.Client,
        _userdata: object,
        _flags: object,
        reason_code: object,
        _properties: object,
    ) -> None:
        self._connected = False
        if not self._closing:
            self._connection_error = f"MQTT connection closed: {reason_code}"

    def _on_message(
        self,
        _client: paho.Client,
        _userdata: object,
        message: paho.MQTTMessage,
    ) -> None:
        self._messages.append(
            Publish(
                topic=message.topic,
                payload=bytes(message.payload),
                qos=message.qos,
                retain=message.retain,
            )
        )

    def _on_subscribe(
        self,
        _client: paho.Client,
        _userdata: object,
        _mid: int,
        reason_codes: list[object],
        _properties: object,
    ) -> None:
        rejected = [str(code) for code in reason_codes if self._reason_failed(code)]
        if rejected:
            self._subscription_error = ", ".join(rejected)

    @staticmethod
    def _check_result(result: int, action: str) -> None:
        if result != paho.MQTT_ERR_SUCCESS:
            raise MqttError(f"could not {action}: {paho.error_string(result)}")

    def _check_callback_errors(self) -> None:
        if self._connection_error is not None:
            raise MqttError(self._connection_error)
        if self._subscription_error is not None:
            raise MqttError(
                f"broker rejected an MQTT subscription: {self._subscription_error}"
            )

    def connect(self, will_topic: str, will_payload: str) -> None:
        """Open a clean MQTT 3.1.1 session with a retained QoS 1 last will."""
        self._client.will_set(
            will_topic,
            will_payload,
            qos=1,
            retain=True,
        )
        result = self._client.connect(self.host, self.port, self.keepalive)
        self._check_result(result, "start the MQTT connection")

        deadline = time.monotonic() + self.timeout
        while not self._connected:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("timed out waiting for MQTT CONNACK")
            result = self._client.loop(timeout=min(0.2, remaining))
            self._check_result(result, "complete the MQTT connection")
            self._check_callback_errors()

    def subscribe(self, topics: Iterable[str], qos: int = 1) -> None:
        subscriptions = [(topic, qos) for topic in topics]
        if not subscriptions:
            return
        result, _mid = self._client.subscribe(subscriptions)
        self._check_result(result, "subscribe to MQTT topics")

    def publish(
        self,
        topic: str,
        payload: str | bytes,
        *,
        qos: int = 0,
        retain: bool = False,
    ) -> None:
        info = self._client.publish(topic, payload, qos=qos, retain=retain)
        self._check_result(info.rc, f"publish to {topic}")

    def receive(self, timeout: float = 0.2) -> Publish | None:
        """Process network traffic and return the next application message."""
        if self._messages:
            return self._messages.popleft()
        result = self._client.loop(timeout=max(0.0, timeout))
        self._check_result(result, "process MQTT traffic")
        self._check_callback_errors()
        return self._messages.popleft() if self._messages else None

    def close(self, graceful: bool = True) -> None:
        self._closing = True
        try:
            if graceful:
                result = self._client.disconnect()
                if result == paho.MQTT_ERR_SUCCESS:
                    self._client.loop(timeout=0.1)
            else:
                mqtt_socket = self._client.socket()
                if mqtt_socket is not None:
                    mqtt_socket.close()
        finally:
            self._connected = False
