#!/usr/bin/env python3
"""Interactive registration and configuration for supported ELTEX devices."""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


def _ensure_project_venv() -> None:
    """Re-execute the CLI with the Python from the adjacent project venv."""
    if __name__ != "__main__":
        return

    script_path = Path(__file__).resolve()
    venv_dir = script_path.parent / ".venv"
    venv_python = venv_dir / "bin" / "python3"
    if not venv_python.is_file() or not os.access(venv_python, os.X_OK):
        return
    if Path(sys.prefix).resolve() == venv_dir.resolve():
        return

    os.execv(
        str(venv_python),
        [str(venv_python), str(script_path), *sys.argv[1:]],
    )


_ensure_project_venv()

# These imports must happen after the CLI has switched to the project venv.
import tomlkit  # noqa: E402
from rich.console import Console as RichConsole  # noqa: E402
from rich.prompt import Confirm, Prompt  # noqa: E402
from rich.text import Text  # noqa: E402
from tomlkit.items import AoT  # noqa: E402
from tomlkit.toml_document import TOMLDocument  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = Path("/etc/eltex-device-manager/config.toml")
DEFAULT_REGISTRAR = SCRIPT_DIR / "tools" / "plgreg.py"
SERVICE_NAME = "eltex-device-manager.service"
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
DEVICE_TYPES = ("sw-plg01", "sw-rly01")


class WorkflowError(RuntimeError):
    """A user-facing workflow failure."""


class UserCancelled(Exception):
    """The user cancelled the current operation."""


class Console:
    """Project-specific wording on top of Rich's console and prompt API."""

    BOLD = "bold"
    DIM = "dim"
    RED = "red"
    GREEN = "green"
    YELLOW = "yellow"
    BLUE = "blue"
    CYAN = "cyan"

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        options = {
            "color_system": "auto" if enabled else None,
            "force_terminal": enabled,
            "no_color": not enabled,
            "highlight": False,
        }
        self.console = RichConsole(**options)
        self.error_console = RichConsole(stderr=True, **options)

    def style(self, text: str, *codes: str) -> str:
        if not self.enabled:
            return text
        with self.console.capture() as capture:
            self.console.print(Text(text, style=" ".join(codes)), end="")
        return capture.get()

    def title(self, text: str) -> None:
        self.console.print()
        self.console.rule(Text(text, style="bold cyan"), style="cyan")

    def section(self, text: str) -> None:
        self.console.print()
        self.console.print(f"▶ {text}", style="bold blue")

    def info(self, text: str) -> None:
        self.console.print(Text(f"ℹ {text}", style="cyan"))

    def success(self, text: str) -> None:
        self.console.print(Text(f"✓ {text}", style="green"))

    def warning(self, text: str) -> None:
        self.console.print(Text(f"⚠ {text}", style="yellow"))

    def error(self, text: str) -> None:
        self.error_console.print(Text(f"✗ {text}", style="red"))

    def muted(self, text: str) -> None:
        self.console.print(Text(text, style="dim"))

    def rule(self, text: str, *, style: str = "yellow") -> None:
        self.console.rule(Text(text, style=f"bold {style}"), style=style)

    def prompt(
        self,
        label: str,
        *,
        default: str | None = None,
        optional: bool = False,
        validator: Callable[[str], str] | None = None,
    ) -> str:
        while True:
            try:
                prompt_label = (
                    f"{label} (optional)" if optional and default is None else label
                )
                value = Prompt.ask(
                    prompt_label,
                    default=default
                    if default is not None
                    else ("" if optional else None),
                    show_default=default is not None,
                    console=self.console,
                ).strip()
            except EOFError as error:
                raise UserCancelled from error
            if not value:
                if default is not None:
                    value = default
                elif optional:
                    return ""
                else:
                    self.error("A value is required.")
                    continue
            if validator is not None:
                try:
                    value = validator(value)
                except ValueError as error:
                    self.error(str(error))
                    continue
            return value

    def secret(
        self,
        label: str,
        *,
        default: str | None = None,
        optional: bool = True,
    ) -> str:
        while True:
            try:
                prompt_label = label
                if default is not None:
                    prompt_label += " [press Enter to use the configured value]"
                elif optional:
                    prompt_label += " (optional)"
                value = Prompt.ask(
                    prompt_label,
                    password=True,
                    default="",
                    show_default=False,
                    console=self.console,
                )
            except EOFError as error:
                raise UserCancelled from error
            if value:
                return value
            if default is not None:
                return default
            if optional:
                return ""
            self.error("A value is required.")

    def confirm(self, question: str, *, default: bool) -> bool:
        try:
            return Confirm.ask(question, default=default, console=self.console)
        except EOFError as error:
            raise UserCancelled from error

    def choose(self, question: str, choices: list[str]) -> int:
        self.console.print()
        self.console.print(Text(question, style="bold"))
        for index, choice in enumerate(choices, 1):
            row = Text("  ")
            row.append(str(index), style="cyan")
            row.append(f". {choice}")
            self.console.print(row)
        while True:
            value = self.prompt("Select an option")
            if value.isdigit() and 1 <= int(value) <= len(choices):
                return int(value) - 1
            self.error(f"Enter a number from 1 to {len(choices)}.")


