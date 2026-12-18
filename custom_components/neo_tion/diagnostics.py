"""Diagnostics support for neo_tion.

Standard HA diagnostics platform. Provides read-only debug info that
users can download from the integration card. Never includes credentials.
Device fields are filtered through an explicit whitelist — if `tion`
ever starts returning a token or password inside a device dict, it
will not leak into the downloaded diagnostics.
"""
from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_SCAN_INTERVAL
from .coordinator import NeoTionCoordinator

# Explicit whitelist of device fields safe to include in diagnostics.
# Anything not listed here is dropped — defensive against future
# library fields containing sensitive data.
_ALLOWED_DEVICE_FIELDS: frozenset[str] = frozenset(
    {
        "device_type",
        "name",
        # breezer fields
        "is_on",
        "speed",
        "t_set",
        "heater_enabled",
        "gate",
        "t_in",
        "t_out",
        "filter_need_replace",
        "zone_mode",
        "zone_guid",
        "target_co2",
        "speed_min_set",
        "speed_max_set",
        "t_min",
        "t_max",
        "speed_limit",
        "last_nonzero_speed",
        # magicair fields
        "co2",
        "temperature",
        "humidity",
    }
)


def _filter_devices(
    data: dict[str, dict[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    if not data:
        return {}
    return {
        guid: {
            key: value
            for key, value in device.items()
            if key in _ALLOWED_DEVICE_FIELDS
        }
        for guid, device in data.items()
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator: NeoTionCoordinator | None = getattr(
        entry, "runtime_data", None
    )

    if coordinator is None:
        return {"error": "coordinator not initialized"}

    # Credentials (email/password) live in entry.data and are deliberately
    # excluded. `devices` is whitelist-filtered above.
    return {
        "entry": {
            "title": entry.title,
            "scan_interval_effective": entry.options.get(
                CONF_SCAN_INTERVAL,
                entry.data.get(CONF_SCAN_INTERVAL),
            ),
            "has_options": bool(entry.options),
        },
        "coordinator": {
            "last_error": coordinator.last_error,
            "update_interval": (
                str(coordinator.update_interval)
                if coordinator.update_interval is not None
                else None
            ),
            "last_update_success": coordinator.last_update_success,
            "device_count": len(coordinator.data or {}),
        },
        "devices": _filter_devices(coordinator.data),
    }