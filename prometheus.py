"""Prometheus collector for the manager's current runtime state."""

from __future__ import annotations

import os
from collections.abc import Iterable

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

from . import __version__
from .model import DeviceState, PlugState, RuntimeState, SwPlg01State, SwRly01State

MetricFamily = GaugeMetricFamily | CounterMetricFamily


def _resident_memory_bytes() -> int | None:
    try:
        with open("/proc/self/statm", encoding="ascii") as statm:
            fields = statm.read().split()
        return int(fields[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def _plug_family(
    family_type: type[GaugeMetricFamily | CounterMetricFamily],
    name: str,
    documentation: str,
    plugs: tuple[PlugState, ...],
    attribute: str,
) -> MetricFamily:
    family = family_type(name, documentation, labels=["plug_id"])
    for plug in plugs:
        value = getattr(plug, attribute)
        if value is not None:
            family.add_metric([plug.config.id], value)
    return family


def _device_family(
    family_type: type[GaugeMetricFamily | CounterMetricFamily],
    name: str,
    documentation: str,
    devices: tuple[DeviceState, ...],
    attribute: str,
) -> MetricFamily:
    family = family_type(
        name,
        documentation,
        labels=["device_id", "device_type"],
    )
    for device in devices:
        value = getattr(device, attribute, None)
        if value is not None:
            family.add_metric([device.config.id, device.config.type], value)
    return family


class ManagerCollector:
    """Collect an internally consistent snapshot from :class:`RuntimeState`."""

    def __init__(self, state: RuntimeState) -> None:
        self.state = state

    def collect(self) -> Iterable[MetricFamily]:
        with self.state.lock:
            devices = tuple(self.state.devices.values())
            # The old names are retained only for SW-PLG01 to avoid assigning
            # SW-RLY01 data to misleading historical metric families.
            plugs = tuple(device for device in devices if isinstance(device, SwPlg01State))
            families: list[MetricFamily] = []

            info = GaugeMetricFamily(
                "eltex_device_manager_info",
                "Static information about the ELTEX device manager.",
                labels=["version"],
            )
            info.add_metric([__version__], 1)
            families.append(info)
            families.extend(
                (
                    GaugeMetricFamily(
                        "eltex_device_manager_mqtt_connected",
                        "Whether the manager is connected to the MQTT broker.",
                        value=int(self.state.mqtt_connected),
                    ),
                    CounterMetricFamily(
                        "eltex_device_manager_mqtt_reconnects_total",
                        "Number of successful MQTT connections after the initial one.",
                        value=self.state.mqtt_reconnects,
                    ),
                    CounterMetricFamily(
                        "eltex_device_manager_mqtt_errors_total",
                        "Number of MQTT connection or protocol errors.",
                        value=self.state.mqtt_errors,
                    ),
                    GaugeMetricFamily(
                        "eltex_device_manager_start_time_seconds",
                        "Unix timestamp at which the manager process started.",
                        value=self.state.started_timestamp,
                    ),
                )
            )
            rss = _resident_memory_bytes()
            if rss is not None:
                families.append(
                    GaugeMetricFamily(
                        "eltex_device_manager_resident_memory_bytes",
                        "Resident memory size of the manager process.",
                        value=rss,
                    )
                )

            device_info = GaugeMetricFamily(
                "eltex_device_info",
                "Static configured information about an ELTEX device.",
                labels=["node_id", "device_id", "device_type"],
            )
            online = GaugeMetricFamily(
                "eltex_device_online",
                "Whether a report was recently received from the device.",
                labels=["device_id", "device_type"],
            )
            for device in devices:
                labels = [
                    device.config.node_id,
                    device.config.id,
                    device.config.type,
                ]
                device_info.add_metric(labels, 1)
                online.add_metric(labels[1:], int(device.available))
            families.extend((device_info, online))

            generic_measurements = (
                (
                    "eltex_device_energy_watt_hours_total",
                    "Accumulated active energy reported by the device in watt-hours.",
                    CounterMetricFamily,
                    "energy_wh",
                ),
                (
                    "eltex_device_energy_kilowatt_hours_total",
                    "Accumulated active energy reported by the device in kilowatt-hours.",
                    CounterMetricFamily,
                    "energy_kwh",
                ),
                (
                    "eltex_device_power_watts",
                    "Current active power in watts.",
                    GaugeMetricFamily,
                    "power_w",
                ),
                (
                    "eltex_device_current_amperes",
                    "RMS current in amperes.",
                    GaugeMetricFamily,
                    "current_a",
                ),
                (
                    "eltex_device_voltage_volts",
                    "RMS voltage in volts.",
                    GaugeMetricFamily,
                    "voltage_v",
                ),
                (
                    "eltex_device_apparent_power_volt_amperes",
                    "Calculated apparent power in volt-amperes.",
                    GaugeMetricFamily,
                    "apparent_power_va",
                ),
                (
                    "eltex_device_power_factor_ratio",
                    "Calculated active-to-apparent power ratio.",
                    GaugeMetricFamily,
                    "power_factor",
                ),
                (
                    "eltex_device_rssi_dbm",
                    "Wi-Fi received signal strength in dBm.",
                    GaugeMetricFamily,
                    "rssi_dbm",
                ),
                (
                    "eltex_device_snr_db",
                    "Wi-Fi signal-to-noise ratio in dB.",
                    GaugeMetricFamily,
                    "snr_db",
                ),
                (
                    "eltex_device_update_interval_seconds",
                    "Observed interval between voltage reports in seconds.",
                    GaugeMetricFamily,
                    "update_interval_seconds",
                ),
                (
                    "eltex_device_last_report_timestamp_seconds",
                    "Unix timestamp of the most recently received device report.",
                    GaugeMetricFamily,
                    "last_report_timestamp",
                ),
                (
                    "eltex_device_led_on",
                    "Whether a device LED is on according to its last confirmed command.",
                    GaugeMetricFamily,
                    "led_on",
                ),
            )
            for name, documentation, family_type, attribute in generic_measurements:
                families.append(
                    _device_family(
                        family_type,
                        name,
                        documentation,
                        devices,
                        attribute,
                    )
                )

            relays = GaugeMetricFamily(
                "eltex_device_relay_closed",
                "Whether a physical relay channel is closed.",
                labels=["device_id", "device_type", "channel"],
            )
            for device in devices:
                if isinstance(device, SwPlg01State):
                    states = ((1, device.relay_closed),)
                elif isinstance(device, SwRly01State):
                    states = tuple(
                        (channel.number, channel.actual_state)
                        for channel in device.channels
                    )
                else:  # pragma: no cover - all supported profiles have a model
                    states = ()
                for channel, value in states:
                    if value is not None:
                        relays.add_metric(
                            [
                                device.config.id,
                                device.config.type,
                                str(channel),
                            ],
                            value,
                        )
            families.append(relays)

            generic_counters = (
                ("messages_received", "messages_received_total", "device messages received"),
                ("reports_received", "reports_received_total", "device reports received"),
                (
                    "raw_messages_published",
                    "raw_messages_published_total",
                    "raw device messages republished",
                ),
                ("parse_errors", "parse_errors_total", "known reports rejected while parsing"),
                ("commands_sent", "commands_sent_total", "firmware commands sent"),
                (
                    "command_successes",
                    "command_successes_total",
                    "firmware commands confirmed successfully",
                ),
                (
                    "command_failures",
                    "command_failures_total",
                    "firmware commands rejected or lost",
                ),
                (
                    "command_timeouts",
                    "command_timeouts_total",
                    "firmware commands that timed out",
                ),
            )
            for attribute, suffix, description in generic_counters:
                families.append(
                    _device_family(
                        CounterMetricFamily,
                        f"eltex_device_{suffix}",
                        f"Number of {description}.",
                        devices,
                        attribute,
                    )
                )

            info = GaugeMetricFamily(
                "eltex_sw_plg01_manager_info",
                "Static information about the ELTEX SW-PLG01 manager.",
                labels=["version"],
            )
            info.add_metric([__version__], 1)
            families.append(info)

            families.append(
                GaugeMetricFamily(
                    "eltex_sw_plg01_manager_mqtt_connected",
                    "Whether the manager is connected to the MQTT broker.",
                    value=int(self.state.mqtt_connected),
                )
            )
            families.append(
                CounterMetricFamily(
                    "eltex_sw_plg01_manager_mqtt_reconnects_total",
                    "Number of successful MQTT connections after the initial one.",
                    value=self.state.mqtt_reconnects,
                )
            )
            families.append(
                CounterMetricFamily(
                    "eltex_sw_plg01_manager_mqtt_errors_total",
                    "Number of MQTT connection or protocol errors.",
                    value=self.state.mqtt_errors,
                )
            )
            families.append(
                GaugeMetricFamily(
                    "eltex_sw_plg01_manager_start_time_seconds",
                    "Unix timestamp at which the manager process started.",
                    value=self.state.started_timestamp,
                )
            )
            rss = _resident_memory_bytes()
            if rss is not None:
                families.append(
                    GaugeMetricFamily(
                        "eltex_sw_plg01_manager_resident_memory_bytes",
                        "Resident memory size of the manager process.",
                        value=rss,
                    )
                )

            plug_info = GaugeMetricFamily(
                "eltex_sw_plg01_info",
                "Static configured information about an ELTEX SW-PLG01 plug.",
                labels=["node_id", "plug_id"],
            )
            online = GaugeMetricFamily(
                "eltex_sw_plg01_online",
                "Whether a report was recently received from the plug.",
                labels=["plug_id"],
            )
            for plug in plugs:
                plug_info.add_metric(
                    [plug.config.node_id, plug.config.id],
                    1,
                )
                online.add_metric([plug.config.id], int(plug.available))
            families.extend((plug_info, online))

            measurements = (
                (
                    "eltex_sw_plg01_energy_watt_hours_total",
                    "Accumulated active energy reported by the plug in watt-hours.",
                    CounterMetricFamily,
                    "energy_wh",
                ),
                (
                    "eltex_sw_plg01_energy_kilowatt_hours_total",
                    "Accumulated active energy reported by the plug in kilowatt-hours.",
                    CounterMetricFamily,
                    "energy_kwh",
                ),
                (
                    "eltex_sw_plg01_power_watts",
                    "Current active power in watts.",
                    GaugeMetricFamily,
                    "power_w",
                ),
                (
                    "eltex_sw_plg01_current_amperes",
                    "RMS current in amperes.",
                    GaugeMetricFamily,
                    "current_a",
                ),
                (
                    "eltex_sw_plg01_voltage_volts",
                    "RMS voltage in volts.",
                    GaugeMetricFamily,
                    "voltage_v",
                ),
                (
                    "eltex_sw_plg01_apparent_power_volt_amperes",
                    "Calculated apparent power in volt-amperes.",
                    GaugeMetricFamily,
                    "apparent_power_va",
                ),
                (
                    "eltex_sw_plg01_power_factor_ratio",
                    "Calculated active-to-apparent power ratio.",
                    GaugeMetricFamily,
                    "power_factor",
                ),
                (
                    "eltex_sw_plg01_rssi_dbm",
                    "Wi-Fi received signal strength in dBm.",
                    GaugeMetricFamily,
                    "rssi_dbm",
                ),
                (
                    "eltex_sw_plg01_snr_db",
                    "Wi-Fi signal-to-noise ratio in dB.",
                    GaugeMetricFamily,
                    "snr_db",
                ),
                (
                    "eltex_sw_plg01_update_interval_seconds",
                    "Observed interval between voltage reports in seconds.",
                    GaugeMetricFamily,
                    "update_interval_seconds",
                ),
                (
                    "eltex_sw_plg01_last_report_timestamp_seconds",
                    "Unix timestamp of the most recently received device report.",
                    GaugeMetricFamily,
                    "last_report_timestamp",
                ),
            )
            for name, documentation, family_type, attribute in measurements:
                families.append(
                    _plug_family(
                        family_type,
                        name,
                        documentation,
                        plugs,
                        attribute,
                    )
                )

            families.append(
                _plug_family(
                    GaugeMetricFamily,
                    "eltex_sw_plg01_relay_closed",
                    "Whether the physical relay contacts are closed.",
                    plugs,
                    "relay_closed",
                )
            )
            families.append(
                _plug_family(
                    GaugeMetricFamily,
                    "eltex_sw_plg01_led_on",
                    "Whether the LED is on according to the last confirmed command.",
                    plugs,
                    "led_on",
                )
            )

            counters = (
                (
                    "messages_received",
                    "messages_received_total",
                    "device messages received",
                ),
                (
                    "reports_received",
                    "reports_received_total",
                    "device reports received",
                ),
                (
                    "raw_messages_published",
                    "raw_messages_published_total",
                    "raw device messages republished",
                ),
                (
                    "parse_errors",
                    "parse_errors_total",
                    "known reports rejected while parsing",
                ),
                ("commands_sent", "commands_sent_total", "firmware commands sent"),
                (
                    "command_successes",
                    "command_successes_total",
                    "firmware commands confirmed successfully",
                ),
                (
                    "command_failures",
                    "command_failures_total",
                    "firmware commands rejected or lost",
                ),
                (
                    "command_timeouts",
                    "command_timeouts_total",
                    "firmware commands that timed out",
                ),
            )
            for attribute, suffix, description in counters:
                families.append(
                    _plug_family(
                        CounterMetricFamily,
                        f"eltex_sw_plg01_{suffix}",
                        f"Number of {description}.",
                        plugs,
                        attribute,
                    )
                )

        yield from families


def build_registry(state: RuntimeState) -> CollectorRegistry:
    """Create an isolated registry containing only manager metrics."""
    registry = CollectorRegistry()
    registry.register(ManagerCollector(state))
    return registry


def render_metrics(state: RuntimeState) -> bytes:
    """Render metrics with the official Prometheus exposition implementation."""
    return generate_latest(build_registry(state))
