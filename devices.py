"""Static capability descriptions for supported ELTEX device types."""

from __future__ import annotations

from dataclasses import dataclass


SW_PLG01 = "sw-plg01"
SW_RLY01 = "sw-rly01"


@dataclass(frozen=True)
class DeviceProfile:
    """Capabilities and presentation data for one vendor device type."""

    type: str
    model: str
    default_name_prefix: str
    relay_channels: tuple[int, ...]
    supports_led: bool = False
    supports_energy_measurements: bool = False
    supports_report_frequency: bool = False
    supports_relay_poll: bool = False
    availability_expires_without_reports: bool = True


PROFILES: dict[str, DeviceProfile] = {
    SW_PLG01: DeviceProfile(
        type=SW_PLG01,
        model="SW-PLG01",
        default_name_prefix="ELTEX SW-PLG01",
        relay_channels=(0,),
        supports_led=True,
        supports_energy_measurements=True,
        supports_report_frequency=True,
        supports_relay_poll=True,
    ),
    SW_RLY01: DeviceProfile(
        type=SW_RLY01,
        model="SW-RLY01",
        default_name_prefix="ELTEX SW-RLY01",
        relay_channels=(0, 1),
        supports_relay_poll=True,
        availability_expires_without_reports=False,
    ),
}


def get_device_profile(device_type: str) -> DeviceProfile:
    """Return the capabilities for *device_type*."""
    return PROFILES[device_type]


def relay_field(device_type: str, channel: int) -> str | None:
    """Return the normalized relay-state field for a native channel."""
    if device_type == SW_PLG01 and channel == 0:
        return "relay"
    if device_type == SW_RLY01 and channel in (0, 1):
        return f"relay_{channel + 1}"
    return None
