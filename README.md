# ELTEX SW-PLG01 Local MQTT Manager

The setup process disconnects the plug from the ELTEX cloud and registers it
with an MQTT broker you control. After registration, telemetry, relay control,
Home Assistant integration, and monitoring work entirely on your local
network. The vendor cloud is no longer required.

**No reflashing is required.** This project works with the default factory
ELTEX SW-PLG01 firmware. **Do not flash** alternative firmware (such as
OpenBeken) just to use this manager.

## Features

The manager is a Python 3.11+ service for one or more ELTEX SW-PLG01 plugs.
One process maintains a single MQTT connection and one HTTP metrics endpoint.

It provides:

1. Raw forwarding of every configured plug report into a dedicated MQTT
   namespace without deduplication.
2. Normalized MQTT topics for measurements, relay state, LED state, and
   availability.
3. Home Assistant MQTT Device Discovery for all plug entities.
4. Serialized relay and LED commands with firmware acknowledgement handling.
5. Configurable report frequency and physical relay-state polling.
6. One Prometheus endpoint containing metrics for every configured plug.
7. An interactive configurator for registration, configuration changes, and
   plug removal.

## Quick setup

### Requirements

Prepare:

- a Linux host with Python 3.11 or newer and systemd;
- Python virtual environment support (`python3-venv` on Debian and Ubuntu);
- internet access during installation so `pip` can download the packages from
  `requirements.txt`;
- an MQTT broker reachable by both the manager host and the plug;
- the home Wi-Fi SSID and password;
- MQTT credentials accepted by the broker;
- physical access to the plug.

The MQTT address saved in the plug must be reachable from the home Wi-Fi.
Never configure the plug with `127.0.0.1` or `0.0.0.0`.

### 1. Install the manager

From the repository checkout:

```bash
sudo ./install.sh
```

The installer:

- installs the service under `/opt/eltex-sw-plg01-manager`;
- creates `/opt/eltex-sw-plg01-manager/.venv` and installs all Python
  dependencies into it;
- creates `/etc/eltex-sw-plg01-manager/config.toml` if it does not exist;
- installs and enables `eltex-sw-plg01-manager.service`;
- installs the interactive configurator;
- leaves the service stopped so configuration can be reviewed first.

An existing manager configuration is preserved during upgrades.
Dependencies are isolated from the operating system Python installation. Both
the service and installed configurator use the manager virtual environment.

### 2. Configure the MQTT broker

Open the installed configuration:

```bash
sudo nano /etc/eltex-sw-plg01-manager/config.toml
```

Set at least:

```toml
[mqtt]
host = "192.168.1.10"
port = 1883
username = "mqttdevice"
password = "change-me"
base_topic = "eltex_sw_plg01"
discovery_prefix = "homeassistant"
```

Use the LAN address or DNS name of the real MQTT broker. The same broker is
used by the plug, the manager, and Home Assistant.

The example configuration contains no active `[[plugs]]` entries. A commented
manual example is included for reference, and the interactive configurator
adds the real plug entry.

For a secret supplied through systemd rather than stored in TOML:

```toml
[mqtt]
username = "mqttdevice"
password_env = "ELTEX_MQTT_PASSWORD"
```

Create `/etc/eltex-sw-plg01-manager/environment`:

```text
ELTEX_MQTT_PASSWORD=change-me
```

Protect it with:

```bash
sudo chown root:eltex-plug-manager \
  /etc/eltex-sw-plg01-manager/environment
sudo chmod 0640 /etc/eltex-sw-plg01-manager/environment
```

### 3. Put the plug into setup mode

Reset the plug by pressing its button six times quickly. The factory firmware
starts a temporary setup Wi-Fi access point and listens on TCP port `56684`.

Find the QR code on the side of the plug and scan it. It contains credentials
in this form:

```text
Network Name:
ELTEX_SW_PLG01_XXXXXX
Type: WPA
Password: AA12345678
```

The interactive configurator displays these instructions before asking for
device information.

### 4. Run the interactive configurator

Start:

```bash
sudo /opt/eltex-sw-plg01-manager/eltex_sw_plg01_configurator.py
```

Choose **Add and register a plug**.

The configurator will:

1. Wait for you to connect the computer to the temporary plug Wi-Fi.
2. Detect the plug IP from the current default gateway.
3. Ask for `node_id`; pressing Enter generates a UUID automatically.
4. Ask for a stable plug `id`; pressing Enter generates
   `eltex_sw_<first four node_id characters>`.
