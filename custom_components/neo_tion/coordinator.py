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
    CLOUD_BACKOFF_MAX_INTERVAL,
    CLOUD_BACKOFF_MAX_MULTIPLIER,
    CLOUD_IO_TIMEOUT,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .probe import probe_cloud_auth

_LOGGER = logging.getLogger(__name__)


class _TionAuthError(Exception):
    """Cloud rejected credentials."""


class _TionNetworkError(Exception):
    """Cloud unreachable / timed out / 5xx."""


class _TionRateLimitedError(Exception):
    """Cloud returned 429 Too Many Requests."""

    def __init__(self, detail: str, retry_after: int | None = None) -> None:
        super().__init__(detail)
        self.retry_after = retry_after


def _resolve_interval(entry: ConfigEntry) -> int:
    """Effective interval: options > data > default."""
    return int(
        entry.options.get(
            CONF_SCAN_INTERVAL,
            entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
    )


def _mask_email(email: str | None) -> str:
    """Mask email for logging: 'a***@domain.com' or '***'."""
    if not email or "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    if len(local) <= 1:
        return f"*@{domain}"
    return f"{local[0]}***@{domain}"


def _classify_request_error(
    err: requests.exceptions.RequestException,
) -> type[Exception]:
    """Return error class matching HTTP status.

    401/403 → `_TionAuthError`
    429      → `_TionRateLimitedError`
    else     → `_TionNetworkError`
    """
    response = getattr(err, "response", None)
    status = getattr(response, "status_code", None)
    if status in (401, 403):
        return _TionAuthError
    if status == 429:
        return _TionRateLimitedError
    return _TionNetworkError


def _create_tion_api(email: str, password: str) -> TionApi:
    """Create TionApi tolerating minor signature drift between versions.

    Per Phase 0: the constructor is silent on auth/network failures and
    sets `api.authorization = None` in both cases. The caller must probe.
    """
    kwargs = dict(auth_fname=None, min_update_interval_sec=10)

    try:
        try:
            api = TionApi(email, password, **kwargs)
        except TypeError:
            # Older/newer signature without kwargs.
            api = TionApi(email, password)
    except requests.exceptions.HTTPError as err:
        raise _classify_request_error(err)(str(err)) from err
    except requests.exceptions.RequestException as err:
        raise _TionNetworkError(str(err)) from err

    if getattr(api, "authorization", None) is None:
        _LOGGER.debug(
            "TionApi created but api.authorization is None — "
            "the library swallowed an auth/network failure; "
            "the upcoming get_data() + probe will classify it"
        )
    return api


def _load_device(device) -> None:
    """Call `device.load(force=False)` with signature fallback.

    Handles older `tion` versions whose `load()` does not accept `force`.
    """
    try:
        device.load(force=False)
    except TypeError:
        device.load()


def _load_zone(zone) -> None:
    """Call `zone.load(force=False)` with signature fallback."""
    try:
        zone.load(force=False)
    except TypeError:
        zone.load()


def _safe_attr(obj: Any, name: str, default: Any = None) -> Any:
    """Read an attribute defensively.

    `getattr(obj, name, default)` catches `AttributeError` on missing
    attributes but does NOT catch exceptions raised by `@property`
    getters. Here we wrap the whole read in `try/except Exception` —
    a broken property no longer sinks the whole device; the field
    just becomes `default` and a debug line is logged.
    """
    try:
        return getattr(obj, name, default)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug(
            "Failed to read %s.%s: %s",
            type(obj).__name__,
            name,
            err,
        )
        return default


def remove_entities_for_guids(
    hass: HomeAssistant, entry: ConfigEntry, guids: set[str]
) -> None:
    """Remove all entities registered for the given device guids.

    Called from platform listeners when a device disappears from the
    account. `entity_registry.async_remove` removes the entity from the
    registry and from its platform; unique_id prefix is used to match
    entities (guid appears in unique_id per entity-naming convention).
    """
    if not guids:
        return
    from homeassistant.helpers import entity_registry as er  # local import

    ent_reg = er.async_get(hass)
    prefixes = tuple(f"{DOMAIN}_{guid}_" for guid in guids)

    for entity in list(ent_reg.entities.values()):
        if entity.platform != DOMAIN:
            continue
        if entity.config_entry_id != entry.entry_id:
            continue
        if entity.unique_id.startswith(prefixes):
            _LOGGER.debug(
                "Removing entity %s (unique_id=%s) — device guid gone",
                entity.entity_id,
                entity.unique_id,
            )
            ent_reg.async_remove(entity.entity_id)


class NeoTionCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Polls the Tion cloud and normalizes data for entities.

    Also owns the device-level lock that serializes cloud I/O between
    the polling loop and entity service calls. The `tion` library
    mutates live objects (setattr + send) with no internal
    synchronisation, so concurrent reads (`device.load`) and writes
    (`setattr` + `send`) on the same object would interleave
    `setattr`-ed values with fresh cloud data. A single asyncio.Lock
    per config entry serializes both paths.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._configured_interval = _resolve_interval(entry)
        self._backoff_multiplier = 1

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=(
                timedelta(seconds=self._configured_interval)
                if self._configured_interval > 0
                else None
            ),
        )
        self.entry = entry
        self._api: TionApi | None = None
        self._devices: dict[str, Breezer | MagicAir] = {}
        self._last_nonzero_speed: dict[str, int] = {}
        self._last_nonzero_speed_min: dict[str, int] = {}
        self._last_nonzero_speed_max: dict[str, int] = {}
        self.last_error: str | None = None
        self._lock = asyncio.Lock()

        self._consecutive_failures = 0
        self._reauth_initiated = False

    @property
    def lock(self) -> asyncio.Lock:
        """Lock covering any cloud I/O on this config entry's devices.

        Callers must release before triggering a coordinator refresh —
        `_async_update_data` itself takes this lock, so holding it while
        awaiting `async_refresh()` would deadlock.
        """
        return self._lock

    # --- Interval control -----------------------------------------------
    @callback
    def set_update_interval(self, seconds: int) -> None:
        """Apply a new interval without recreating the coordinator.

        seconds == 0 disables periodic polling (update_interval = None).
        Resets any active rate-limit backoff — a user-configured value
        always takes immediate effect.
        """
        self._configured_interval = int(seconds)
        self._backoff_multiplier = 1
        if self._configured_interval > 0:
            self.update_interval = timedelta(
                seconds=self._configured_interval
            )
        else:
            self.update_interval = None

    # --- Accessors ------------------------------------------------------
    def get_device(self, guid: str) -> Breezer | MagicAir | None:
        """Return the live library object for a guid (for send())."""
        return self._devices.get(guid)

    def record_last_nonzero(
        self,
        guid: str,
        *,
        speed: int | None = None,
        speed_min_set: int | None = None,
        speed_max_set: int | None = None,
    ) -> None:
        """Remember last non-zero values for later `turn_on` restore.

        Only positive values are remembered — zero means "explicitly
        cleared" (e.g. by `turn_off`) and must not overwrite a previous
        non-zero value.
        """
        if speed is not None and speed > 0:
            self._last_nonzero_speed[guid] = speed
        if speed_min_set is not None and speed_min_set > 0:
            self._last_nonzero_speed_min[guid] = speed_min_set
        if speed_max_set is not None and speed_max_set > 0:
            self._last_nonzero_speed_max[guid] = speed_max_set

    def get_last_nonzero_speed(self, guid: str) -> int:
        return self._last_nonzero_speed.get(guid, 3)

    def get_last_nonzero_speed_min(self, guid: str) -> int | None:
        return self._last_nonzero_speed_min.get(guid)

    def get_last_nonzero_speed_max(self, guid: str) -> int | None:
        return self._last_nonzero_speed_max.get(guid)

    # --- Update cycle ---------------------------------------------------
    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        # Take the device lock around the whole cloud poll — see class
        # docstring for rationale.
        async with self._lock:
            try:
                result = await asyncio.wait_for(
                    self.hass.async_add_executor_job(
                        self._fetch_data_sync
                    ),
                    timeout=CLOUD_IO_TIMEOUT,
                )
            except asyncio.TimeoutError as err:
                self.last_error = "Cloud I/O timeout"
                _LOGGER.warning(
                    "Cloud poll timed out after %.1fs",
                    CLOUD_IO_TIMEOUT,
                )
                # Note: the executor job is NOT cancellable; it will
                # finish in the background. The lock is released via
                # `async with` exit, so a new poll can start. `tion`
                # itself uses wait_for_task(5s) for send(), so a truly
                # hung thread should resolve shortly after.
                self._register_failure_and_maybe_reauth(err)
                raise UpdateFailed("Cloud I/O timeout") from err
            except _TionAuthError as err:
                self.last_error = str(err)
                self._consecutive_failures += 1
                self._reauth_initiated = True
                raise ConfigEntryAuthFailed(str(err)) from err
            except _TionRateLimitedError as err:
                # Rate-limited — bump the polling interval via backoff,
                # but do NOT count toward re-auth threshold (this is not
                # an auth failure).
                self.last_error = (
                    f"Rate limited by cloud "
                    f"(retry_after={err.retry_after})"
                    if err.retry_after is not None
                    else str(err)
                )
                _LOGGER.warning(
                    "Cloud rate-limited the poll (retry_after=%s)",
                    err.retry_after,
                )
                self._apply_backoff(err.retry_after)
                raise UpdateFailed(str(err)) from err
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
                    "Unexpected failure during cloud poll: %r",
                    err,
                    exc_info=True,
                )
                self._register_failure_and_maybe_reauth(err)
                raise UpdateFailed(str(err)) from err

            # Success — reset failure & backoff bookkeeping.
            if self._backoff_multiplier > 1:
                _LOGGER.info(
                    "Cloud recovered — restoring polling interval to %ds",
                    self._configured_interval,
                )
            self._backoff_multiplier = 1
            if self._configured_interval > 0:
                self.update_interval = timedelta(
                    seconds=self._configured_interval
                )
            else:
                self.update_interval = None
            self._consecutive_failures = 0
            self._reauth_initiated = False
            self.last_error = None
            return result

    def _apply_backoff(self, retry_after: int | None) -> None:
        """Extend polling interval on 429.

        * Retry-After header, if present, is respected (as a floor).
        * Otherwise the interval doubles per consecutive 429.
        * Capped at `CLOUD_BACKOFF_MAX_MULTIPLIER × configured` and at
          `CLOUD_BACKOFF_MAX_INTERVAL` seconds.
        * If periodic polling is disabled (`_configured_interval == 0`),
          no backoff is applied — user is driving refreshes manually.
        """
        if self._configured_interval <= 0:
            _LOGGER.warning(
                "Cloud rate-limited a manual refresh, but periodic "
                "polling is disabled — no backoff applied"
            )
            return

        self._backoff_multiplier = min(
            self._backoff_multiplier * 2, CLOUD_BACKOFF_MAX_MULTIPLIER
        )
        base = max(
            self._configured_interval,
            retry_after or 0,
        )
        new_interval = min(
            base * self._backoff_multiplier,
            CLOUD_BACKOFF_MAX_INTERVAL,
        )
        self.update_interval = timedelta(seconds=new_interval)
        _LOGGER.warning(
            "Backing off polling to %ds "
            "(configured %ds, multiplier ×%d, retry_after=%s)",
            new_interval,
            self._configured_interval,
            self._backoff_multiplier,
            retry_after,
        )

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
            "%d consecutive cloud poll failures for %s — initiating "
            "re-auth (last error: %s)",
            self._consecutive_failures,
            _mask_email(self.entry.title),
            err,
        )
        try:
            self.entry.async_start_reauth(self.hass)
        except Exception as reauth_err:  # noqa: BLE001
            _LOGGER.warning(
                "Failed to initiate re-auth flow: %s", reauth_err
            )

    def _cleanup_stale(self, result: dict[str, dict[str, Any]]) -> None:
        """Drop cached state for guids no longer present in cloud data."""
        current_guids = set(result.keys())

        stale_devices = set(self._devices) - current_guids
        if stale_devices:
            _LOGGER.debug(
                "Dropping _devices entries for disappeared guids: %s",
                stale_devices,
            )
            for guid in stale_devices:
                self._devices.pop(guid, None)

        stale_last_nonzero = (
            set(self._last_nonzero_speed)
            | set(self._last_nonzero_speed_min)
            | set(self._last_nonzero_speed_max)
        ) - current_guids
        if stale_last_nonzero:
            _LOGGER.debug(
                "Dropping _last_nonzero_* for disappeared guids: %s",
                stale_last_nonzero,
            )
            for guid in stale_last_nonzero:
                self._last_nonzero_speed.pop(guid, None)
                self._last_nonzero_speed_min.pop(guid, None)
                self._last_nonzero_speed_max.pop(guid, None)

    def _fetch_data_sync(self) -> dict[str, dict[str, Any]]:
        if self._api is None:
            _LOGGER.debug(
                "Initializing TionApi (email=%s)",
                _mask_email(self.entry.data[CONF_EMAIL]),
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
            # Per Phase 0: `get_data() == False` on BOTH auth and network
            # failure. Probe cloud reachability to classify.
            probe = probe_cloud_auth()
            _LOGGER.warning(
                "Cloud get_data failed; probe=%s detail=%r",
                probe.status,
                probe.detail,
            )
            if probe.status == "auth":
                raise _TionAuthError(
                    f"Cloud rejected credentials ({probe.detail})"
                )
            if probe.status == "rate_limited":
                raise _TionRateLimitedError(
                    f"Rate limited by cloud ({probe.detail})",
                    retry_after=probe.retry_after,
                )
            raise _TionNetworkError(
                f"Failed to fetch data from Tion cloud ({probe.detail})"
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

            # Per-device try/except: one bad device must not stop the
            # whole poll. Log warning (visible at default level) so the
            # offending device is identifiable.
            try:
                _load_device(device)

                # guid is required for keying — skip the whole device if
                # it's missing. All other fields are read via _safe_attr
                # so a missing attribute becomes None instead of raising.
                guid = _safe_attr(device, "guid")
                if not guid:
                    _LOGGER.warning(
                        "Breezer without guid — skipping: %r", device
                    )
                    continue

                self._devices[guid] = device

                zone = _safe_attr(device, "zone")
                zone_mode: str | None = None
                zone_guid: str | None = None
                target_co2: int | None = None
                if zone is not None:
                    try:
                        _load_zone(zone)
                        zone_mode = _safe_attr(zone, "mode")
                        target_co2 = _safe_attr(zone, "target_co2")
                        zone_guid = _safe_attr(zone, "guid")
                    except Exception as err:  # noqa: BLE001
                        _LOGGER.debug(
                            "Zone load failed for %s: %s",
                            guid,
                            err,
                            exc_info=True,
                        )

                name = _safe_attr(device, "name")
                is_on = _safe_attr(device, "is_on")
                speed_raw = _safe_attr(device, "speed")
                speed = speed_raw if speed_raw is not None else 0
                speed_min_set = _safe_attr(device, "speed_min_set")
                speed_max_set = _safe_attr(device, "speed_max_set")
                speed_limit = _safe_attr(device, "speed_limit")
                t_set = _safe_attr(device, "t_set")
                t_in = _safe_attr(device, "t_in")
                t_out = _safe_attr(device, "t_out")
                t_min = _safe_attr(device, "t_min")
                t_max = _safe_attr(device, "t_max")
                heater_enabled = _safe_attr(device, "heater_enabled")
                gate = _safe_attr(device, "gate")
                filter_need_replace = _safe_attr(
                    device, "filter_need_replace"
                )

                self.record_last_nonzero(
                    guid,
                    speed=speed,
                    speed_min_set=speed_min_set,
                    speed_max_set=speed_max_set,
                )

                _LOGGER.debug(
                    "BREEZER %r (%s): "
                    "is_on=%s speed=%s speed_min_set=%s speed_max_set=%s "
                    "speed_limit=%s t_set=%s t_in=%s t_out=%s "
                    "heater_enabled=%s gate=%s "
                    "zone_mode=%s zone_guid=%s target_co2=%s "
                    "filter_need_replace=%s",
                    name,
                    guid,
                    is_on,
                    speed,
                    speed_min_set,
                    speed_max_set,
                    speed_limit,
                    t_set,
                    t_in,
                    t_out,
                    heater_enabled,
                    gate,
                    zone_mode,
                    zone_guid,
                    target_co2,
                    filter_need_replace,
                )

                result[guid] = {
                    "device_type": "breezer",
                    "name": name,
                    "is_on": is_on,
                    "speed": speed,
                    "t_set": t_set,
                    "heater_enabled": heater_enabled,
                    "gate": gate,
                    "t_in": t_in,
                    "t_out": t_out,
                    "filter_need_replace": filter_need_replace,
                    "zone_mode": zone_mode,
                    "zone_guid": zone_guid,
                    "target_co2": target_co2,
                    "speed_min_set": speed_min_set,
                    "speed_max_set": speed_max_set,
                    "t_min": t_min,
                    "t_max": t_max,
                    "speed_limit": speed_limit,
                    "last_nonzero_speed": self.get_last_nonzero_speed(
                        guid
                    ),
                }
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning(
                    "Failed to load breezer %s: %s",
                    _safe_attr(device, "guid", "<unknown>"),
                    err,
                    exc_info=True,
                )
                continue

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

            try:
                _load_device(device)

                guid = _safe_attr(device, "guid")
                if not guid:
                    _LOGGER.warning(
                        "MagicAir without guid — skipping: %r", device
                    )
                    continue

                self._devices[guid] = device

                name = _safe_attr(device, "name")
                co2 = _safe_attr(device, "co2")
                temperature = _safe_attr(device, "temperature")
                humidity = _safe_attr(device, "humidity")

                _LOGGER.debug(
                    "MAGICAIR %r (%s): co2=%s temperature=%s humidity=%s",
                    name,
                    guid,
                    co2,
                    temperature,
                    humidity,
                )

                result[guid] = {
                    "device_type": "magicair",
                    "name": name,
                    "co2": co2,
                    "temperature": temperature,
                    "humidity": humidity,
                }
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning(
                    "Failed to load MagicAir %s: %s",
                    _safe_attr(device, "guid", "<unknown>"),
                    err,
                    exc_info=True,
                )
                continue

        _LOGGER.debug(
            "Cloud poll complete: %d device(s) total "
            "(%d breezer, %d MagicAir)",
            len(result),
            len(breezers),
            len(magicairs),
        )

        # Drop cached state for devices that disappeared since last poll.
        self._cleanup_stale(result)

        return result