UI = Console(enabled=True)


@dataclass(frozen=True)
class Gateway:
    address: str
    interface: str = ""
    metric: int = 0


@dataclass(frozen=True)
class DeviceEntry:
    node_id: str
    id: str
    default_name: str | None = None
    type: str = "sw-plg01"


@dataclass(frozen=True)
class RegistrarSettings:
    home_ssid: str
    home_password: str
    mqtt_broker: str
    mqtt_login: str
    mqtt_password: str
    device_host: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Interactively register an ELTEX device and update the manager"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"manager TOML path (default: {DEFAULT_CONFIG})",
    )
    parser.add_argument(
        "--registrar",
        type=Path,
        default=DEFAULT_REGISTRAR,
        help=f"plgreg.py path (default: {DEFAULT_REGISTRAR})",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI colors",
    )
    return parser.parse_args()


def validate_node_id(value: str) -> str:
    if any(character in value for character in "/+#\x00"):
        raise ValueError("Node ID must not contain '/', '+', '#', or NUL.")
    return value


def validate_device_id(value: str) -> str:
    if not DEVICE_ID_RE.fullmatch(value):
        raise ValueError("ID may contain only ASCII letters, digits, '_' and '-'.")
    return value


def default_device_id(node_id: str) -> str:
    return f"eltex_{node_id[:4]}"


def validate_ipv4(value: str) -> str:
    try:
        address = ipaddress.ip_address(value)
    except ValueError as error:
        raise ValueError("Enter a valid IPv4 address.") from error
    if address.version != 4:
        raise ValueError("The device setup endpoint requires an IPv4 address.")
    return str(address)


def validate_mqtt_broker(value: str) -> str:
    if any(character.isspace() for character in value):
        raise ValueError("MQTT broker must not contain whitespace.")
    host = ""
    port_text = ""
    if value.startswith("["):
        closing = value.find("]")
        if closing > 0 and value[closing + 1 :].startswith(":"):
            host = value[1:closing]
            port_text = value[closing + 2 :]
    else:
        host, separator, port_text = value.rpartition(":")
        if not separator:
            host = ""
    if not host or not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise ValueError("Use MQTT broker format host:port.")
    return value


def parse_ip_route_output(output: str) -> list[Gateway]:
    gateways: list[Gateway] = []
    for line in output.splitlines():
        fields = line.split()
        if not fields or fields[0] != "default" or "via" not in fields:
            continue
        try:
            address = fields[fields.index("via") + 1]
            validate_ipv4(address)
        except (ValueError, IndexError):
            continue
        interface = ""
        if "dev" in fields:
            try:
                interface = fields[fields.index("dev") + 1]
            except IndexError:
                pass
        metric = 0
        if "metric" in fields:
            try:
                metric = int(fields[fields.index("metric") + 1])
            except (ValueError, IndexError):
                pass
        gateways.append(Gateway(address, interface, metric))
    return gateways