5. Ask for an optional Home Assistant `default_name`.
6. Ask for every value required by `plgreg.py`: home Wi-Fi, MQTT broker,
   MQTT credentials, setup host, setup port, and timeout.
7. Show the `plgreg.py` log inside a clearly separated output block.
8. Add the plug to the manager TOML atomically.
9. Ask whether the manager should be restarted immediately.

If registration fails before `GOODBYE` is confirmed, the previous manager
configuration is restored. If the systemd service is not installed, the
configurator saves the configuration and tells you to restart your manager
instance manually.

The same configurator can remove a plug from the manager configuration. This
does not factory-reset the physical plug.

### 5. Verify the service

Check status and logs:

```bash
sudo systemctl status eltex-sw-plg01-manager.service
sudo journalctl -u eltex-sw-plg01-manager.service -f
```

Check the Prometheus endpoint:

```bash
curl http://127.0.0.1:3500/metrics
```

Check the manager configuration without starting the service:

```bash
cd /opt/eltex-sw-plg01-manager
sudo -u eltex-plug-manager .venv/bin/python3 -m eltex_sw_plg01_manager \
  --config /etc/eltex-sw-plg01-manager/config.toml \
  --check-config
```

## Installation options

To install a prepared configuration and start immediately:

```bash
sudo ./install.sh \
  --config /path/to/config.toml \
  --start
```

To install without starting:

```bash
sudo ./install.sh
sudo nano /etc/eltex-sw-plg01-manager/config.toml
sudo systemctl start eltex-sw-plg01-manager.service
```

After any manual TOML change:

```bash
sudo systemctl restart eltex-sw-plg01-manager.service
```

## Configuration reference

### `[http]`

| Option | Default | Description |
|---|---:|---|
| `host` | `127.0.0.1` | HTTP listen address. Use `0.0.0.0` to expose metrics on all IPv4 interfaces. |
| `port` | `3500` | TCP port from 1 to 65535. |
| `metrics_path` | `/metrics` | Absolute Prometheus endpoint path. |

### `[mqtt]`

| Option | Default | Description |
|---|---:|---|
| `host` | `127.0.0.1` | MQTT broker shared by the plugs, manager, and Home Assistant. |
| `port` | `1883` | Non-TLS MQTT port. |
| `username` | empty | MQTT username. |
| `password` | empty | MQTT password stored directly in TOML. |
| `password_env` | empty | Environment variable containing the password; mutually exclusive with `password`. |
| `client_id` | `eltex-sw-plg01-manager` | Stable, unique MQTT client ID. |
| `keepalive` | `30` | MQTT keepalive in seconds. |
| `qos` | `1` | Manager subscription and publication QoS: `0` or `1`. |
| `base_topic` | `eltex_sw_plg01` | Root of the normalized MQTT namespace. |
| `discovery_prefix` | `homeassistant` | Home Assistant discovery prefix and birth-topic prefix. |

TLS is not currently supported by the manager. Restrict an unencrypted broker
to a trusted network and use authentication where possible.

### `[manager]`

| Option | Default | Description |
|---|---:|---|
| `reconnect_delay_seconds` | `2.0` | Delay before reconnecting to MQTT. |
| `command_timeout_seconds` | `5.0` | Time to wait for `execute success` or `execute failure`. |
| `log_level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`. |

### `[[plugs]]`

Add one table per plug:

| Option | Default | Description |
|---|---:|---|
| `node_id` | required | Physical ID used in vendor MQTT topics. Do not change it after registration. |
| `id` | required | Unique stable slug matching `[A-Za-z0-9_-]+`; used in normalized MQTT topics and default entity IDs. |
| `default_name` | `ELTEX SW-PLG01 <id>` | Initial name suggested through Home Assistant discovery. |
| `report_interval_ms` | `1000` | `ATSETFREQ` value; `0` leaves the firmware setting unchanged. |
| `relay_poll_interval_ms` | `1000` | Interval between `00250000`/`GET` relay-state polls. |
| `availability_timeout_ms` | `max(5000, report_interval_ms × 3)` | Time without a device report before marking the plug offline. |

Example:

```toml
[[plugs]]
node_id = "00000000-0000-0000-0000-000000000001"
id = "kitchen"
default_name = "Kitchen plug"
report_interval_ms = 1000
relay_poll_interval_ms = 1000
availability_timeout_ms = 5000
```

`node_id` and `id` must be unique. The legacy `name` option is accepted as an
alias for `default_name`; configuring both is invalid.

A configuration with no `[[plugs]]` tables is valid. This allows the
interactive configurator to remove the final plug without making the service
configuration invalid.

