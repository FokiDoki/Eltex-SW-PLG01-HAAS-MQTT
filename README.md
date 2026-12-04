# ELTEX Device Manager

Local MQTT, Home Assistant MQTT Discovery, and Prometheus integration for
supported ELTEX Wi-Fi devices. It does not require the ELTEX cloud or an
alternative firmware.

Supported device types:

| `type` | Device | Capabilities |
|---|---|---|
| `sw-plg01` | SW-PLG01 smart plug | Relay, LED, energy/power/current/voltage, RSSI/SNR |
| `sw-rly01` | SW-RLY01 two-channel relay | Two independent relays, RSSI/SNR |

One process owns a single MQTT connection and one Prometheus endpoint for all
configured devices. It forwards all native reports, publishes a stable
normalized MQTT API, reports availability, and creates Home Assistant entities.

## Install and upgrade

Requirements: Linux with systemd, Python 3.11+, `python3-venv`, and an MQTT
broker reachable by the manager and every device.

```bash
sudo ./install.sh
```

The service is installed as `eltex-device-manager.service` with files under
`/opt/eltex-device-manager` and `/etc/eltex-device-manager`. During an upgrade
from the old SW-PLG01-only installation, the installer copies the old config if
the new one is absent, then disables and stops the old service to prevent two
managers from consuming the same MQTT topics. Legacy `[[plugs]]` entries remain
valid and are interpreted as `sw-plg01`.

The installer leaves the new service stopped unless `--start` is specified.

```bash
sudo systemctl start eltex-device-manager.service
sudo systemctl status eltex-device-manager.service
sudo journalctl -u eltex-device-manager.service -f
```

Use a broker address that devices can reach from Wi-Fi; do not use `127.0.0.1`
or `0.0.0.0` for a physical device.

## Configuration

Edit `/etc/eltex-device-manager/config.toml`. The supplied
[`config.example.toml`](config.example.toml) contains commented examples.

```toml
[mqtt]
host = "192.168.1.10"
port = 1883
username = "mqttdevice"
password = "change-me"
client_id = "eltex-device-manager"
base_topic = "eltex_devices"
discovery_prefix = "homeassistant"

[[devices]]
type = "sw-plg01"
node_id = "00000000-0000-0000-0000-000000000001"
id = "kitchen_plug"
default_name = "Kitchen plug"
report_interval_ms = 1000
relay_poll_interval_ms = 1000

[[devices]]
type = "sw-rly01"
node_id = "482202da-f208-4740-98b4-6ba054b20226"
id = "hall_relay"
default_name = "Hall relay"
relay_poll_interval_ms = 1000
```

`node_id` is the immutable firmware identity; `id` is a unique ASCII MQTT slug
matching `[A-Za-z0-9_-]+`. `default_name` affects only the initial Home
Assistant name.

`report_interval_ms` is SW-PLG01-specific and is rejected for `sw-rly01`.
Both device types support relay-state polling with `GET`; SW-RLY01 is polled
separately on native channels 0 and 1. SW-PLG01 is online while any native
report is received within `availability_timeout_ms` (default: 5 seconds).
SW-RLY01 availability follows the device's retained
`sys/event/<node_id>/LWT` message.
`Online` marks it online and `Offline` marks it offline; idle time alone does
not change its availability. Native reports and command timeouts are used as
additional online/offline evidence.

To keep the password out of TOML, configure `password_env` and put the value in
`/etc/eltex-device-manager/environment`:

```toml
[mqtt]
username = "mqttdevice"
password_env = "ELTEX_MQTT_PASSWORD"
```

```text
ELTEX_MQTT_PASSWORD=change-me
```

```bash
sudo chown root:eltex-device-manager /etc/eltex-device-manager/environment
sudo chmod 0640 /etc/eltex-device-manager/environment
```

Validate changes before restarting:

```bash
cd /opt/eltex-device-manager
sudo -u eltex-device-manager .venv/bin/python3 -m eltex_sw_plg01_manager \
  --config /etc/eltex-device-manager/config.toml --check-config
sudo systemctl restart eltex-device-manager.service
```

## Device configurator

The installed configurator is
`/opt/eltex-device-manager/eltex_device_configurator.py`. Its single **Add and
register a device** workflow uses the shared ELTEX provisioning protocol through
`plgreg.py` for both supported types. It asks for the device type only to write
the correct `type` value to `[[devices]]`; registration itself is identical.
When a `sw-rly01` is added to a legacy `[[plugs]]` configuration, the
configurator automatically converts those older entries to typed
`[[devices]]` entries as `sw-plg01`.

Removal only removes the manager entry; it does not factory-reset a physical
device.

## MQTT contract

