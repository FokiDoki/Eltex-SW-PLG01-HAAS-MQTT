"""Runtime state and ELTEX report decoding."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .config import PlugConfig


ENERGY_CODE = "00320200"
POWER_CODE = "00320201"
CURRENT_CODE = "00320202"
VOLTAGE_CODE = "00320203"
RSSI_CODE = "00310100"
SNR_CODE = "00310101"
RELAY_STATE_CODE = "00250000"


@dataclass(frozen=True)
class Command:
    """One serialized firmware command awaiting a generic execute result."""

    kind: str
    payload: str
    desired_state: bool | None = None


@dataclass
class PlugState:
    """Latest values and counters for one configured plug."""

    config: PlugConfig
    energy_wh: float | None = None
    power_w: float | None = None
    current_a: float | None = None
    voltage_v: float | None = None
    rssi_dbm: float | None = None
    snr_db: float | None = None
    relay_closed: bool | None = None
    led_on: bool | None = None
    update_interval_seconds: float | None = None
    last_voltage_monotonic: float | None = None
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

    def mark_message(self, *, report: bool, now_monotonic: float, now: float) -> None:
        self.messages_received += 1
        if report:
            self.reports_received += 1
            self.last_report_monotonic = now_monotonic
            self.last_report_timestamp = now

    def update_report(
        self, code: str, payload: bytes, *, now_monotonic: float
    ) -> tuple[str, ...]:
        """Decode a report and return the normalized fields that changed."""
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
        """Return the complete current state for the combined MQTT topic."""
        return {
            "node_id": self.config.node_id,
            "id": self.config.id,
            "energy_wh": self.energy_wh,
            "energy_kwh": self.energy_kwh,
            "power_w": self.power_w,
            "current_a": self.current_a,
            "voltage_v": self.voltage_v,
            "apparent_power_va": self.apparent_power_va,
            "power_factor": self.power_factor,
            "rssi_dbm": self.rssi_dbm,
            "snr_db": self.snr_db,
            "relay_closed": self.relay_closed,
            "led_on": self.led_on,
            "update_interval_ms": (
                None
                if self.update_interval_seconds is None
                else self.update_interval_seconds * 1000.0
            ),
            "available": self.available,
            "last_report_timestamp": self.last_report_timestamp,
        }


@dataclass
class RuntimeState:
    """Shared state protected from the HTTP metrics thread."""

    plugs: dict[str, PlugState]
    lock: threading.RLock = field(default_factory=threading.RLock)
    started_timestamp: float = field(default_factory=time.time)
    mqtt_connected: bool = False
    mqtt_reconnects: int = 0
    mqtt_errors: int = 0

    @classmethod
    def from_configs(cls, configs: tuple[PlugConfig, ...]) -> "RuntimeState":
        return cls({plug.node_id: PlugState(plug) for plug in configs})
