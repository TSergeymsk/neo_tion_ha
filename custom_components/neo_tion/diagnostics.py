"""Diagnostics support for neo_tion.

Standard HA diagnostics platform. Provides read-only debug info that
users can download from the integration card. Never includes credentials.
"""
from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_SCAN_INTERVAL
from .coordinator import NeoTionCoordinator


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
    # excluded. Devices dict only contains normalized, non-sensitive fields.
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
        "devices": coordinator.data or {},
    }