For a device with `id = "hall_relay"`, the normalized base is
`eltex_devices/hall_relay`.

All device types publish:

| Topic | Payload | Retained |
|---|---|---:|
| `<base>/raw/<native-topic>` | original native payload | no |
| `<base>/events` | JSON with receive time, source topic, payload, QoS, retain flag | no |
| `<base>/telemetry` | complete JSON snapshot, including `type` | no |
| `<base>/availability` | `online` or `offline` | yes |
| `<base>/command/result` | command, channel, requested state, result and optional detail | no |

Home Assistant's manager availability is `<mqtt.base_topic>/manager/status`.
Discovery is retained at `<discovery_prefix>/device/<id>/config` and is
republished after MQTT reconnect and Home Assistant's `online` birth message.

### SW-RLY01

The relay exposes one normalized switch per physical channel:

| Normalized topic | Accepted payload | Native MQTT command |
|---|---|---|
| `<base>/relay/1/set` | `ON`, `OFF` | `dev/cmd/<node_id>/0/00250000` with `1`, `0` |
| `<base>/relay/2/set` | `ON`, `OFF` | `dev/cmd/<node_id>/1/00250000` with `1`, `0` |
| `<base>/state/relay_1` | `ON`, `OFF` | decoded from `dev/report/<node_id>/0/00250000` |
| `<base>/state/relay_2` | `ON`, `OFF` | decoded from `dev/report/<node_id>/1/00250000` |
| `<base>/state/rssi` | dBm | `dev/report/<node_id>/0/00310100` |
| `<base>/state/snr` | dB | `dev/report/<node_id>/0/00310101` |

Commands for one device are serialized. SW-RLY01 returns authoritative state
in the report topic, so a command succeeds only when the report for the same
channel matches the requested state. A report with a different state remains
visible but does not acknowledge the pending command; it times out according to
`manager.command_timeout_seconds`. Both channel states start as unknown after
the manager starts or reconnects. Their normalized MQTT state and telemetry
`channels[].actual_state` are populated only from the matching native report,
never optimistically when a command is sent.

### SW-PLG01

Existing SW-PLG01 normalized topics are preserved:

| Topic | Payload | Firmware command |
|---|---|---|
| `<base>/relay/set` | `ON`, `OFF` | `execute ATSETRELAY=0 on/off` |
| `<base>/led/set` | `ON`, `OFF` | `execute ATLS=on/off` |
| `<base>/state/relay` | `ON`, `OFF` | `00250000` state report |
| `<base>/state/led` | `ON`, `OFF` | confirmed `execute` result |

It also publishes `state/energy_wh`, `energy_kwh`, `power`, `current`,
`voltage`, `apparent_power`, `power_factor`, `rssi`, `snr`, and
`update_interval`. The manager keeps the existing `sys/event` acknowledgement,
report-frequency configuration, and physical relay polling behaviour for this
profile only.

## Home Assistant

Configure Home Assistant MQTT with the same broker and `discovery_prefix`.
Discovery creates one device per configured entry:

- SW-PLG01: relay, relay LED, energy and electrical measurements, RSSI/SNR,
  update interval.
- SW-RLY01: relay channel 1, relay channel 2, RSSI, and SNR.

The SW-PLG01 HA identifiers are unchanged. SW-RLY01 identifiers include
`sw_rly01` and the `node_id`, so they cannot collide with a plug.

## Prometheus

The endpoint is `http://127.0.0.1:3500/metrics` by default. Generic metrics use
`device_id` and `device_type` labels:

- `eltex_device_info`, `eltex_device_online`;
- `eltex_device_relay_closed` with the additional `channel` label;
- `eltex_device_rssi_dbm`, `eltex_device_snr_db`,
  `eltex_device_last_report_timestamp_seconds`;
- electrical measurements when the device provides them;
- `eltex_device_*_total` message, parsing, raw-forwarding, and command
  counters;
- `eltex_device_manager_*` process and MQTT-connection metrics.

For dashboard migration, the previous `eltex_sw_plg01_*` metric families are
still exported for `sw-plg01` devices only. They never contain SW-RLY01 data.

## Development

Create an environment and run checks from the repository parent import path:

```bash
python3 -m venv .venv
.venv/bin/python3 -m pip install -r requirements.txt
PYTHONPATH=.. .venv/bin/python3 -m eltex_sw_plg01_manager \
  --config config.example.toml --check-config
PYTHONPATH=.. .venv/bin/python3 -m unittest discover -s tests -v
```

## Acknowledgements

Thanks to [Kerd](https://github.com/Kerd) for
[`plgreg.py`](https://github.com/Kerd/eltex_sw_plg01), used by the shared
device-registration workflow.
