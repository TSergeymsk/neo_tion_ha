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
    CLOUD_AUTH_RETRY_THRESHOLD,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class _TionAuthError(Exception):
    """Cloud rejected credentials (401/403 or equivalent).

    Distinct from `_TionNetworkError` — the caller (config flow or
    coordinator) uses this to decide whether to show a re-auth prompt.
    """


class _TionNetworkError(Exception):
    """Cloud unreachable / timed out / 5xx."""


def _resolve_interval(entry: ConfigEntry) -> int:
    """Effective interval: options > data > default."""
    return int(
        entry.options.get(
            CONF_SCAN_INTERVAL,
            entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
    )


def _classify_request_error(
    err: requests.exceptions.RequestException,
) -> type[Exception]:
    """Return `_TionAuthError` for 401/403, `_TionNetworkError` otherwise.

    This is the only place where we can distinguish auth-failure from
    network-failure given `tion`'s API: the library swallows HTTP errors
    and returns False from `get_data`. The only signals available are
    exceptions propagated from `requests` (if the library doesn't catch
    them) and — as a fallback — our own reachability probe.
    """
    response = getattr(err, "response", None)
    status = getattr(response, "status_code", None)
    if status in (401, 403):
        return _TionAuthError
    return _TionNetworkError


def _cloud_reachable() -> bool:
    """Quick reachability probe used only to disambiguate failures.

    Returns True if `api2.magicair.tion.ru` responds with any HTTP code
    below 500 within 5 seconds. Never raises.
    """
    try:
        r = requests.head("https://api2.magicair.tion.ru/", timeout=5)
        return r.status_code < 500
    except Exception:  # noqa: BLE001
        return False


def _create_tion_api(email: str, password: str) -> TionApi:
    """Create TionApi tolerating minor signature drift between versions.

    Raises `_TionAuthError` if the library surfaces 401/403 directly,
    `_TionNetworkError` for other HTTP errors (the caller decides).
    """
    kwargs = dict(auth_fname=None, min_update_interval_sec=10)

    try:
        try:
            return TionApi(email, password, **kwargs)
        except TypeError:
            # Older/newer signature without kwargs
            return TionApi(email, password)
    except requests.exceptions.HTTPError as err:
        raise _classify_request_error(err)(str(err)) from err
    except requests.exceptions.RequestException as err:
        raise _TionNetworkError(str(err)) from err


class NeoTionCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Polls the Tion cloud and normalizes data for entities.

    Owns the per-entry `asyncio.Lock` that serializes cloud I/O between
    the polling loop and entity service calls.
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
        self._lock = asyncio.Lock()

        # Re-auth bookkeeping.
        self._consecutive_failures = 0
        self._reauth_initiated = False

    @property
    def lock(self) -> asyncio.Lock:
        """Lock covering cloud I/O on this config entry's devices."""
        return self._lock

    # --- Interval control -----------------------------------------------
    @callback
    def set_update_interval(self, seconds: int) -> None:
        """Apply a new interval without recreating the coordinator."""
        if seconds > 0:
            self.update_interval = timedelta(seconds=seconds)
        else:
            self.update_interval = None

    # --- Accessors ------------------------------------------------------
    def get_device(self, guid: str) -> Breezer | MagicAir | None:
        return self._devices.get(guid)

    def record_last_nonzero_speed(self, guid: str, speed: int) -> None:
        if speed > 0:
            self._last_nonzero_speed[guid] = speed

    def get_last_nonzero_speed(self, guid: str) -> int:
        return self._last_nonzero_speed.get(guid, 3)

    # --- Update cycle ---------------------------------------------------
    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        async with self._lock:
            try:
                result = await self.hass.async_add_executor_job(
                    self._fetch_data_sync
                )
            except _TionAuthError as err:
                # Definitive auth failure — HA opens reauth automatically.
                self.last_error = str(err)
                self._consecutive_failures += 1
                self._reauth_initiated = True
                raise ConfigEntryAuthFailed(str(err)) from err
            except _TionNetworkError as err:
                self.last_error = str(err)
                self._register_failure_and_maybe_reauth(err)
                raise UpdateFailed(str(err)) from err
            except requests.exceptions.RequestException as err:
                self.last_error = str(err)
                self._register_failure_and_maybe_reauth(err)
                raise UpdateFailed(str(err)) from err
            except UpdateFailed as err:
                self.last_error = str(err)
                self._register_failure_and_maybe_reauth(err)
                raise
            except Exception as err:  # noqa: BLE001
                self.last_error = str(err)
                _LOGGER.warning(
                    "Unexpected failure during cloud poll: %r", err
                )
                self._register_failure_and_maybe_reauth(err)
                raise UpdateFailed(str(err)) from err

            # Success — reset bookkeeping.
            self._consecutive_failures = 0
            self._reauth_initiated = False
            self.last_error = None
            return result

    def _register_failure_and_maybe_reauth(self, err: Exception) -> None:
        """Track consecutive failures; trigger re-auth at threshold.

        Only used for failures we could not definitively classify as
        auth. If `CLOUD_AUTH_RETRY_THRESHOLD` consecutive failures occur,
        we ask HA to open the re-auth flow once (the user may still have
        a network problem, in which case they will close the dialog and
        retry later; without this call there would be no UI path at all).
        """
        self._consecutive_failures += 1
        if self._consecutive_failures < CLOUD_AUTH_RETRY_THRESHOLD:
            return
        if self._reauth_initiated:
            return
        self._reauth_initiated = True
        _LOGGER.warning(
            "%d consecutive cloud poll failures for %s — initiating re-auth "
            "(last error: %s)",
            self._consecutive_failures,
            self.entry.title,
            err,
        )
        try:
            self.entry.async_start_reauth(self.hass)
        except Exception as reauth_err:  # noqa: BLE001
            _LOGGER.warning(
                "Failed to initiate re-auth flow: %s", reauth_err
            )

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

        _LOGGER.debug("CLOUD REQUEST: get_data(force=True)")
        started = time.monotonic()
        try:
            ok = self._api.get_data(force=True)
        except requests.exceptions.HTTPError as err:
            # Library surfaced the HTTP error — we can classify.
            raise _classify_request_error(err)(str(err)) from err
        except requests.exceptions.RequestException as err:
            raise _TionNetworkError(str(err)) from err

        elapsed = time.monotonic() - started
        _LOGGER.debug(
            "CLOUD RESPONSE: get_data(force=True) -> %s in %.3fs",
            ok,
            elapsed,
        )

        if not ok:
            # `tion` returns False for auth failures AND network errors.
            # Best-effort disambiguation: if the cloud is reachable, treat
            # as auth failure; otherwise as network.
            if _cloud_reachable():
                _LOGGER.warning(
                    "Cloud get_data failed while cloud is reachable — "
                    "treating as auth failure"
                )
                raise _TionAuthError(
                    "Cloud rejected credentials (get_data returned False "
                    "while cloud is reachable)"
                )
            raise _TionNetworkError(
                "Failed to fetch data from Tion cloud (network unreachable)"
            )

        result: dict[str, dict[str, Any]] = {}

        # --- Breezers ---------------------------------------------------
        try:
            breezers = self._api.get_devices(type="breezer")
        except TypeError:
            breezers = self._api.get_devices()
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
        try:
            magicairs = self._api.get_devices(type="co2")
        except TypeError:
            magicairs = self._api.get_devices()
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

        return result