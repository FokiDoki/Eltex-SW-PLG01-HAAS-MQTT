"""Home Assistant MQTT device discovery payload generation."""

from __future__ import annotations

import json

from . import __version__
from .config import MqttConfig, PlugConfig


def discovery_topic(mqtt: MqttConfig, plug: PlugConfig) -> str:
    """Return the retained device-discovery topic for *plug*."""
    return f"{mqtt.discovery_prefix}/device/{plug.id}/config"


def discovery_payload(mqtt: MqttConfig, plug: PlugConfig) -> str:
    """Build one Home Assistant device discovery document for all entities."""
    base = f"{mqtt.base_topic}/{plug.id}"
    unique_prefix = f"eltex_sw_plg01_{plug.node_id}"

    def sensor(
        key: str,
        name: str,
        *,
        device_class: str | None = None,
        state_class: str | None = None,
        unit: str | None = None,
        diagnostic: bool = False,
        precision: int | None = None,
    ) -> dict[str, object]:
        component: dict[str, object] = {
            "platform": "sensor",
            "name": name,
            "unique_id": f"{unique_prefix}_{key}",
            "default_entity_id": f"sensor.{plug.id}_{key}",
            "state_topic": f"{base}/state/{key}",
            # Preserve every source sample in Home Assistant's event stream,
            # including samples whose value is unchanged.
            "force_update": True,
        }
        if device_class is not None:
            component["device_class"] = device_class
        if state_class is not None:
            component["state_class"] = state_class
        if unit is not None:
            component["unit_of_measurement"] = unit
        if diagnostic:
            component["entity_category"] = "diagnostic"
        if precision is not None:
            component["suggested_display_precision"] = precision
        return component

    def switch(
        key: str,
        name: str,
        *,
        entity_id_suffix: str | None = None,
    ) -> dict[str, object]:
        return {
            "platform": "switch",
            "name": name,
            "unique_id": f"{unique_prefix}_{key}",
            "default_entity_id": (
                f"switch.{plug.id}_{entity_id_suffix or key}"
            ),
            "command_topic": f"{base}/{key}/set",
            "state_topic": f"{base}/state/{key}",
            "payload_on": "ON",
            "payload_off": "OFF",
            "state_on": "ON",
            "state_off": "OFF",
            "optimistic": False,
        }

    components = {
        "relay": switch("relay", "Relay"),
        "led": switch("led", "Relay LED", entity_id_suffix="relay_led"),
        "energy_wh": sensor(
            "energy_wh",
            "Energy",
            device_class="energy",
            state_class="total_increasing",
            unit="Wh",
            precision=3,
        ),
        "power": sensor(
            "power",
            "Active power",
            device_class="power",
            state_class="measurement",
            unit="W",
            precision=3,
        ),
        "current": sensor(
            "current",
            "Current",
            device_class="current",
            state_class="measurement",
            unit="A",
            precision=3,
        ),
        "voltage": sensor(
            "voltage",
            "Voltage",
            device_class="voltage",
            state_class="measurement",
            unit="V",
            precision=3,
        ),
        "apparent_power": sensor(
            "apparent_power",
            "Apparent power",
            device_class="apparent_power",
            state_class="measurement",
            unit="VA",
            precision=3,
        ),
        "power_factor": sensor(
            "power_factor",
            "Power factor",
            device_class="power_factor",
            state_class="measurement",
            precision=3,
        ),
        "rssi": sensor(
            "rssi",
            "RSSI",
            device_class="signal_strength",
            state_class="measurement",
            unit="dBm",
            diagnostic=True,
            precision=0,
        ),
        "snr": sensor(
            "snr",
            "SNR",
            device_class="signal_strength",
            state_class="measurement",
            unit="dB",
            diagnostic=True,
            precision=0,
        ),
        "update_interval": sensor(
            "update_interval",
            "Update interval",
            device_class="duration",
            state_class="measurement",
            unit="ms",
            diagnostic=True,
            precision=0,
        ),
    }
    payload = {
        "device": {
            "identifiers": [f"eltex_sw_plg01_{plug.node_id}"],
            "name": plug.discovery_name,
            "manufacturer": "ELTEX",
            "model": "SW-PLG01",
            "serial_number": plug.node_id,
        },
        "origin": {
            "name": "eltex_sw_plg01_manager",
            "sw_version": __version__,
        },
        "availability": [
            {"topic": f"{mqtt.base_topic}/manager/status"},
            {"topic": f"{base}/availability"},
        ],
        "availability_mode": "all",
        "payload_available": "online",
        "payload_not_available": "offline",
        "components": components,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
