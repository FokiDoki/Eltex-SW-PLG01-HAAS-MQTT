"""TOML configuration loading and validation."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


TOPIC_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class ConfigError(ValueError):
    """Raised when the manager configuration is invalid."""


@dataclass(frozen=True)
class HttpConfig:
    host: str = "127.0.0.1"
    port: int = 3500
    metrics_path: str = "/metrics"


@dataclass(frozen=True)
class MqttConfig:
    host: str = "127.0.0.1"
    port: int = 1883
    username: str = ""
    password: str = ""
    client_id: str = "eltex-sw-plg01-manager"
    keepalive: int = 30
    qos: int = 1
    base_topic: str = "eltex_sw_plg01"
    discovery_prefix: str = "homeassistant"


@dataclass(frozen=True)
class ManagerConfig:
    reconnect_delay_seconds: float = 2.0
    command_timeout_seconds: float = 5.0
    log_level: str = "INFO"


@dataclass(frozen=True)
class PlugConfig:
    node_id: str
    id: str
    default_name: str | None = None
    report_interval_ms: int = 1000
    relay_poll_interval_ms: int = 1000
    availability_timeout_ms: int = 5000

    @property
    def discovery_name(self) -> str:
        """Return the initial device name suggested to Home Assistant."""
        return self.default_name or f"ELTEX SW-PLG01 {self.id}"


@dataclass(frozen=True)
class Config:
    http: HttpConfig
    mqtt: MqttConfig
    manager: ManagerConfig
    plugs: tuple[PlugConfig, ...]


def _table(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{key}] must be a TOML table")
    return value


def _reject_unknown(table: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(f"unknown option(s) in {where}: {', '.join(unknown)}")


def _string(table: dict[str, Any], key: str, default: str) -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    return value


def _integer(table: dict[str, Any], key: str, default: int) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{key} must be an integer")
    return value


def _number(table: dict[str, Any], key: str, default: float) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{key} must be a number")
    return float(value)


def _port(value: int, key: str) -> int:
    if not 1 <= value <= 65535:
        raise ConfigError(f"{key} must be between 1 and 65535")
    return value


def _mqtt_topic(value: str, key: str) -> str:
    result = value.strip("/")
    if not result or "+" in result or "#" in result or "\x00" in result:
        raise ConfigError(f"{key} must be a non-empty MQTT topic without wildcards")
    return result


def load_config(path: str | Path) -> Config:
    """Load *path* and return a fully validated immutable configuration."""
    config_path = Path(path)
    try:
        with config_path.open("rb") as config_file:
            raw = tomllib.load(config_file)
    except OSError as error:
        raise ConfigError(f"cannot read {config_path}: {error}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"invalid TOML in {config_path}: {error}") from error

    _reject_unknown(raw, {"http", "mqtt", "manager", "plugs"}, "root")

    http_raw = _table(raw, "http")
    _reject_unknown(http_raw, {"host", "port", "metrics_path"}, "[http]")
    metrics_path = _string(http_raw, "metrics_path", "/metrics")
    if not metrics_path.startswith("/") or "?" in metrics_path or "#" in metrics_path:
        raise ConfigError("http.metrics_path must be an absolute URL path")
    http = HttpConfig(
        host=_string(http_raw, "host", "127.0.0.1"),
        port=_port(_integer(http_raw, "port", 3500), "http.port"),
        metrics_path=metrics_path,
    )

    mqtt_raw = _table(raw, "mqtt")
    _reject_unknown(
        mqtt_raw,
        {
            "host",
            "port",
            "username",
            "password",
            "password_env",
            "client_id",
            "keepalive",
            "qos",
            "base_topic",
            "discovery_prefix",
        },
        "[mqtt]",
    )
    password = _string(mqtt_raw, "password", "")
    password_env = _string(mqtt_raw, "password_env", "")
    if password and password_env:
        raise ConfigError("mqtt.password and mqtt.password_env are mutually exclusive")
    if password_env:
        try:
            password = os.environ[password_env]
        except KeyError as error:
            raise ConfigError(
                f"environment variable {password_env!r} configured by "
                "mqtt.password_env is not set"
            ) from error
    username = _string(mqtt_raw, "username", "")
    if password and not username:
        raise ConfigError("mqtt.username is required when a password is configured")
    keepalive = _integer(mqtt_raw, "keepalive", 30)
    if not 5 <= keepalive <= 65535:
        raise ConfigError("mqtt.keepalive must be between 5 and 65535 seconds")
    qos = _integer(mqtt_raw, "qos", 1)
    if qos not in (0, 1):
        raise ConfigError("mqtt.qos must be 0 or 1")
    client_id = _string(mqtt_raw, "client_id", "eltex-sw-plg01-manager")
    if not client_id or len(client_id.encode("utf-8")) > 65535:
        raise ConfigError("mqtt.client_id must be a non-empty MQTT string")
    mqtt = MqttConfig(
        host=_string(mqtt_raw, "host", "127.0.0.1"),
        port=_port(_integer(mqtt_raw, "port", 1883), "mqtt.port"),
        username=username,
        password=password,
        client_id=client_id,
        keepalive=keepalive,
        qos=qos,
        base_topic=_mqtt_topic(
            _string(mqtt_raw, "base_topic", "eltex_sw_plg01"),
            "mqtt.base_topic",
        ),
        discovery_prefix=_mqtt_topic(
            _string(mqtt_raw, "discovery_prefix", "homeassistant"),
            "mqtt.discovery_prefix",
        ),
    )

    manager_raw = _table(raw, "manager")
    _reject_unknown(
        manager_raw,
        {"reconnect_delay_seconds", "command_timeout_seconds", "log_level"},
        "[manager]",
    )
    reconnect_delay = _number(manager_raw, "reconnect_delay_seconds", 2.0)
    command_timeout = _number(manager_raw, "command_timeout_seconds", 5.0)
    if reconnect_delay <= 0:
        raise ConfigError("manager.reconnect_delay_seconds must be greater than zero")
    if command_timeout <= 0:
        raise ConfigError("manager.command_timeout_seconds must be greater than zero")
    log_level = _string(manager_raw, "log_level", "INFO").upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ConfigError("manager.log_level is invalid")
    manager = ManagerConfig(reconnect_delay, command_timeout, log_level)

    plugs_raw = raw.get("plugs", [])
    if not isinstance(plugs_raw, list):
        raise ConfigError("plugs must be an array of TOML tables")

    plugs: list[PlugConfig] = []
    node_ids: set[str] = set()
    plug_ids: set[str] = set()
    allowed_plug_keys = {
        "node_id",
        "id",
        "default_name",
        # Backward-compatible alias for configurations written before 0.1.4.
        "name",
        "report_interval_ms",
        "relay_poll_interval_ms",
        "availability_timeout_ms",
    }
    for index, plug_raw in enumerate(plugs_raw, 1):
        where = f"[[plugs]] #{index}"
        if not isinstance(plug_raw, dict):
            raise ConfigError(f"{where} must be a TOML table")
        _reject_unknown(plug_raw, allowed_plug_keys, where)
        for required in ("node_id", "id"):
            if required not in plug_raw:
                raise ConfigError(f"{where}.{required} is required")
        node_id = _string(plug_raw, "node_id", "")
        plug_id = _string(plug_raw, "id", "")
        if "default_name" in plug_raw and "name" in plug_raw:
            raise ConfigError(
                f"{where}.default_name and legacy "
                f"{where}.name are mutually exclusive"
            )
        default_name: str | None = None
        if "default_name" in plug_raw:
            default_name = _string(plug_raw, "default_name", "")
        elif "name" in plug_raw:
            default_name = _string(plug_raw, "name", "")
        if not node_id or any(char in node_id for char in "/+#\x00"):
            raise ConfigError(f"{where}.node_id contains invalid MQTT characters")
        if not TOPIC_ID_RE.fullmatch(plug_id):
            raise ConfigError(
                f"{where}.id must contain only ASCII letters, digits, '_' or '-'"
            )
        if default_name is not None and not default_name.strip():
            raise ConfigError(f"{where}.default_name must not be empty")
        if node_id in node_ids:
            raise ConfigError(f"duplicate plugs.node_id: {node_id}")
        if plug_id in plug_ids:
            raise ConfigError(f"duplicate plugs.id: {plug_id}")

        report_interval = _integer(plug_raw, "report_interval_ms", 1000)
        relay_poll_interval = _integer(plug_raw, "relay_poll_interval_ms", 1000)
        default_availability = max(5000, report_interval * 3)
        availability_timeout = _integer(
            plug_raw, "availability_timeout_ms", default_availability
        )
        if report_interval < 0:
            raise ConfigError(f"{where}.report_interval_ms must be zero or greater")
        if relay_poll_interval <= 0:
            raise ConfigError(
                f"{where}.relay_poll_interval_ms must be greater than zero"
            )
        if availability_timeout <= 0:
            raise ConfigError(
                f"{where}.availability_timeout_ms must be greater than zero"
            )
        plugs.append(
            PlugConfig(
                node_id=node_id,
                id=plug_id,
                default_name=default_name,
                report_interval_ms=report_interval,
                relay_poll_interval_ms=relay_poll_interval,
                availability_timeout_ms=availability_timeout,
            )
        )
        node_ids.add(node_id)
        plug_ids.add(plug_id)

    return Config(http=http, mqtt=mqtt, manager=manager, plugs=tuple(plugs))
