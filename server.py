"""Multi-device MQTT manager service."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone

from .config import Config
from .devices import SW_RLY01, get_device_profile
from .discovery import discovery_payload, discovery_topic
from .http_server import MetricsHttpServer
from .model import (
    Command,
    DeviceState,
    RELAY_STATE_CODE,
    RuntimeState,
    SwPlg01State,
    SwRly01State,
)
from .mqtt import MqttClient, MqttError, Publish


LOG = logging.getLogger(__name__)


class Manager:
    """Bridge ELTEX native MQTT topics to HA-friendly topics and Prometheus."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.state = RuntimeState.from_configs(config.devices)
        self.stop_event = threading.Event()
        self.client: MqttClient | None = None
        self.http = MetricsHttpServer(config.http, self.state)
        self._connected_once = False
        self._command_topics: dict[str, tuple[DeviceState, str, int | None]] = {}
        for device in self.state.devices.values():
            base = self._base(device)
            profile = get_device_profile(device.config.type)
            if device.config.type == SW_RLY01:
                for channel in profile.relay_channels:
                    self._command_topics[
                        f"{base}/relay/{channel + 1}/set"
                    ] = (device, "relay", channel)
            else:
                self._command_topics[f"{base}/relay/set"] = (device, "relay", 0)
            if profile.supports_led:
                self._command_topics[f"{base}/led/set"] = (device, "led", None)

    def _base(self, device: DeviceState) -> str:
        return f"{self.config.mqtt.base_topic}/{device.config.id}"

    @property
    def _manager_status_topic(self) -> str:
        return f"{self.config.mqtt.base_topic}/manager/status"

    def stop(self) -> None:
        """Request a graceful stop from a signal handler or caller."""
        self.stop_event.set()

    def _publish(
        self,
        topic: str,
        payload: str | bytes,
        *,
        retain: bool = False,
        qos: int | None = None,
    ) -> None:
        if self.client is None:
            raise MqttError("cannot publish while disconnected")
        self.client.publish(
            topic,
            payload,
            qos=self.config.mqtt.qos if qos is None else qos,
            retain=retain,
        )

    def _subscriptions(self) -> tuple[str, ...]:
        topics = [f"{self.config.mqtt.discovery_prefix}/status"]
        for device in self.state.devices.values():
            profile = get_device_profile(device.config.type)
            topics.append(f"dev/report/{device.config.node_id}/#")
            if device.config.type == SW_RLY01:
                topics.append(f"sys/event/{device.config.node_id}/LWT")
            if profile.supports_report_frequency or profile.supports_led:
                topics.append(f"sys/event/{device.config.node_id}")
        topics.extend(self._command_topics)
        return tuple(topics)

    def _publish_discovery(self) -> None:
        for device in self.state.devices.values():
            self._publish(
                discovery_topic(self.config.mqtt, device.config),
                discovery_payload(self.config.mqtt, device.config),
                retain=True,
            )

    def _publish_availability(self, device: DeviceState, available: bool) -> None:
        with self.state.lock:
            device.available = available
        self._publish(
            f"{self._base(device)}/availability",
            "online" if available else "offline",
            retain=True,
        )

    @staticmethod
    def _format_number(value: float) -> str:
        return format(value, ".15g")

    def _field_payload(self, device: DeviceState, field: str) -> str | None:
        try:
            value = device.field_value(field)
        except KeyError:
            return None
        if value is None:
            return None
        if device.is_switch_field(field):
            return "ON" if value else "OFF"
        return self._format_number(float(value))

    def _publish_fields(self, device: DeviceState, fields: tuple[str, ...]) -> None:
        for field in fields:
            payload = self._field_payload(device, field)
            if payload is not None:
                self._publish(f"{self._base(device)}/state/{field}", payload)

    def _publish_telemetry(self, device: DeviceState) -> None:
        with self.state.lock:
            telemetry = device.telemetry()
        telemetry["published_at"] = datetime.now(timezone.utc).isoformat(
            timespec="milliseconds"
        )
        self._publish(
            f"{self._base(device)}/telemetry",
            json.dumps(telemetry, ensure_ascii=False, separators=(",", ":")),
        )

    def _publish_raw(self, device: DeviceState, message: Publish) -> None:
        """Republish every native device message without coalescing or decoding."""
        raw_topic = f"{self._base(device)}/raw/{message.topic}"
        self._publish(raw_topic, message.payload)
        event = {
            "received_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "source_topic": message.topic,
            "payload": message.payload.decode("utf-8", errors="replace"),
            "qos": message.qos,
            "retain": message.retain,
        }
        self._publish(
            f"{self._base(device)}/events",
            json.dumps(event, ensure_ascii=False, separators=(",", ":")),
        )
        with self.state.lock:
            device.raw_messages_published += 1

    def _publish_command_result(
        self, device: DeviceState, command: Command, result: str, detail: str = ""
    ) -> None:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "command": command.kind,
            "channel": None if command.channel is None else command.channel + 1,
            "requested_state": (
                None
                if command.desired_state is None
                else "ON" if command.desired_state else "OFF"
            ),
            "result": result,
        }
        if detail:
            payload["detail"] = detail
        self._publish(
            f"{self._base(device)}/command/result",
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        )

    def _queue_command(self, device: DeviceState, command: Command) -> None:
        with self.state.lock:
            device.command_queue.append(command)
        self._dispatch_next(device)

    def _dispatch_next(self, device: DeviceState) -> None:
        with self.state.lock:
            if (
                device.command_inflight is not None
                or not device.command_queue
                or time.monotonic() < device.command_quarantine_until
            ):
                return
            command = device.command_queue.popleft()
            device.command_inflight = command
            device.command_deadline = (
                time.monotonic() + self.config.manager.command_timeout_seconds
            )
            device.commands_sent += 1
        if device.config.type == SW_RLY01 and command.kind == "relay":
            assert command.channel is not None
            topic = (
                f"dev/cmd/{device.config.node_id}/{command.channel}/"
                f"{RELAY_STATE_CODE}"
            )
        else:
            topic = f"sys/cmd/{device.config.node_id}"
        self._publish(
            topic,
            command.payload,
        )

    def _ensure_report_frequency(self, device: DeviceState) -> None:
        """Queue ATSETFREQ once the device is known to be reachable."""
        if not get_device_profile(device.config.type).supports_report_frequency:
            return
        if not device.config.report_interval_ms:
            return
        with self.state.lock:
            already_pending = (
                device.command_inflight is not None
                and device.command_inflight.kind == "report_interval"
            ) or any(
                command.kind == "report_interval" for command in device.command_queue
            )
            if device.report_interval_applied or already_pending:
                return
            device.command_queue.appendleft(
                Command(
                    "report_interval",
                    f"execute ATSETFREQ={device.config.report_interval_ms}",
                )
            )
        self._dispatch_next(device)

    def _poll_relay(self, device: DeviceState) -> None:
        for channel in get_device_profile(device.config.type).relay_channels:
            self._publish(
                f"dev/cmd/{device.config.node_id}/{channel}/{RELAY_STATE_CODE}",
                "GET",
            )

    def _handle_control(self, message: Publish) -> None:
        device, kind, channel = self._command_topics[message.topic]
        try:
            value = message.payload.decode("utf-8").strip().upper()
        except UnicodeDecodeError:
            value = ""
        if value not in {"ON", "OFF"}:
            command = Command(kind, "", None, channel)
            with self.state.lock:
                device.command_failures += 1
            self._publish_command_result(
                device, command, "invalid", "payload must be ON or OFF"
            )
            return
        desired = value == "ON"
        if device.config.type == SW_RLY01:
            command = Command(kind, "1" if desired else "0", desired, channel)
        else:
            firmware = (
                f"execute ATSETRELAY=0 {'on' if desired else 'off'}"
                if kind == "relay"
                else f"execute ATLS={'on' if desired else 'off'}"
            )
            command = Command(kind, firmware, desired, channel)
        self._queue_command(device, command)

    def _handle_execute_result(self, device: DeviceState, payload: bytes) -> None:
        text = payload.decode("utf-8", errors="replace").strip().lower()
        if text not in {"execute success", "execute failure"}:
            return
        with self.state.lock:
            if time.monotonic() < device.command_quarantine_until:
                # This is most likely the uncorrelated late response that the
                # quarantine exists to discard.
                return
            command = device.command_inflight
            if command is None:
                return
            device.command_inflight = None
            device.command_deadline = None
            success = text == "execute success"
            if success:
                device.command_successes += 1
                if command.kind == "report_interval":
                    device.report_interval_applied = True
                if command.kind == "led" and isinstance(device, SwPlg01State):
                    device.led_on = command.desired_state
            else:
                device.command_failures += 1

        self._publish_command_result(
            device, command, "success" if success else "failure"
        )
        if success and command.kind == "led":
            self._publish_fields(device, ("led",))
            self._publish_telemetry(device)
        if success and command.kind == "relay":
            # Only the subsequent 00250000 report is authoritative.
            self._poll_relay(device)
        self._dispatch_next(device)

    def _confirm_relay_report(self, device: DeviceState, channel: int) -> None:
        """Confirm a SW-RLY01 command once its matching state report arrives."""
        if not isinstance(device, SwRly01State):
            return
        with self.state.lock:
            command = device.command_inflight
            relay_channel = device.channel_state(channel)
            state = None if relay_channel is None else relay_channel.actual_state
            if (
                command is None
                or command.kind != "relay"
                or command.channel != channel
                or command.desired_state != state
            ):
                return
            device.command_inflight = None
            device.command_deadline = None
            device.command_successes += 1
        self._publish_command_result(device, command, "success")
        self._dispatch_next(device)

    def _handle_report(self, device: DeviceState, message: Publish) -> None:
        self._publish_raw(device, message)
        now_monotonic = time.monotonic()
        now = time.time()
        parts = message.topic.rsplit("/", 2)
        if len(parts) != 3:
            return
        _prefix, channel_text, code = parts
        try:
            channel = int(channel_text)
        except ValueError:
            return
        with self.state.lock:
            device.mark_message(report=True, now_monotonic=now_monotonic, now=now)
            fields = device.update_report(
                channel,
                code,
                message.payload,
                now_monotonic=now_monotonic,
                now=now,
            )
            became_available = not device.available
        if became_available:
            self._publish_availability(device, True)
        if fields:
            self._publish_fields(device, fields)
            self._publish_telemetry(device)
        if code == RELAY_STATE_CODE:
            self._confirm_relay_report(device, channel)
        if became_available:
            self._ensure_report_frequency(device)

    def _handle_event(self, device: DeviceState, message: Publish) -> None:
        self._publish_raw(device, message)
        with self.state.lock:
            device.mark_message(
                report=False, now_monotonic=time.monotonic(), now=time.time()
            )
        self._handle_execute_result(device, message.payload)

    def _handle_lwt(self, device: DeviceState, message: Publish) -> None:
        """Apply the device's retained MQTT last-will availability state."""
        self._publish_raw(device, message)
        payload = message.payload.decode("utf-8", errors="replace").strip().lower()
        if payload not in {"online", "offline"}:
            return
        available = payload == "online"
        with self.state.lock:
            device.mark_message(
                report=False, now_monotonic=time.monotonic(), now=time.time()
            )
            changed = device.available != available
        if changed:
            self._publish_availability(device, available)

    def _handle_message(self, message: Publish) -> None:
        if message.topic == f"{self.config.mqtt.discovery_prefix}/status":
            if message.payload.decode("utf-8", errors="replace").strip() == "online":
                self._publish_discovery()
            return
        if message.topic in self._command_topics:
            self._handle_control(message)
            return
        for device in self.state.devices.values():
            report_prefix = f"dev/report/{device.config.node_id}/"
            if message.topic.startswith(report_prefix):
                self._handle_report(device, message)
                return
            if message.topic == f"sys/event/{device.config.node_id}/LWT":
                self._handle_lwt(device, message)
                return
            if message.topic == f"sys/event/{device.config.node_id}":
                self._handle_event(device, message)
                return

    def _prepare_devices(self) -> None:
        now = time.monotonic()
        for device in self.state.devices.values():
            profile = get_device_profile(device.config.type)
            with self.state.lock:
                if device.command_inflight is not None:
                    # Relay, LED and interval commands are idempotent and can
                    # safely be retried after an uncertain connection loss.
                    device.command_queue.appendleft(device.command_inflight)
                    device.command_inflight = None
                    device.command_deadline = None
                device.command_queue = deque(
                    command
                    for command in device.command_queue
                    if command.kind != "report_interval"
                )
                if profile.supports_report_frequency and device.config.report_interval_ms:
                    device.command_queue.appendleft(
                        Command(
                            "report_interval",
                            f"execute ATSETFREQ={device.config.report_interval_ms}",
                        )
                    )
                device.next_relay_poll = now
                device.command_quarantine_until = 0.0
                device.report_interval_applied = False
                device.available = False
                device.clear_reported_state()
            self._publish(
                f"{self._base(device)}/availability", "offline", retain=True
            )
            for field in device.relay_fields:
                self._publish(f"{self._base(device)}/state/{field}", "None")
            if profile.supports_led and device.led_on is None:
                self._publish(f"{self._base(device)}/state/led", "None")

    def _check_timers(self) -> None:
        now = time.monotonic()
        for device in self.state.devices.values():
            profile = get_device_profile(device.config.type)
            with self.state.lock:
                poll_due = profile.supports_relay_poll and now >= device.next_relay_poll
                if poll_due:
                    device.next_relay_poll = (
                        now + device.config.relay_poll_interval_ms / 1000.0
                    )
                became_stale = (
                    profile.availability_expires_without_reports
                    and device.available
                    and device.last_report_monotonic is not None
                    and now - device.last_report_monotonic
                    > device.config.availability_timeout_ms / 1000.0
                )
                timed_out = (
                    device.command_inflight is not None
                    and device.command_deadline is not None
                    and now >= device.command_deadline
                )
                timeout_command = device.command_inflight if timed_out else None
                became_unavailable = (
                    timed_out
                    and not profile.availability_expires_without_reports
                    and device.available
                )
                if timed_out:
                    device.command_inflight = None
                    device.command_deadline = None
                    # Firmware responses carry no command ID. Delay only this
                    # device's next command so a late generic response is ignored
                    # without disrupting healthy devices on the shared broker.
                    device.command_quarantine_until = (
                        now + self.config.manager.command_timeout_seconds
                    )
                    device.command_timeouts += 1
                    device.command_failures += 1
            if poll_due:
                self._poll_relay(device)
            if became_stale:
                self._publish_availability(device, False)
            if became_unavailable:
                self._publish_availability(device, False)
            if timeout_command is not None:
                self._publish_command_result(
                    device, timeout_command, "timeout", "device did not acknowledge command"
                )
            self._dispatch_next(device)

    def _run_session(self) -> None:
        mqtt = self.config.mqtt
        client = MqttClient(
            mqtt.host,
            mqtt.port,
            mqtt.client_id,
            mqtt.username,
            mqtt.password,
            mqtt.keepalive,
            timeout=max(5.0, self.config.manager.command_timeout_seconds),
        )
        self.client = client
        client.connect(self._manager_status_topic, "offline")
        client.subscribe(self._subscriptions(), qos=mqtt.qos)
        with self.state.lock:
            if self._connected_once:
                self.state.mqtt_reconnects += 1
            self._connected_once = True
            self.state.mqtt_connected = True
        self._publish(self._manager_status_topic, "online", retain=True)
        self._publish_discovery()
        self._prepare_devices()
        for device in self.state.devices.values():
            self._dispatch_next(device)
        LOG.info("connected to mqtt://%s:%d", mqtt.host, mqtt.port)

        while not self.stop_event.is_set():
            message = client.receive(timeout=0.2)
            if message is not None:
                self._handle_message(message)
            self._check_timers()

    def run(self) -> None:
        """Run HTTP and reconnecting MQTT loops until :meth:`stop` is called."""
        self.http.start()
        LOG.info(
            "Prometheus endpoint listening on http://%s:%d%s",
            self.config.http.host,
            self.config.http.port,
            self.config.http.metrics_path,
        )
        try:
            while not self.stop_event.is_set():
                try:
                    self._run_session()
                except (MqttError, OSError, TimeoutError) as error:
                    with self.state.lock:
                        self.state.mqtt_errors += 1
                    LOG.warning("MQTT error: %s", error)
                finally:
                    with self.state.lock:
                        self.state.mqtt_connected = False
                    if self.client is not None:
                        if self.stop_event.is_set():
                            try:
                                self._publish(
                                    self._manager_status_topic,
                                    "offline",
                                    retain=True,
                                )
                            except (MqttError, OSError):
                                pass
                        self.client.close(graceful=self.stop_event.is_set())
                    self.client = None
                if self.stop_event.wait(self.config.manager.reconnect_delay_seconds):
                    break
        finally:
            self.http.close()
