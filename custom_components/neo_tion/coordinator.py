"""Data update coordinator for neo_tion."""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import requests
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from tion import Breezer, MagicAir, TionApi

from .const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


def _resolve_interval(entry: ConfigEntry) -> int:
    """Effective interval: options > data > default."""
    return int(
        entry.options.get(
            CONF_SCAN_INTERVAL,
            entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
    )


def _create_tion_api(email: str, password: str) -> TionApi:
    """Create TionApi tolerating minor signature drift between versions."""
    try:
        return TionApi(
            email,
            password,
            auth_fname=None,
            min_update_interval_sec=10,
        )
    except TypeError:
        return TionApi(email, password)


class NeoTionCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Polls the Tion cloud and normalizes data for entities."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        interval = _resolve_interval(entry)
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=(
                timedelta(seconds=interval) if interval > 0 else None
            ),
        )
        self.entry = entry
        self._api: TionApi | None = None
        self._devices: dict[str, Breezer | MagicAir] = {}
        self._last_nonzero_speed: dict[str, int] = {}
        self.last_error: str | None = None

    # --- Interval control (called from the options listener) ------------
    @callback
    def set_update_interval(self, seconds: int) -> None:
        """Apply a new interval without recreating the coordinator.

        seconds == 0 disables periodic polling (update_interval = None).
        Callers must trigger one refresh afterwards so the new schedule
        takes effect immediately (see __init__.py options listener).
        """
        if seconds > 0:
            self.update_interval = timedelta(seconds=seconds)
        else:
            self.update_interval = None

    # --- Accessors used by entities -------------------------------------
    def get_device(self, guid: str) -> Breezer | MagicAir | None:
        return self._devices.get(guid)

    def record_last_nonzero_speed(self, guid: str, speed: int) -> None:
        if speed > 0:
            self._last_nonzero_speed[guid] = speed

    def get_last_nonzero_speed(self, guid: str) -> int:
        return self._last_nonzero_speed.get(guid, 3)

    # --- Update cycle ---------------------------------------------------
    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            return await self.hass.async_add_executor_job(self._fetch_data_sync)
        except requests.exceptions.RequestException as err:
            self.last_error = str(err)
            raise UpdateFailed(str(err)) from err
        except UpdateFailed as err:
            self.last_error = str(err)
            raise
        except Exception as err:
            self.last_error = str(err)
            raise UpdateFailed(str(err)) from err

    def _fetch_data_sync(self) -> dict[str, dict[str, Any]]:
        if self._api is None:
            self._api = _create_tion_api(
                self.entry.data[CONF_EMAIL],
                self.entry.data[CONF_PASSWORD],
            )

        if not self._api.get_data(force=True):
            raise UpdateFailed("Failed to fetch data from Tion cloud")

        result: dict[str, dict[str, Any]] = {}

        # --- Breezers ---------------------------------------------------
        for device in self._api.get_devices(type="breezer"):
            if not isinstance(device, Breezer):
                continue
            device.load(force=False)

            guid = device.guid
            self._devices[guid] = device

            zone_mode: str | None = None
            if device.zone is not None:
                try:
                    device.zone.load(force=False)
                    zone_mode = device.zone.mode
                except Exception as err:  # noqa: BLE001
                    _LOGGER.debug("Zone load failed for %s: %s", guid, err)

            speed = device.speed or 0
            if speed > 0:
                self._last_nonzero_speed[guid] = speed

            result[guid] = {
                "device_type": "breezer",
                "name": device.name,
                "is_on": device.is_on,
                "speed": speed,
                "t_set": device.t_set,
                "heater_enabled": device.heater_enabled,
                "gate": device.gate,
                "t_in": device.t_in,
                "t_out": device.t_out,
                "filter_need_replace": device.filter_need_replace,
                "zone_mode": zone_mode,
                "speed_min_set": device.speed_min_set,
                "speed_max_set": device.speed_max_set,
                "t_min": device.t_min,
                "t_max": device.t_max,
                "speed_limit": device.speed_limit,
                "last_nonzero_speed": self.get_last_nonzero_speed(guid),
            }

        # --- MagicAir sensors ------------------------------------------
        for device in self._api.get_devices(type="co2"):
            if not isinstance(device, MagicAir):
                continue
            device.load(force=False)
            guid = device.guid
            self._devices[guid] = device
            result[guid] = {
                "device_type": "magicair",
                "name": device.name,
                "co2": device.co2,
                "temperature": device.temperature,
                "humidity": device.humidity,
            }

        self.last_error = None
        return result