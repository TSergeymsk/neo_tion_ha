"""Data update coordinator for neo_tion."""
from __future__ import annotations

import asyncio
import logging
import time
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
    """Polls the Tion cloud and normalizes data for entities.

    Also owns the device-level lock that serializes cloud I/O between
    the polling loop and entity service calls. The `tion` library mutates
    live objects (setattr + send) with no internal synchronisation, so
    concurrent reads (`device.load`) and writes (`setattr` + `send`) on
    the same object would interleave `setattr`-ed values with fresh cloud
    data. A single asyncio.Lock per config entry serializes both paths.
    """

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
        # Serializes cloud I/O between polling (load) and services
        # (setattr + send) on the shared live `tion` objects.
        self._lock = asyncio.Lock()

    @property
    def lock(self) -> asyncio.Lock:
        """Lock covering any cloud I/O on this config entry's devices.

        Callers must release before triggering a coordinator refresh —
        `_async_update_data` itself takes this lock, so holding it while
        awaiting `async_refresh()` would deadlock.
        """
        return self._lock

    # --- Interval control (called from the options listener) ------------
    @callback
    def set_update_interval(self, seconds: int) -> None:
        """Apply a new interval without recreating the coordinator."""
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
        # Take the device lock around the whole cloud poll — see class
        # docstring for rationale.
        async with self._lock:
            try:
                return await self.hass.async_add_executor_job(
                    self._fetch_data_sync
                )
            except requests.exceptions.RequestException as err:
                self.last_error = str(err)
                _LOGGER.debug(
                    "HTTP-level failure during cloud poll: %s", err
                )
                raise UpdateFailed(str(err)) from err
            except UpdateFailed as err:
                self.last_error = str(err)
                raise
            except Exception as err:
                self.last_error = str(err)
                _LOGGER.debug(
                    "Unexpected failure during cloud poll: %r", err
                )
                raise UpdateFailed(str(err)) from err

    def _fetch_data_sync(self) -> dict[str, dict[str, Any]]:
        if self._api is None:
            _LOGGER.debug(
                "Initializing TionApi (email=%s)",
                self.entry.data[CONF_EMAIL],
            )
            self._api = _create_tion_api(
                self.entry.data[CONF_EMAIL],
                self.entry.data[CONF_PASSWORD],
            )

        # --- Cloud request: get_data(force=True) -------------------------
        _LOGGER.debug("CLOUD REQUEST: get_data(force=True)")
        started = time.monotonic()
        ok = self._api.get_data(force=True)
        elapsed = time.monotonic() - started
        _LOGGER.debug(
            "CLOUD RESPONSE: get_data(force=True) -> %s in %.3fs",
            ok,
            elapsed,
        )
        if not ok:
            raise UpdateFailed("Failed to fetch data from Tion cloud")

        result: dict[str, dict[str, Any]] = {}

        # --- Breezers ---------------------------------------------------
        breezers = self._api.get_devices(type="breezer")
        _LOGGER.debug(
            "CLOUD RESPONSE: get_devices(type='breezer') -> %d object(s)",
            len(breezers),
        )
        for device in breezers:
            if not isinstance(device, Breezer):
                continue

            device.load(force=False)

            guid = device.guid
            self._devices[guid] = device

            zone = getattr(device, "zone", None)
            zone_mode: str | None = None
            zone_guid: str | None = None
            target_co2: int | None = None
            if zone is not None:
                try:
                    zone.load(force=False)
                    zone_mode = zone.mode
                    target_co2 = zone.target_co2
                    zone_guid = zone.guid
                except Exception as err:  # noqa: BLE001
                    _LOGGER.debug(
                        "Zone load failed for %s: %s", guid, err
                    )

            speed = device.speed or 0
            if speed > 0:
                self._last_nonzero_speed[guid] = speed

            _LOGGER.debug(
                "BREEZER %r (%s): "
                "is_on=%s speed=%s speed_min_set=%s speed_max_set=%s "
                "speed_limit=%s t_set=%s t_in=%s t_out=%s "
                "heater_enabled=%s gate=%s "
                "zone_mode=%s zone_guid=%s target_co2=%s "
                "filter_need_replace=%s",
                device.name,
                guid,
                device.is_on,
                speed,
                device.speed_min_set,
                device.speed_max_set,
                device.speed_limit,
                device.t_set,
                device.t_in,
                device.t_out,
                device.heater_enabled,
                device.gate,
                zone_mode,
                zone_guid,
                target_co2,
                device.filter_need_replace,
            )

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
                "zone_guid": zone_guid,
                "target_co2": target_co2,
                "speed_min_set": device.speed_min_set,
                "speed_max_set": device.speed_max_set,
                "t_min": device.t_min,
                "t_max": device.t_max,
                "speed_limit": device.speed_limit,
                "last_nonzero_speed": self.get_last_nonzero_speed(guid),
            }

        # --- MagicAir sensors ------------------------------------------
        magicairs = self._api.get_devices(type="co2")
        _LOGGER.debug(
            "CLOUD RESPONSE: get_devices(type='co2') -> %d object(s)",
            len(magicairs),
        )
        for device in magicairs:
            if not isinstance(device, MagicAir):
                continue

            device.load(force=False)
            guid = device.guid
            self._devices[guid] = device

            _LOGGER.debug(
                "MAGICAIR %r (%s): co2=%s temperature=%s humidity=%s",
                device.name,
                guid,
                device.co2,
                device.temperature,
                device.humidity,
            )

            result[guid] = {
                "device_type": "magicair",
                "name": device.name,
                "co2": device.co2,
                "temperature": device.temperature,
                "humidity": device.humidity,
            }

        _LOGGER.debug(
            "Cloud poll complete: %d device(s) total (%d breezer, %d MagicAir)",
            len(result),
            len(breezers),
            len(magicairs),
        )

        self.last_error = None
        return result