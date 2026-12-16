"""The neo_tion integration."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import (
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .coordinator import NeoTionCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.CLIMATE,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
]

# External loggers we lift to DEBUG when the integration itself is at DEBUG.
# - `tion`              — library-level operation traces (auth, load, send)
# - `urllib3.connectionpool` — HTTP method / URL / status per request
_LIBRARY_LOGGERS = ("tion", "urllib3.connectionpool")


def _configure_library_debug_logging() -> None:
    """Mirror the integration's DEBUG flag onto the library loggers.

    Only touches loggers that were not explicitly configured by the user
    (level == NOTSET). If someone set `tion: info` in configuration.yaml,
    we respect that choice.

    Called from `async_setup_entry`. The library levels stay raised until
    HA is restarted — acceptable for a debug-only feature.
    """
    if not _LOGGER.isEnabledFor(logging.DEBUG):
        return
    for name in _LIBRARY_LOGGERS:
        lg = logging.getLogger(name)
        if lg.level == logging.NOTSET:
            lg.setLevel(logging.DEBUG)
            _LOGGER.debug("Raised %s logger to DEBUG", name)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up neo_tion from a config entry."""
    _configure_library_debug_logging()

    coordinator = NeoTionCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    async def _async_options_updated(
        hass: HomeAssistant, entry: ConfigEntry
    ) -> None:
        coord: NeoTionCoordinator | None = getattr(entry, "runtime_data", None)
        if coord is None:
            return
        seconds = int(
            entry.options.get(
                CONF_SCAN_INTERVAL,
                entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            )
        )
        coord.set_update_interval(seconds)
        await coord.async_request_refresh()

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)