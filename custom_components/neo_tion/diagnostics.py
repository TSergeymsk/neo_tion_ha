"""Diagnostics support for Neo Tion."""
from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_PASSWORD, mask_secrets


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data

    entry_data = dict(entry.data)
    if CONF_PASSWORD in entry_data:
        entry_data[CONF_PASSWORD] = "***"

    return {
        "entry_data": entry_data,
        "last_update_success": coordinator.last_update_success,
        "last_exception": (
            mask_secrets(coordinator.last_exception)
            if coordinator.last_exception
            else None
        ),
        "devices": coordinator.data,
    }