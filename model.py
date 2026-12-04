"""Runtime models and MQTT report decoding for ELTEX devices."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .config import DeviceConfig
from .devices import SW_RLY01


ENERGY_CODE = "00320200"
POWER_CODE = "00320201"
CURRENT_CODE = "00320202"
VOLTAGE_CODE = "00320203"
RSSI_CODE = "00310100"
SNR_CODE = "00310101"
RELAY_STATE_CODE = "00250000"


@dataclass(frozen=True)
class Command:
    """One serialized command awaiting its device-specific acknowledgement."""

    kind: str
    payload: str
    desired_state: bool | None = None
    channel: int | None = None


@dataclass
class DeviceState:
    """State shared by every ELTEX device profile.

    This intentionally contains only transport, availability, diagnostics and
    command-bookkeeping state. Device measurements and controls belong to the
    concrete device model below.
    """

    config: DeviceConfig
    rssi_dbm: float | None = None
    snr_db: float | None = None
    last_report_monotonic: float | None = None
    last_report_timestamp: float | None = None
    available: bool = False
    messages_received: int = 0
    reports_received: int = 0
    raw_messages_published: int = 0
    parse_errors: int = 0
    commands_sent: int = 0
    command_successes: int = 0
    command_failures: int = 0
    command_timeouts: int = 0
    command_queue: deque[Command] = field(default_factory=deque)
    command_inflight: Command | None = None
    command_deadline: float | None = None
    command_quarantine_until: float = 0.0
    report_interval_applied: bool = False
    next_relay_poll: float = 0.0

    def mark_message(self, *, report: bool, now_monotonic: float, now: float) -> None:
        """Record a native MQTT message and refresh report availability."""
        self.messages_received += 1
        if report:
            self.reports_received += 1
            self.last_report_monotonic = now_monotonic
            self.last_report_timestamp = now

    @property
    def relay_fields(self) -> tuple[str, ...]:
        """Normalized relay fields owned by this device."""
        return ()

    def clear_reported_state(self) -> None:
        """Forget values that must be learnt again from native reports."""
        return None

    def field_value(self, field: str) -> float | bool | None:
        """Return a normalized MQTT state value, or raise for an unknown field."""
        common = {
            "rssi": self.rssi_dbm,
            "snr": self.snr_db,
        }
        try:
            return common[field]
        except KeyError as error:
            raise KeyError(field) from error

    def is_switch_field(self, field: str) -> bool:
        """Whether a normalized field is represented as ON/OFF."""
        return False

    def telemetry(self) -> dict[str, Any]:
        """Return state common to every device for the MQTT telemetry topic."""
        return {
            "node_id": self.config.node_id,
            "id": self.config.id,
            "type": self.config.type,
            "rssi_dbm": self.rssi_dbm,
            "snr_db": self.snr_db,
            "available": self.available,
            "last_report_timestamp": self.last_report_timestamp,
        }


@dataclass
class SwPlg01State(DeviceState):
    """Model of the metering SW-PLG01 smart plug."""

    energy_wh: float | None = None
    power_w: float | None = None
    current_a: float | None = None
    voltage_v: float | None = None
    relay_closed: bool | None = None
    led_on: bool | None = None
    update_interval_seconds: float | None = None
    last_voltage_monotonic: float | None = None

    @property
    def apparent_power_va(self) -> float | None:
        if self.voltage_v is None or self.current_a is None:
            return None
        return self.voltage_v * self.current_a

    @property
    def power_factor(self) -> float | None:
        apparent = self.apparent_power_va
        if apparent is None or apparent <= 0.01 or self.power_w is None:
            return None
        return self.power_w / apparent

    @property
    def energy_kwh(self) -> float | None:
        return None if self.energy_wh is None else self.energy_wh / 1000.0

    @property
    def relay_fields(self) -> tuple[str, ...]:
        return ("relay",)

    def clear_reported_state(self) -> None:
        self.relay_closed = None

    def field_value(self, field: str) -> float | bool | None:
        values: dict[str, float | bool | None] = {
            "energy_wh": self.energy_wh,
            "energy_kwh": self.energy_kwh,
            "power": self.power_w,
            "current": self.current_a,
            "voltage": self.voltage_v,
            "apparent_power": self.apparent_power_va,
            "power_factor": self.power_factor,
            "update_interval": (
                None
                if self.update_interval_seconds is None
                else self.update_interval_seconds * 1000.0
            ),
            "relay": self.relay_closed,
            "led": self.led_on,
        }
        if field in values:
            return values[field]
        return super().field_value(field)

    def is_switch_field(self, field: str) -> bool:
        return field in {"relay", "led"}

    def update_report(
        self,
        *args: int | str | bytes,
        now_monotonic: float,
        now: float | None = None,
    ) -> tuple[str, ...]:
        """Decode a PLG01 report and return normalized fields that changed.

        The two-argument form is retained for callers of the historic
        PLG01-only model. The three-argument form includes the native channel
        used by the manager's report router.
        """
        if len(args) == 2:
            channel = 0
            code, payload = args
        elif len(args) == 3:
            channel, code, payload = args
        else:  # pragma: no cover - programming error, retained for a clear API
            raise TypeError("update_report expects code, payload or channel, code, payload")
        if (
            not isinstance(channel, int)
            or not isinstance(code, str)
            or not isinstance(payload, bytes)
        ):
            raise TypeError("invalid update_report arguments")
        if channel != 0:
            return ()
        try:
            text = payload.decode("utf-8").strip()
        except UnicodeDecodeError:
            self.parse_errors += 1
            return ()

        if code == RELAY_STATE_CODE:
            if text not in {"0", "1"}:
                self.parse_errors += 1
                return ()
            self.relay_closed = text == "1"
            return ("relay",)

        try:
            value = float(text)
        except ValueError:
            # Preserve the legacy PLG01 behaviour: malformed, unknown reports
            # are counted when their native payload is not numeric.
            self.parse_errors += 1
            return ()
        if not math.isfinite(value):
            self.parse_errors += 1
            return ()

        if code == ENERGY_CODE:
            self.energy_wh = value
            return ("energy_wh", "energy_kwh")
        if code == POWER_CODE:
            self.power_w = value / 1000.0
            fields = ["power"]
            if self.apparent_power_va is not None:
                fields.append("apparent_power")
            if self.power_factor is not None:
                fields.append("power_factor")
            return tuple(fields)
        if code == CURRENT_CODE:
            self.current_a = value / 1000.0
            fields = ["current"]
            if self.apparent_power_va is not None:
                fields.append("apparent_power")
            if self.power_factor is not None:
                fields.append("power_factor")
            return tuple(fields)
        if code == VOLTAGE_CODE:
            previous = self.last_voltage_monotonic
            self.voltage_v = value / 1000.0
            fields = ["voltage"]
            if previous is not None:
                self.update_interval_seconds = now_monotonic - previous
                fields.append("update_interval")
            self.last_voltage_monotonic = now_monotonic
            if self.apparent_power_va is not None:
                fields.append("apparent_power")
            if self.power_factor is not None:
                fields.append("power_factor")
            return tuple(fields)
        if code == RSSI_CODE:
            self.rssi_dbm = value
            return ("rssi",)
        if code == SNR_CODE:
            self.snr_db = value
            return ("snr",)
        return ()

    def telemetry(self) -> dict[str, Any]:
        telemetry = super().telemetry()
        telemetry.update(
            {
                "energy_wh": self.energy_wh,
                "energy_kwh": self.energy_kwh,
                "power_w": self.power_w,
                "current_a": self.current_a,
                "voltage_v": self.voltage_v,
                "apparent_power_va": self.apparent_power_va,
                "power_factor": self.power_factor,
                "relay_closed": self.relay_closed,
                "led_on": self.led_on,
                "update_interval_ms": (
                    None
                    if self.update_interval_seconds is None
                    else self.update_interval_seconds * 1000.0
                ),
            }
        )
        return telemetry


@dataclass
class RelayChannelState:
    """Authoritative state of one SW-RLY01 physical output channel."""

    number: int
    actual_state: bool | None = None
    last_report_timestamp: float | None = None


@dataclass
class SwRly01State(DeviceState):
    """Model of the SW-RLY01 two-channel light relay.

    A channel is unknown until its own ``dev/report/.../00250000`` MQTT
    report arrives. Sending a command never mutates ``actual_state``.
    """

    channel_1: RelayChannelState = field(
        default_factory=lambda: RelayChannelState(number=1)
    )
    channel_2: RelayChannelState = field(
        default_factory=lambda: RelayChannelState(number=2)
    )

    @property
    def channels(self) -> tuple[RelayChannelState, RelayChannelState]:
        return (self.channel_1, self.channel_2)

    @property
    def relay_fields(self) -> tuple[str, ...]:
        return ("relay_1", "relay_2")

    def channel_state(self, native_channel: int) -> RelayChannelState | None:
        """Return a channel by its native zero-based MQTT channel number."""
        if native_channel == 0:
            return self.channel_1
        if native_channel == 1:
            return self.channel_2
        return None

    def clear_reported_state(self) -> None:
        for channel in self.channels:
            channel.actual_state = None
            channel.last_report_timestamp = None

    def field_value(self, field: str) -> float | bool | None:
        if field == "relay_1":
            return self.channel_1.actual_state
        if field == "relay_2":
            return self.channel_2.actual_state
        return super().field_value(field)

    def is_switch_field(self, field: str) -> bool:
        return field in self.relay_fields

    def update_report(
        self,
        channel: int,
        code: str,
        payload: bytes,
        *,
        now_monotonic: float,
        now: float | None = None,
    ) -> tuple[str, ...]:
        """Decode an SW-RLY01 report without applying PLG01 semantics."""
        if code == RELAY_STATE_CODE:
            state = self.channel_state(channel)
            if state is None:
                return ()
            try:
                text = payload.decode("utf-8").strip()
            except UnicodeDecodeError:
                self.parse_errors += 1
                return ()
            if text not in {"0", "1"}:
                self.parse_errors += 1
                return ()
            state.actual_state = text == "1"
            # The server supplies the same received-at timestamp it records for
            # the native report. A direct model caller gets a current timestamp.
            state.last_report_timestamp = time.time() if now is None else now
            return (f"relay_{state.number}",)

        # RSSI and SNR are documented only on native channel 0. Unknown codes
        # are deliberately ignored rather than being parsed as PLG01 readings.
        if channel != 0 or code not in {RSSI_CODE, SNR_CODE}:
            return ()
        try:
            value = float(payload.decode("utf-8").strip())
        except (UnicodeDecodeError, ValueError):
            self.parse_errors += 1
            return ()
        if not math.isfinite(value):
            self.parse_errors += 1
            return ()
        if code == RSSI_CODE:
            self.rssi_dbm = value
            return ("rssi",)
        self.snr_db = value
        return ("snr",)

    def telemetry(self) -> dict[str, Any]:
        telemetry = super().telemetry()
        telemetry["channels"] = [
            {
                "channel": channel.number,
                "actual_state": channel.actual_state,
                "last_report_timestamp": channel.last_report_timestamp,
            }
            for channel in self.channels
        ]
        return telemetry


# Compatibility name for integrations which import the original plug model.
PlugState = SwPlg01State


@dataclass
class RuntimeState:
    """Shared runtime state protected from the HTTP metrics thread."""

    devices: dict[str, DeviceState]
    lock: threading.RLock = field(default_factory=threading.RLock)
    started_timestamp: float = field(default_factory=time.time)
    mqtt_connected: bool = False
    mqtt_reconnects: int = 0
    mqtt_errors: int = 0

    @property
    def plugs(self) -> dict[str, SwPlg01State]:
        """Compatibility view containing only configured SW-PLG01 devices."""
        return {
            node_id: device
            for node_id, device in self.devices.items()
            if isinstance(device, SwPlg01State)
        }

    @classmethod
    def from_configs(cls, configs: tuple[DeviceConfig, ...]) -> "RuntimeState":
        devices: dict[str, DeviceState] = {}
        for config in configs:
            devices[config.node_id] = (
                SwRly01State(config)
                if config.type == SW_RLY01
                else SwPlg01State(config)
            )
        return cls(devices)