## Home Assistant

Configure the Home Assistant MQTT integration with the same broker and
`discovery_prefix` as the manager. The default birth topic is
`homeassistant/status`.

The manager publishes retained device discovery to:

```text
<discovery_prefix>/device/<id>/config
```

Discovery is published at startup, after MQTT reconnect, and when Home
Assistant sends its birth message. All entities are grouped under one device.

## Troubleshooting

### The configurator cannot detect the plug address

Confirm that the computer is connected to `ELTEX_SW_PLG01_XXXXXX`. Disable a
VPN temporarily if it installs a competing default route. The configurator
lists multiple detected gateways when necessary and allows manual entry.

### `plgreg.py` cannot connect

Check:

- the plug was reset by six quick button presses;
- the computer is connected to the plug setup Wi-Fi;
- the detected gateway is the plug address;
- TCP port `56684` is not blocked;
- the plug has not already left setup mode.

### Registration succeeds but the plug never appears on MQTT

The MQTT broker address saved in the plug must be reachable from the home
Wi-Fi. Loopback and wildcard addresses are invalid for this purpose. Verify
broker authentication, firewall rules, and that the plug rejoined the expected
home network.

### The service does not start

Validate the TOML and inspect logs:

```bash
cd /opt/eltex-sw-plg01-manager
.venv/bin/python3 -m eltex_sw_plg01_manager \
  --config /etc/eltex-sw-plg01-manager/config.toml \
  --check-config
sudo journalctl -u eltex-sw-plg01-manager.service -n 100 --no-pager
```

### Home Assistant entities do not appear

Confirm:

- Home Assistant uses the same MQTT broker;
- MQTT discovery is enabled;
- `discovery_prefix` matches;
- retained messages exist under `<discovery_prefix>/device/`;
- Home Assistant publishes `online` to `<discovery_prefix>/status`.

### A plug is shown as unavailable

Both manager and plug availability must be online. Check the manager status,
then look for fresh reports under `dev/report/<node_id>/#`. Increase
`availability_timeout_ms` if the configured report interval is intentionally
long.

## Protocol and metrics reference

### Naming and identity

The manager owns stable technical identity:

- the physical `node_id`;
- the normalized MQTT `id`;
- Home Assistant `unique_id` and `default_entity_id` values.

Home Assistant owns the user-facing device name and area. A user-defined name
in the Home Assistant registry takes precedence over `default_name` published
by the manager.

### Home Assistant discovery details

Sensors use `force_update = true`, so identical consecutive measurements
still enter the Home Assistant event stream. Actual history retention depends
on Recorder settings.

For `id = "printer_plug"`, the default entity IDs are:

| Component | Entity ID |
|---|---|
| Relay | `switch.printer_plug_relay` |
| Relay LED | `switch.printer_plug_relay_led` |
| Energy | `sensor.printer_plug_energy_wh` |
| Active power | `sensor.printer_plug_power` |
| Current | `sensor.printer_plug_current` |
| Voltage | `sensor.printer_plug_voltage` |
| Apparent power | `sensor.printer_plug_apparent_power` |
| Power factor | `sensor.printer_plug_power_factor` |
| RSSI | `sensor.printer_plug_rssi` |
| SNR | `sensor.printer_plug_snr` |
| Update interval | `sensor.printer_plug_update_interval` |

Availability requires both:

- `<base>/manager/status = online`, published through the manager MQTT LWT;
- `<base>/<id>/availability = online`, based on recent plug reports.

### MQTT contract

For a plug with `id = "kitchen"`, the normalized base topic is:

```text
eltex_sw_plg01/kitchen
```

#### Complete event stream

| Topic | Payload | Retained |
|---|---|---|
| `<base>/<id>/raw/<source-topic>` | Original bytes without transformation | no |
| `<base>/<id>/events` | JSON containing receive time, source topic, payload, input QoS, and retain flag | no |
| `<base>/<id>/telemetry` | Complete current JSON snapshot of known fields | no |

Every received `dev/report/<node_id>/#` and `sys/event/<node_id>` message is
immediately published to `raw` and `events`. Values are not compared,
deduplicated, or coalesced. Unknown report codes remain available in this
stream.

MQTT is not a historical database. Non-retained messages are available only
to active subscribers. Use Home Assistant Recorder, Prometheus, or another
consumer when historical storage is required. Reports sent with QoS 0 while
the manager is offline cannot be recovered.

#### Normalized state topics