def parse_proc_net_route(output: str) -> list[Gateway]:
    gateways: list[Gateway] = []
    for line in output.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 8 or fields[1] != "00000000":
            continue
        try:
            flags = int(fields[3], 16)
            if not flags & 0x1 or fields[2] == "00000000":
                continue
            address = socket.inet_ntoa(struct.pack("<I", int(fields[2], 16)))
            gateways.append(Gateway(address, fields[0], int(fields[6])))
        except (OSError, ValueError, struct.error):
            continue
    return gateways


def discover_default_gateways() -> list[Gateway]:
    gateways: list[Gateway] = []
    ip_command = shutil.which("ip")
    if ip_command is not None:
        result = subprocess.run(
            [ip_command, "-4", "route", "show", "default"],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            gateways.extend(parse_ip_route_output(result.stdout))

    route_file = Path("/proc/net/route")
    if not gateways and route_file.is_file():
        try:
            gateways.extend(
                parse_proc_net_route(route_file.read_text(encoding="ascii"))
            )
        except OSError:
            pass

    route_command = shutil.which("route")
    if not gateways and route_command is not None and sys.platform == "darwin":
        result = subprocess.run(
            [route_command, "-n", "get", "default"],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            match = re.search(r"(?m)^\s*gateway:\s*(\S+)", result.stdout)
            interface = re.search(r"(?m)^\s*interface:\s*(\S+)", result.stdout)
            if match is not None:
                try:
                    address = validate_ipv4(match.group(1))
                except ValueError:
                    pass
                else:
                    gateways.append(
                        Gateway(
                            address,
                            "" if interface is None else interface.group(1),
                        )
                    )

    unique: dict[str, Gateway] = {}
    for gateway in sorted(gateways, key=lambda item: item.metric):
        unique.setdefault(gateway.address, gateway)
    return list(unique.values())


def choose_device_gateway() -> str:
    gateways = discover_default_gateways()
    default: str | None = None
    if len(gateways) == 1:
        gateway = gateways[0]
        detail = f" on interface {gateway.interface}" if gateway.interface else ""
        UI.success(f"Detected default gateway {gateway.address}{detail}.")
        default = gateway.address
    elif gateways:
        choices = [
            f"{gateway.address}"
            + (f" via {gateway.interface}" if gateway.interface else "")
            for gateway in gateways
        ]
        default = gateways[
            UI.choose("Multiple default gateways were detected:", choices)
        ].address
    else:
        UI.warning("The default gateway could not be detected automatically.")
    return UI.prompt(
        "Device IP address (current default gateway)",
        default=default,
        validator=validate_ipv4,
    )


def parse_config(text: str) -> TOMLDocument:
    try:
        raw = tomlkit.parse(text)
    except (tomlkit.exceptions.ParseError, tomlkit.exceptions.TOMLKitError) as error:
        raise WorkflowError(f"Invalid manager TOML: {error}") from error
    if "devices" in raw and "plugs" in raw:
        raise WorkflowError("The manager cannot contain both 'devices' and legacy 'plugs'.")
    table_name = "plugs" if "plugs" in raw else "devices"
    devices = raw.get(table_name, [])
    if not isinstance(devices, (list, AoT)):
        raise WorkflowError(f"The manager '{table_name}' value must be an array of tables.")
    return raw


def device_entries(raw: Mapping[str, object]) -> list[DeviceEntry]:
    entries: list[DeviceEntry] = []
    if "devices" in raw and "plugs" in raw:
        raise WorkflowError("The manager cannot contain both 'devices' and legacy 'plugs'.")
    table_name = "plugs" if "plugs" in raw else "devices"
    devices = raw.get(table_name, [])
    if not isinstance(devices, (list, AoT)):
        raise WorkflowError(f"The manager '{table_name}' value must be an array of tables.")
    for index, device in enumerate(devices, 1):
        if not isinstance(device, Mapping):
            raise WorkflowError(f"Device entry #{index} is not a TOML table.")
        node_id = device.get("node_id")
        device_id = device.get("id")
        default_name = device.get("default_name", device.get("name"))
        device_type = "sw-plg01" if table_name == "plugs" else device.get("type")
        if not isinstance(node_id, str) or not isinstance(device_id, str):
            raise WorkflowError(
                f"Device entry #{index} does not contain string node_id and id."
            )
        if default_name is not None and not isinstance(default_name, str):
            raise WorkflowError(f"Device entry #{index} has an invalid name.")
        if device_type not in {"sw-plg01", "sw-rly01"}:
            raise WorkflowError(f"Device entry #{index} has an invalid type.")
        entries.append(DeviceEntry(node_id, device_id, default_name, device_type))
    return entries


def migrate_legacy_plugs(document: TOMLDocument) -> AoT:
    """Convert legacy ``[[plugs]]`` entries to typed ``[[devices]]`` entries."""
    plugs = document.get("plugs")
    if not isinstance(plugs, AoT):
        raise WorkflowError("The manager 'plugs' value is not an array of tables.")
    devices = tomlkit.aot()
    for plug in plugs:
        if not isinstance(plug, Mapping):
            raise WorkflowError("A legacy plug entry is not a TOML table.")
        entry = tomlkit.table()
        entry.add("type", "sw-plg01")
        for key, value in plug.items():
            entry.add(key, value)
        devices.append(entry)
    del document["plugs"]
    document.add("devices", devices)
    return devices


def append_device(text: str, device: DeviceEntry) -> str:
    document = parse_config(text)
    if "devices" in document and "plugs" in document:
        raise WorkflowError("The manager cannot contain both 'devices' and legacy 'plugs'.")
    if "plugs" in document and device.type != "sw-plg01":
        devices = migrate_legacy_plugs(document)
        table_name = "devices"
    else:
        table_name = "plugs" if "plugs" in document else "devices"
        devices = document.get(table_name)
    if devices is None:
        devices = tomlkit.aot()
        document.add(table_name, devices)
    if not isinstance(devices, AoT):
        raise WorkflowError(f"The manager '{table_name}' value is not an array of tables.")
    entry = tomlkit.table()
    if table_name == "devices":
        entry.add("type", device.type)
    entry.add("node_id", device.node_id)
    entry.add("id", device.id)
    if device.default_name:
        entry.add("default_name", device.default_name)
    devices.append(entry)
    return tomlkit.dumps(document)


def remove_device(text: str, index: int) -> str:
    document = parse_config(text)
    if "devices" in document and "plugs" in document:
        raise WorkflowError("The manager cannot contain both 'devices' and legacy 'plugs'.")
    table_name = "plugs" if "plugs" in document else "devices"
    devices = document.get(table_name)
    if not isinstance(devices, AoT) or not 0 <= index < len(devices):
        raise WorkflowError("Selected device no longer exists.")
    del devices[index]
    if not devices:
        del document[table_name]
    return tomlkit.dumps(document)


def environment_file_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise WorkflowError(f"Cannot read environment file {path}: {error}") from error
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].lstrip()
        key, separator, raw_value = stripped.partition("=")
        if not separator or not key.strip():
            continue
        try:
            parts = shlex.split(raw_value, comments=False, posix=True)
        except ValueError:
            continue
        values[key.strip()] = " ".join(parts)
    return values


@contextmanager
def manager_environment(config_path: Path, raw: Mapping[str, object]) -> Iterator[None]:
    mqtt = raw.get("mqtt", {})
    password_env = mqtt.get("password_env") if isinstance(mqtt, Mapping) else None
    if not isinstance(password_env, str) or password_env in os.environ:
        yield
        return
    values = environment_file_values(config_path.parent / "environment")
    if password_env not in values:
        yield
        return
    os.environ[password_env] = values[password_env]
    try:
        yield
    finally:
        os.environ.pop(password_env, None)


def validate_manager_config(text: str, config_path: Path) -> None:
    raw = parse_config(text)
    try:
        from eltex_sw_plg01_manager.config import ConfigError, load_config
    except ModuleNotFoundError as error:
        if error.name not in {
            "eltex_sw_plg01_manager",
            "eltex_sw_plg01_manager.config",
        }:
            raise WorkflowError(
                "The manager configuration validator cannot be loaded because "
                f"the Python module {error.name!r} is unavailable."
            ) from error
        try:
            # A source checkout keeps config.py next to this standalone script,
            # while install.sh places it in the importable package directory.
            from config import ConfigError, load_config
        except ImportError as fallback_error:
            raise WorkflowError(
                "The manager configuration validator is unavailable; expected "
                "eltex_sw_plg01_manager/config.py or config.py next to the "
                "configurator."
            ) from fallback_error

    descriptor, temporary_name = tempfile.mkstemp(
        prefix="eltex-manager-config-",
        suffix=".toml",
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        with manager_environment(config_path, raw):
            try:
                load_config(temporary)
            except ConfigError as error:
                raise WorkflowError(
                    f"The candidate manager configuration is invalid: {error}"
                ) from error
    finally:
        temporary.unlink(missing_ok=True)


def atomic_replace(path: Path, content: bytes) -> None:
    try:
        source_stat = path.stat()
    except OSError as error:
        raise WorkflowError(f"Cannot inspect {path}: {error}") from error
    descriptor = -1
    temporary: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        temporary = Path(temporary_name)
        with os.fdopen(descriptor, "wb") as output:
            descriptor = -1
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
            os.fchmod(output.fileno(), source_stat.st_mode & 0o7777)
            temporary_stat = os.fstat(output.fileno())
            if (
                temporary_stat.st_uid != source_stat.st_uid
                or temporary_stat.st_gid != source_stat.st_gid
            ):
                os.fchown(
                    output.fileno(),
                    source_stat.st_uid,
                    source_stat.st_gid,
                )
        os.replace(temporary, path)
        temporary = None
        directory_descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    except OSError as error:
        raise WorkflowError(f"Cannot atomically update {path}: {error}") from error
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def restore_config(path: Path, original: bytes) -> None:
    try:
        atomic_replace(path, original)
    except WorkflowError as error:
        raise WorkflowError(
            f"Automatic rollback failed. Restore {path} manually. {error}"
        ) from error


def configured_mqtt_credentials(
    raw: Mapping[str, object],
    config_path: Path,
) -> tuple[str, str]:
    mqtt = raw.get("mqtt", {})
    if not isinstance(mqtt, Mapping):
        return "", ""
    login = mqtt.get("username", "")
    if not isinstance(login, str):
        login = ""
    password = mqtt.get("password", "")
    if not isinstance(password, str):
        password = ""
    password_env = mqtt.get("password_env")
    if not password and isinstance(password_env, str):
        password = os.environ.get(password_env, "")
        if not password:
            password = environment_file_values(config_path.parent / "environment").get(
                password_env, ""
            )
    return login, password


def show_device_access_point_instructions() -> str:
    UI.section("Connect to the device setup Wi-Fi")
    print(
        "Use the QR code or device label to find the ELTEX setup Wi-Fi and its "
        "credentials. Connect this computer to that network; Internet access is "
        "not required."
    )
    try:
        answer = (
            input(
                UI.style(
                    "Press Enter after the connection is established, "
                    "or type 'q' to cancel: ",
                    UI.BOLD,
                )
            )
            .strip()
            .lower()
        )
    except EOFError as error:
        raise UserCancelled from error
    if answer in {"q", "quit", "cancel"}:
        raise UserCancelled
    return choose_device_gateway()


def collect_device_entry(existing: list[DeviceEntry]) -> DeviceEntry:
    device_type = DEVICE_TYPES[
        UI.choose("Device type:", ["SW-PLG01 (sw-plg01)", "SW-RLY01 (sw-rly01)"])
    ]
    generated_node_id = str(uuid.uuid4())
    while True:
        node_id = UI.prompt(
            "Node ID (press Enter to generate one)",
            default=generated_node_id,
            validator=validate_node_id,
        )
        if any(item.node_id == node_id for item in existing):
            UI.error("That node ID already exists in the manager configuration.")
            generated_node_id = str(uuid.uuid4())
            continue
        break

    default_id = default_device_id(node_id)
    while True:
        device_id = UI.prompt(
            "Stable device ID",
            default=default_id or None,
            validator=validate_device_id,
        )
        if any(item.id == device_id for item in existing):
            UI.error("That device ID already exists in the manager configuration.")
            default_id = ""
            continue
        break
    default_name = UI.prompt(
        "Initial Home Assistant device name",
        optional=True,
    )
    return DeviceEntry(node_id, device_id, default_name or None, device_type)


def collect_registrar_settings(
    raw: dict[str, object],
    config_path: Path,
    device_host: str,
) -> RegistrarSettings:
    login_default, password_default = configured_mqtt_credentials(
        raw,
        config_path,
    )

    UI.section("Home Wi-Fi and MQTT settings")
    UI.info(
        "These values are written to the device by plgreg.py. "
        "The home Wi-Fi is not the temporary ELTEX setup access point."
    )
    home_ssid = UI.prompt("Home Wi-Fi SSID")
    home_password = UI.secret("Home Wi-Fi password")
    broker = UI.prompt(
        "MQTT broker reachable by the device",
        validator=validate_mqtt_broker,
    )
    if broker.startswith(("127.", "localhost:")):
        UI.warning("A loopback MQTT address normally cannot be reached by the device.")
        if not UI.confirm("Keep this MQTT broker address?", default=False):
            broker = UI.prompt(
                "MQTT broker reachable by the device",
                validator=validate_mqtt_broker,
            )
    login = UI.prompt(
        "MQTT login",
        default=login_default or None,
        optional=not login_default,
    )
    mqtt_password = UI.secret(
        "MQTT password",
        default=password_default or None,
    )
    return RegistrarSettings(
        home_ssid=home_ssid,
        home_password=home_password,
        mqtt_broker=broker,
        mqtt_login=login,
        mqtt_password=mqtt_password,
        device_host=device_host,
    )


def registrar_command(
    registrar: Path,
    device: DeviceEntry,
    settings: RegistrarSettings,
) -> list[str]:
    command = [
        sys.executable,
        str(registrar),
        "--ssid",
        settings.home_ssid,
        "--mqtt-broker",
        settings.mqtt_broker,
        "--mqtt-login",
        settings.mqtt_login,
        "--mqtt-password",
        settings.mqtt_password,
        "--node-id",
        device.node_id,
        "--host",
        settings.device_host,
    ]
    if settings.home_password:
        command.extend(["--password", settings.home_password])
    return command


def run_registrar(
    registrar: Path,
    device: DeviceEntry,
    settings: RegistrarSettings,
) -> int:
    if not registrar.is_file():
        raise WorkflowError(f"plgreg.py was not found at {registrar}.")
    UI.section("Register the device")
    UI.rule("BEGIN plgreg.py OUTPUT")
    try:
        result = subprocess.run(
            registrar_command(registrar, device, settings),
            check=False,
        )
        return_code = result.returncode
    except OSError as error:
        raise WorkflowError(f"Could not start plgreg.py: {error}") from error
    finally:
        UI.rule("END plgreg.py OUTPUT")
        print(
            "Thanks to Kerd for plgreg.py "
            "(https://github.com/Kerd/eltex_sw_plg01)."
        )
    return return_code


def service_is_installed() -> bool:
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        return False
    result = subprocess.run(
        [
            systemctl,
            "show",
            SERVICE_NAME,
            "--property=LoadState",
            "--value",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0 and result.stdout.strip() == "loaded"


def restart_service() -> tuple[bool, str]:
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        return False, "systemctl is not available"
    result = subprocess.run(
        [systemctl, "restart", SERVICE_NAME],
        check=False,
        capture_output=True,
        text=True,
    )
    detail = result.stderr.strip() or result.stdout.strip()
    return result.returncode == 0, detail


def offer_manager_restart(
    config_path: Path,
    *,
    rollback_on_failure: bytes | None = None,
) -> None:
    UI.section("Apply the manager configuration")
    if config_path.resolve() != DEFAULT_CONFIG:
        UI.warning(
            f"The systemd unit uses {DEFAULT_CONFIG}, but this run updated "
            f"{config_path}. Restart the manager instance that uses this file "
            "yourself."
        )
        return
    if not service_is_installed():
        UI.warning(
            f"The {SERVICE_NAME} systemd service was not found. "
            "Restart the manager yourself after it is installed or started by "
            "another method."
        )
        return
    print("The manager must be restarted to apply the configuration change.")
    try:
        restart_now = UI.confirm("Restart the manager now?", default=True)
    except (UserCancelled, KeyboardInterrupt):
        print()
        UI.warning(
            "The configuration change was saved, but the restart prompt was "
            "interrupted."
        )
        UI.info(f"Restart it later with: sudo systemctl restart {SERVICE_NAME}")
        return
    if not restart_now:
        UI.info(f"Restart it later with: sudo systemctl restart {SERVICE_NAME}")
        return
    try:
        success, detail = restart_service()
    except KeyboardInterrupt:
        print()
        UI.warning(
            "The configuration change was saved, but service restart was "
            "interrupted. Check the manager state before continuing."
        )
        UI.info(f"Run: sudo systemctl status {SERVICE_NAME}")
        return
    if success:
        UI.success("The manager was restarted successfully.")
        return

    if rollback_on_failure is None:
        UI.error(
            "The manager could not be restarted. The new configuration was "
            "kept because the physical device has already been registered."
        )
        if detail:
            UI.muted(detail)
        UI.info(
            f"Fix the service error, then run: sudo systemctl restart {SERVICE_NAME}"
        )
        return

    UI.error("The manager restart failed; restoring the previous configuration.")
    if detail:
        UI.muted(detail)
    restore_config(config_path, rollback_on_failure)
    restored, restore_detail = restart_service()
    if restored:
        UI.success("The previous configuration was restored and restarted.")
        raise WorkflowError(
            "The requested removal was rolled back because the manager could "
            "not start with the updated configuration."
        )
    else:
        message = (
            "The previous configuration was restored, but the manager still "
            "could not be restarted."
        )
        if restore_detail:
            message += f" {restore_detail}"
        raise WorkflowError(message)


def print_device_summary(
    config_path: Path,
    device: DeviceEntry,
    settings: RegistrarSettings,
) -> None:
    UI.section("Review")
    print(f"  Manager config:  {config_path}")
    print(f"  Device type:     {device.type}")
    print(f"  Node ID:         {device.node_id}")
    print(f"  Device ID:       {device.id}")
    print(f"  Initial HA name: {device.default_name or '(generated by manager)'}")
    print(f"  Device address:  {settings.device_host}")
    print(f"  Home Wi-Fi:      {settings.home_ssid}")
    print(f"  MQTT broker:     {settings.mqtt_broker}")
    print(f"  MQTT login:      {settings.mqtt_login or '(empty)'}")


def add_device(config_path: Path, registrar: Path, text: str) -> None:
    raw = parse_config(text)
    existing = device_entries(raw)
    device_host = show_device_access_point_instructions()

    UI.section("Device identity")
    device = collect_device_entry(existing)
    settings = collect_registrar_settings(raw, config_path, device_host)
    updated = append_device(text, device)
    validate_manager_config(updated, config_path)
    print_device_summary(config_path, device, settings)
    if not UI.confirm("Register this device and update the manager?", default=True):
        raise UserCancelled

    original = text.encode("utf-8")
    config_committed = False
    try:
        atomic_replace(config_path, updated.encode("utf-8"))
        config_committed = True
        return_code = run_registrar(registrar, device, settings)
    except (KeyboardInterrupt, WorkflowError):
        if config_committed:
            restore_config(config_path, original)
            UI.warning("The original manager configuration was restored.")
        raise
    if return_code != 0:
        restore_config(config_path, original)
        raise WorkflowError(
            "plgreg.py did not confirm registration. "
            "The original manager configuration was restored. If the setup "
            "Wi-Fi disappeared, the device may still have accepted the network "
            "settings; check the MQTT broker before retrying."
        )

    UI.success("The device accepted its network and MQTT configuration.")
    UI.success(f"Device '{device.id}' was added to {config_path}.")
    offer_manager_restart(config_path)


def remove_device_interactively(config_path: Path, text: str) -> None:
    raw = parse_config(text)
    entries = device_entries(raw)
    if not entries:
        UI.info("There are no devices in the manager configuration.")
        return
    choices = [
        f"{entry.id} — {entry.default_name or 'no initial name'} "
        f"({entry.type}; node_id: {entry.node_id})"
        for entry in entries
    ]
    index = UI.choose("Select a device to remove:", choices)
    device = entries[index]
    UI.warning(
        "This removes the device from the manager configuration. "
        "It does not factory-reset the physical device."
    )
    if not UI.confirm(f"Remove '{device.id}'?", default=False):
        raise UserCancelled
    updated = remove_device(text, index)
    validate_manager_config(updated, config_path)
    original = text.encode("utf-8")
    atomic_replace(config_path, updated.encode("utf-8"))
    UI.success(f"Device '{device.id}' was removed from {config_path}.")
    offer_manager_restart(
        config_path,
        rollback_on_failure=original,
    )


def resolve_config_path(initial: Path) -> Path:
    path = initial.expanduser()
    while not path.is_file():
        UI.warning(f"Manager configuration was not found at {path}.")
        replacement = UI.prompt("Enter the manager config path, or 'q' to cancel")
        if replacement.lower() in {"q", "quit", "cancel"}:
            raise UserCancelled
        path = Path(replacement).expanduser()
    return path.resolve()


def read_config(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise WorkflowError(f"Cannot read manager config {path}: {error}") from error


def main() -> int:
    global UI
    args = parse_args()
    color_enabled = (
        not args.no_color and "NO_COLOR" not in os.environ and sys.stdout.isatty()
    )
    UI = Console(color_enabled)

    UI.title("ELTEX Device Manager Configurator")

    try:
        action = UI.choose(
            "What would you like to do?",
            [
                "Add and register a device",
                "Remove a device from the manager",
                "Exit",
            ],
        )
        if action == 2:
            raise UserCancelled
        config_path = resolve_config_path(args.config)
        text = read_config(config_path)
        validate_manager_config(text, config_path)
        if action == 0:
            add_device(config_path, args.registrar.expanduser().resolve(), text)
        else:
            remove_device_interactively(config_path, text)
    except UserCancelled:
        UI.info("Cancelled. No pending changes were applied.")
        return 0
    except KeyboardInterrupt:
        print()
        UI.info("Interrupted by the user.")
        return 130
    except WorkflowError as error:
        UI.error(str(error))
        return 1
    except PermissionError as error:
        UI.error(
            f"Permission denied: {error}. Run this configurator with sudo "
            f"when editing {DEFAULT_CONFIG}."
        )
        return 1

    UI.success("The configurator finished successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
