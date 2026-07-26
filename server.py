"""Multi-plug MQTT manager service."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone

from .config import Config
from .discovery import discovery_payload, discovery_topic
from .http_server import MetricsHttpServer
from .model import Command, PlugState, RELAY_STATE_CODE, RuntimeState
from .mqtt import MqttClient, MqttError, Publish


LOG = logging.getLogger(__name__)


class Manager:
    """Bridge ELTEX native MQTT topics to HA-friendly topics and Prometheus."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.state = RuntimeState.from_configs(config.plugs)
        self.stop_event = threading.Event()
        self.client: MqttClient | None = None
        self.http = MetricsHttpServer(config.http, self.state)
        self._connected_once = False
        self._command_topics: dict[str, tuple[PlugState, str]] = {}
        for plug in self.state.plugs.values():
            base = self._base(plug)
            self._command_topics[f"{base}/relay/set"] = (plug, "relay")
            self._command_topics[f"{base}/led/set"] = (plug, "led")

    def _base(self, plug: PlugState) -> str:
        return f"{self.config.mqtt.base_topic}/{plug.config.id}"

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
        for plug in self.state.plugs.values():
            topics.extend(
                (
                    f"dev/report/{plug.config.node_id}/#",
                    f"sys/event/{plug.config.node_id}",
                    f"{self._base(plug)}/relay/set",
                    f"{self._base(plug)}/led/set",
                )
            )
        return tuple(topics)

    def _publish_discovery(self) -> None:
        for plug in self.state.plugs.values():
            self._publish(
                discovery_topic(self.config.mqtt, plug.config),
                discovery_payload(self.config.mqtt, plug.config),
                retain=True,
            )

    def _publish_availability(self, plug: PlugState, available: bool) -> None:
        with self.state.lock:
            plug.available = available
        self._publish(
            f"{self._base(plug)}/availability",
            "online" if available else "offline",
            retain=True,
        )

    @staticmethod
    def _format_number(value: float) -> str:
        return format(value, ".15g")

    def _field_payload(self, plug: PlugState, field: str) -> str | None:
        values: dict[str, float | bool | None] = {
            "energy_wh": plug.energy_wh,
            "energy_kwh": plug.energy_kwh,
            "power": plug.power_w,
            "current": plug.current_a,
            "voltage": plug.voltage_v,
            "apparent_power": plug.apparent_power_va,
            "power_factor": plug.power_factor,
            "rssi": plug.rssi_dbm,
            "snr": plug.snr_db,
            "update_interval": (
                None
                if plug.update_interval_seconds is None
                else plug.update_interval_seconds * 1000.0
            ),
            "relay": plug.relay_closed,
            "led": plug.led_on,
        }
        value = values[field]
        if value is None:
            return None
        if field in {"relay", "led"}:
            return "ON" if value else "OFF"
        return self._format_number(float(value))

    def _publish_fields(self, plug: PlugState, fields: tuple[str, ...]) -> None:
        for field in fields:
            payload = self._field_payload(plug, field)
            if payload is not None:
                self._publish(f"{self._base(plug)}/state/{field}", payload)

    def _publish_telemetry(self, plug: PlugState) -> None:
        with self.state.lock:
            telemetry = plug.telemetry()
        telemetry["published_at"] = datetime.now(timezone.utc).isoformat(
            timespec="milliseconds"
        )
        self._publish(
            f"{self._base(plug)}/telemetry",
            json.dumps(telemetry, ensure_ascii=False, separators=(",", ":")),
        )

    def _publish_raw(self, plug: PlugState, message: Publish) -> None:
        """Republish every native device message without coalescing or decoding."""
        raw_topic = f"{self._base(plug)}/raw/{message.topic}"
        self._publish(raw_topic, message.payload)
        event = {
            "received_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "source_topic": message.topic,
            "payload": message.payload.decode("utf-8", errors="replace"),
            "qos": message.qos,
            "retain": message.retain,
        }
        self._publish(
            f"{self._base(plug)}/events",
            json.dumps(event, ensure_ascii=False, separators=(",", ":")),
        )
        with self.state.lock:
            plug.raw_messages_published += 1

    def _publish_command_result(
        self, plug: PlugState, command: Command, result: str, detail: str = ""
    ) -> None:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "command": command.kind,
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
            f"{self._base(plug)}/command/result",
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        )

    def _queue_command(self, plug: PlugState, command: Command) -> None:
        with self.state.lock:
            plug.command_queue.append(command)
        self._dispatch_next(plug)

    def _dispatch_next(self, plug: PlugState) -> None:
        with self.state.lock:
            if (
                plug.command_inflight is not None
                or not plug.command_queue
                or time.monotonic() < plug.command_quarantine_until
            ):
                return
            command = plug.command_queue.popleft()
            plug.command_inflight = command
            plug.command_deadline = (
                time.monotonic() + self.config.manager.command_timeout_seconds
            )
            plug.commands_sent += 1
        self._publish(
            f"sys/cmd/{plug.config.node_id}",
            command.payload,
        )

    def _ensure_report_frequency(self, plug: PlugState) -> None:
        """Queue ATSETFREQ once the device is known to be reachable."""
        if not plug.config.report_interval_ms:
            return
        with self.state.lock:
            already_pending = (
                plug.command_inflight is not None
                and plug.command_inflight.kind == "report_interval"
            ) or any(
                command.kind == "report_interval" for command in plug.command_queue
            )
            if plug.report_interval_applied or already_pending:
                return
            plug.command_queue.appendleft(
                Command(
                    "report_interval",
                    f"execute ATSETFREQ={plug.config.report_interval_ms}",
                )
            )
        self._dispatch_next(plug)

    def _poll_relay(self, plug: PlugState) -> None:
        self._publish(
            f"dev/cmd/{plug.config.node_id}/0/{RELAY_STATE_CODE}",
            "GET",
        )

    def _handle_control(self, message: Publish) -> None:
        plug, kind = self._command_topics[message.topic]
        try:
            value = message.payload.decode("utf-8").strip().upper()
        except UnicodeDecodeError:
            value = ""
        if value not in {"ON", "OFF"}:
            command = Command(kind, "", None)
            with self.state.lock:
                plug.command_failures += 1
            self._publish_command_result(
                plug, command, "invalid", "payload must be ON or OFF"
            )
            return
        desired = value == "ON"
        firmware = (
            f"execute ATSETRELAY=0 {'on' if desired else 'off'}"
            if kind == "relay"
            else f"execute ATLS={'on' if desired else 'off'}"
        )
        self._queue_command(plug, Command(kind, firmware, desired))

    def _handle_execute_result(self, plug: PlugState, payload: bytes) -> None:
        text = payload.decode("utf-8", errors="replace").strip().lower()
        if text not in {"execute success", "execute failure"}:
            return
        with self.state.lock:
            if time.monotonic() < plug.command_quarantine_until:
                # This is most likely the uncorrelated late response that the
                # quarantine exists to discard.
                return
            command = plug.command_inflight
            if command is None:
                return
            plug.command_inflight = None
            plug.command_deadline = None
            success = text == "execute success"
            if success:
                plug.command_successes += 1
                if command.kind == "report_interval":
                    plug.report_interval_applied = True
                if command.kind == "led":
                    plug.led_on = command.desired_state
            else:
                plug.command_failures += 1

        self._publish_command_result(
            plug, command, "success" if success else "failure"
        )
        if success and command.kind == "led":
            self._publish_fields(plug, ("led",))
            self._publish_telemetry(plug)
        if success and command.kind == "relay":
            # Only the subsequent 00250000 report is authoritative.
            self._poll_relay(plug)
        self._dispatch_next(plug)

    def _handle_report(self, plug: PlugState, message: Publish) -> None:
        self._publish_raw(plug, message)
        now_monotonic = time.monotonic()
        now = time.time()
        code = message.topic.rsplit("/", 1)[-1]
        with self.state.lock:
            plug.mark_message(report=True, now_monotonic=now_monotonic, now=now)
            fields = plug.update_report(
                code, message.payload, now_monotonic=now_monotonic
            )
            became_available = not plug.available
        if became_available:
            self._publish_availability(plug, True)
        if fields:
            self._publish_fields(plug, fields)
            self._publish_telemetry(plug)
        if became_available:
            self._ensure_report_frequency(plug)

    def _handle_event(self, plug: PlugState, message: Publish) -> None:
        self._publish_raw(plug, message)
        with self.state.lock:
            plug.mark_message(
                report=False, now_monotonic=time.monotonic(), now=time.time()
            )
        self._handle_execute_result(plug, message.payload)

    def _handle_message(self, message: Publish) -> None:
        if message.topic == f"{self.config.mqtt.discovery_prefix}/status":
            if message.payload.decode("utf-8", errors="replace").strip() == "online":
                self._publish_discovery()
            return
        if message.topic in self._command_topics:
            self._handle_control(message)
            return
        for plug in self.state.plugs.values():
            report_prefix = f"dev/report/{plug.config.node_id}/"
            if message.topic.startswith(report_prefix):
                self._handle_report(plug, message)
                return
            if message.topic == f"sys/event/{plug.config.node_id}":
                self._handle_event(plug, message)
                return

    def _prepare_plugs(self) -> None:
        now = time.monotonic()
        for plug in self.state.plugs.values():
            with self.state.lock:
                if plug.command_inflight is not None:
                    # Relay, LED and interval commands are idempotent and can
                    # safely be retried after an uncertain connection loss.
                    plug.command_queue.appendleft(plug.command_inflight)
                    plug.command_inflight = None
                    plug.command_deadline = None
                plug.command_queue = deque(
                    command
                    for command in plug.command_queue
                    if command.kind != "report_interval"
                )
                if plug.config.report_interval_ms:
                    plug.command_queue.appendleft(
                        Command(
                            "report_interval",
                            f"execute ATSETFREQ={plug.config.report_interval_ms}",
                        )
                    )
                plug.next_relay_poll = now
                plug.command_quarantine_until = 0.0
                plug.report_interval_applied = False
                plug.available = False
                plug.relay_closed = None
            self._publish(
                f"{self._base(plug)}/availability", "offline", retain=True
            )
            self._publish(f"{self._base(plug)}/state/relay", "None")
            if plug.led_on is None:
                self._publish(f"{self._base(plug)}/state/led", "None")

    def _check_timers(self) -> None:
        now = time.monotonic()
        for plug in self.state.plugs.values():
            with self.state.lock:
                poll_due = now >= plug.next_relay_poll
                if poll_due:
                    plug.next_relay_poll = (
                        now + plug.config.relay_poll_interval_ms / 1000.0
                    )
                became_stale = (
                    plug.available
                    and plug.last_report_monotonic is not None
                    and now - plug.last_report_monotonic
                    > plug.config.availability_timeout_ms / 1000.0
                )
                timed_out = (
                    plug.command_inflight is not None
                    and plug.command_deadline is not None
                    and now >= plug.command_deadline
                )
                timeout_command = plug.command_inflight if timed_out else None
                if timed_out:
                    plug.command_inflight = None
                    plug.command_deadline = None
                    # Firmware responses carry no command ID. Delay only this
                    # plug's next command so a late generic response is ignored
                    # without disrupting healthy plugs on the shared broker.
                    plug.command_quarantine_until = (
                        now + self.config.manager.command_timeout_seconds
                    )
                    plug.command_timeouts += 1
                    plug.command_failures += 1
            if poll_due:
                self._poll_relay(plug)
            if became_stale:
                self._publish_availability(plug, False)
            if timeout_command is not None:
                self._publish_command_result(
                    plug, timeout_command, "timeout", "device did not acknowledge command"
                )
            self._dispatch_next(plug)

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
        self._prepare_plugs()
        for plug in self.state.plugs.values():
            self._dispatch_next(plug)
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