| Topic suffix | Value |
|---|---|
| `state/energy_wh` | Energy, Wh |
| `state/energy_kwh` | Energy, kWh |
| `state/power` | Active power, W |
| `state/current` | RMS current, A |
| `state/voltage` | RMS voltage, V |
| `state/apparent_power` | `voltage × current`, VA |
| `state/power_factor` | `power / apparent_power` |
| `state/rssi` | RSSI, dBm |
| `state/snr` | SNR, dB |
| `state/update_interval` | Observed voltage-report interval, ms |
| `state/relay` | `ON` when contacts are closed, otherwise `OFF` |
| `state/led` | Last confirmed LED command, `ON` or `OFF` |
| `availability` | Retained `online` or `offline` |

Known source codes:

| Measurement | Source code |
|---|---|
| Energy | `00320200` |
| Active power | `00320201` |
| Current | `00320202` |
| Voltage | `00320203` |
| RSSI | `00310100` |
| SNR | `00310101` |
| Relay state | `00250000` |

Raw CF, CF1, and SEL values are not present in vendor MQTT messages and cannot
be reconstructed by the manager.

#### Control topics

| Topic | Payload | Firmware command |
|---|---|---|
| `<base>/<id>/relay/set` | `ON`, `OFF` | `ATSETRELAY=0 on/off` |
| `<base>/<id>/led/set` | `ON`, `OFF` | `ATLS=on/off` |
| `<base>/<id>/command/result` | Result JSON published by the manager | — |

Commands for one plug are serialized because the firmware returns a generic
result without a correlation ID. Relay state changes only after a physical
`00250000` report. LED state changes after `execute success`.

After a command timeout, only that plug enters a short quarantine interval so
a late generic result cannot be assigned to the next command. An unavailable
plug does not reconnect the shared MQTT session or interrupt other plugs.

Do not publish parallel commands directly to vendor
`sys/cmd/<node_id>` topics. They bypass the manager queue and can break
response matching.

### Prometheus

Every plug series has a stable `plug_id` label. The static
`eltex_sw_plg01_info` metric also contains `node_id`. The Home Assistant
display name is intentionally not exported because the manager is not its
source of truth.

Primary metrics:

- `eltex_sw_plg01_energy_watt_hours_total`;
- `eltex_sw_plg01_energy_kilowatt_hours_total`;
- `eltex_sw_plg01_power_watts`;
- `eltex_sw_plg01_current_amperes`;
- `eltex_sw_plg01_voltage_volts`;
- `eltex_sw_plg01_apparent_power_volt_amperes`;
- `eltex_sw_plg01_power_factor_ratio`;
- `eltex_sw_plg01_rssi_dbm`;
- `eltex_sw_plg01_snr_db`;
- `eltex_sw_plg01_update_interval_seconds`;
- `eltex_sw_plg01_relay_closed`;
- `eltex_sw_plg01_led_on`;
- `eltex_sw_plg01_online`;
- `eltex_sw_plg01_last_report_timestamp_seconds`.

Flow and command counters:

- `messages_received_total`;
- `reports_received_total`;
- `raw_messages_published_total`;
- `parse_errors_total`;
- `commands_sent_total`;
- `command_successes_total`;
- `command_failures_total`;
- `command_timeouts_total`.

Each counter above uses the `eltex_sw_plg01_` prefix. Process metrics include
MQTT connection state, reconnects, errors, start time, version information,
and resident memory. Every metric includes Prometheus `HELP` and `TYPE`
metadata.

## Implementation and development

Runtime dependencies:

| Package | Used for |
|---|---|
| `paho-mqtt` | MQTT 3.1.1 transport, QoS, keepalive, and protocol handling |
| `prometheus-client` | Prometheus collectors and the metrics HTTP endpoint |
| `tomlkit` | Configuration changes with comments and formatting preserved |
| `rich` | Interactive prompts, colors, and structured CLI output |

Supported version ranges are listed in
[`requirements.txt`](requirements.txt).

For direct execution or development, create a local virtual environment:

```bash
python3 -m venv .venv
.venv/bin/python3 -m pip install -r requirements.txt
```

The repository directory is also the Python package directory, so run module
commands and tests with its parent directory on `PYTHONPATH`:

```bash
PYTHONPATH=.. .venv/bin/python3 -m eltex_sw_plg01_manager \
  --config config.example.toml \
  --check-config
PYTHONPATH=.. .venv/bin/python3 -m unittest discover -s tests -v
```

## Acknowledgements

Special thanks to [Kerd](https://github.com/Kerd) for
[`plgreg.py`](https://github.com/Kerd/eltex_sw_plg01) and for making custom
MQTT registration possible!
