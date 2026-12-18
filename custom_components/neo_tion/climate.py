"""Climate platform for neo_tion."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import voluptuous as vol
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import (
    AddEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CLOUD_IO_TIMEOUT,
    DOMAIN,
    GATE_TO_SWING,
    SWING_MODES,
    SWING_TO_GATE,
    ZONE_MODES,
)
from .coordinator import (
    NeoTionCoordinator,
    remove_entities_for_guids,
)

_LOGGER = logging.getLogger(__name__)


def _int_or_none(value: Any) -> int | None:
    """Convert to int without swallowing a legitimate 0."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _breezer_guids(coordinator: NeoTionCoordinator) -> set[str]:
    """Return set of breezer guids currently present in coordinator.data."""
    return {
        guid
        for guid, data in (coordinator.data or {}).items()
        if data.get("device_type") == "breezer"
    }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: NeoTionCoordinator = entry.runtime_data

    known_guids = _breezer_guids(coordinator)
    async_add_entities(
        NeoTionClimate(coordinator, guid) for guid in known_guids
    )

    def _handle_device_set_change() -> None:
        nonlocal known_guids
        current = _breezer_guids(coordinator)
        added = current - known_guids
        removed = known_guids - current

        if added:
            known_guids = known_guids | added
            _LOGGER.debug(
                "New breezer(s) discovered: %s — adding climate entities",
                added,
            )
            async_add_entities(
                NeoTionClimate(coordinator, guid) for guid in added
            )

        if removed:
            known_guids = known_guids - removed
            _LOGGER.debug(
                "Breezer(s) disappeared: %s — removing entities",
                removed,
            )
            remove_entities_for_guids(hass, entry, removed)

    entry.async_on_unload(
        coordinator.async_add_listener(_handle_device_set_change)
    )

    platform = async_get_current_platform()

    platform.async_register_entity_service(
        "set_zone",
        {
            vol.Optional("mode"): vol.Maybe(vol.In(ZONE_MODES)),
            vol.Optional("target_co2"): vol.Maybe(
                vol.All(vol.Coerce(int), vol.Range(min=400, max=2000))
            ),
        },
        "async_apply_set_zone",
    )

    platform.async_register_entity_service(
        "set_breezer",
        {
            vol.Optional("speed"): vol.Maybe(
                vol.All(vol.Coerce(int), vol.Range(min=0, max=6))
            ),
            vol.Optional("t_set"): vol.Maybe(
                vol.All(vol.Coerce(int), vol.Range(min=10, max=30))
            ),
            vol.Optional("heater_enabled"): vol.Maybe(cv.boolean),
            vol.Optional("gate"): vol.Maybe(
                vol.All(vol.Coerce(int), vol.In([0, 1, 2]))
            ),
            vol.Optional("speed_min_set"): vol.Maybe(
                vol.All(vol.Coerce(int), vol.Range(min=0, max=6))
            ),
            vol.Optional("speed_max_set"): vol.Maybe(
                vol.All(vol.Coerce(int), vol.Range(min=0, max=6))
            ),
        },
        "async_apply_set_breezer",
    )

    platform.async_register_entity_service(
        "force_refresh",
        {},
        "async_apply_force_refresh",
    )


class NeoTionClimate(CoordinatorEntity[NeoTionCoordinator], ClimateEntity):
    """Climate entity backed by a Tion Breezer."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.SWING_MODE
    )

    def __init__(self, coordinator: NeoTionCoordinator, guid: str) -> None:
        super().__init__(coordinator)
        self._guid = guid
        self._attr_unique_id = f"{DOMAIN}_{guid}_climate"

    # --- Identity --------------------------------------------------------
    @property
    def _data(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get(self._guid, {})

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._guid)},
            name=self._data.get("name"),
            manufacturer="Tion",
        )

    @property
    def available(self) -> bool:
        return super().available and bool(self._data)

    # --- Temperature -----------------------------------------------------
    @property
    def min_temp(self) -> float:
        value = self._data.get("t_min")
        return float(value) if value is not None else 10.0

    @property
    def max_temp(self) -> float:
        value = self._data.get("t_max")
        return float(value) if value is not None else 30.0

    @property
    def native_target_temperature(self) -> float | None:
        value = self._data.get("t_set")
        return float(value) if value is not None else None

    @property
    def native_current_temperature(self) -> float | None:
        # Exhaust temperature (`t_out`) is the air actually delivered
        # into the room — this is what the user "feels" as current
        # climate temperature. `t_in` (intake) is exposed separately as
        # `sensor.<prefix>_temperature_in`.
        value = self._data.get("t_out")
        return float(value) if value is not None else None

    # --- HVAC mode -------------------------------------------------------
    @property
    def hvac_modes(self) -> list[HVACMode]:
        return [HVACMode.OFF, HVACMode.FAN_ONLY]

    @property
    def hvac_mode(self) -> HVACMode:
        return HVACMode.FAN_ONLY if self._data.get("is_on") else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction | None:
        # `hvac_action` reflects heater state only — the breezer does not
        # publish whether the target temperature has been reached, so we
        # cannot distinguish "heating" from "idle". Documented limitation.
        if not self._data.get("is_on"):
            return HVACAction.OFF
        return (
            HVACAction.HEATING
            if self._data.get("heater_enabled")
            else HVACAction.FAN
        )

    # --- Fan / swing -----------------------------------------------------
    @property
    def fan_mode(self) -> str | None:
        speed = _int_or_none(self._data.get("speed"))
        if speed is None or speed <= 0:
            return None
        return str(speed)

    @property
    def fan_modes(self) -> list[str]:
        limit = _int_or_none(self._data.get("speed_limit"))
        if limit is None:
            limit = 6
        return [str(i) for i in range(1, limit + 1)]

    @property
    def swing_mode(self) -> str:
        gate = self._data.get("gate")
        if gate is None:
            return "indoor"
        return GATE_TO_SWING.get(gate, "indoor")

    @property
    def swing_modes(self) -> list[str]:
        return SWING_MODES

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "speed_min_set": self._data.get("speed_min_set"),
            "speed_max_set": self._data.get("speed_max_set"),
            "zone_mode": self._data.get("zone_mode"),
            "target_co2": self._data.get("target_co2"),
            "filter_need_replace": self._data.get("filter_need_replace"),
        }

    # --- Standard climate commands --------------------------------------
    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is None:
            return
        try:
            temp_int = int(temp)
        except (TypeError, ValueError):
            _LOGGER.warning(
                "set_temperature: non-numeric %r for %s",
                temp,
                self._guid,
            )
            return
        min_t = self.min_temp
        max_t = self.max_temp
        if not min_t <= temp_int <= max_t:
            _LOGGER.warning(
                "set_temperature: %s outside %.0f..%.0f for %s — ignoring",
                temp_int,
                min_t,
                max_t,
                self._guid,
            )
            return
        await self._apply_changes(t_set=temp_int)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        try:
            speed = int(fan_mode)
        except (TypeError, ValueError):
            _LOGGER.warning(
                "set_fan_mode: non-numeric %r for %s",
                fan_mode,
                self._guid,
            )
            return
        limit = _int_or_none(self._data.get("speed_limit"))
        if limit is None:
            limit = 6
        if not 0 <= speed <= limit:
            _LOGGER.warning(
                "set_fan_mode: speed %s outside 0..%s for %s — ignoring",
                speed,
                limit,
                self._guid,
            )
            return
        await self._apply_changes(speed=speed)

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        if swing_mode not in SWING_TO_GATE:
            return
        await self._apply_changes(
            gate=SWING_TO_GATE[swing_mode], require_manual_zone=True
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == self.hvac_mode:
            return
        if hvac_mode == HVACMode.OFF:
            await self.async_turn_off()
        elif hvac_mode == HVACMode.FAN_ONLY:
            await self.async_turn_on()

    async def async_turn_on(self) -> None:
        """Turn the device on, restoring previous non-zero min/max.

        `turn_off` zeroes speed + min + max (so cloud's auto algorithm
        cannot restart the fan). `turn_on` restores all three from the
        last known non-zero values — otherwise auto-mode would stay
        disabled (max=0) after OFF→ON.
        """
        limit = _int_or_none(self._data.get("speed_limit"))
        if limit is None:
            limit = 6
        speed = min(self.coordinator.get_last_nonzero_speed(self._guid), limit)
        changes: dict[str, Any] = {"speed": speed}

        last_min = self.coordinator.get_last_nonzero_speed_min(self._guid)
        last_max = self.coordinator.get_last_nonzero_speed_max(self._guid)
        if last_min is not None:
            changes["speed_min_set"] = last_min
        if last_max is not None:
            changes["speed_max_set"] = last_max

        await self._apply_changes(**changes)

    async def async_turn_off(self) -> None:
        """Turn the device off completely.

        Sends speed=0 plus min/max=0 — the cloud's auto algorithm must
        not restart the fan when CO2 exceeds the target. `turn_on`
        restores the previous min/max from `_last_nonzero_*`.
        """
        await self._apply_changes(
            speed=0,
            speed_min_set=0,
            speed_max_set=0,
        )

    # --- Entity service handlers ----------------------------------------
    async def async_apply_set_zone(
        self,
        mode: str | None = None,
        target_co2: int | None = None,
    ) -> None:
        """Apply zone settings. Missing fields fall back to last poll.

        Verification is done by **state**, not by `send()` return value:
        the cloud can apply a change but `wait_for_task` times out
        (returns False), and vice versa — `send()` returns True before
        the cloud has actually applied the change. So after every send
        we refresh and compare against the desired state; a single retry
        is attempted on mismatch, regardless of what `send()` returned.
        """
        raw_params = {"mode": mode, "target_co2": target_co2}

        data = self._data
        resolved_mode = mode if mode is not None else data.get("zone_mode")
        resolved_co2 = (
            int(target_co2)
            if target_co2 is not None
            else data.get("target_co2")
        )
        resolved = {
            "mode": resolved_mode,
            "target_co2": resolved_co2,
        }

        _LOGGER.debug(
            "ACTION set_zone for %s: raw=%s resolved=%s",
            self._guid,
            raw_params,
            resolved,
        )

        if resolved_mode is None:
            _LOGGER.warning(
                "set_zone: no mode specified and no cached zone_mode "
                "for %s — nothing to send",
                self._guid,
            )
            return

        want_mode = resolved_mode
        want_co2 = (
            int(resolved_co2) if resolved_co2 is not None else None
        )

        for attempt in (1, 2):
            ok = False
            try:
                async with self.coordinator.lock:
                    ok = await asyncio.wait_for(
                        self.hass.async_add_executor_job(
                            self._apply_zone_sync, want_mode, want_co2
                        ),
                        timeout=CLOUD_IO_TIMEOUT,
                    )
            except asyncio.TimeoutError:
                _LOGGER.warning(
                    "set_zone: cloud I/O timeout after %.1fs for %s",
                    CLOUD_IO_TIMEOUT,
                    self._guid,
                )

            await self.coordinator.async_refresh()

            if not self.coordinator.last_update_success:
                _LOGGER.warning(
                    "set_zone attempt %d: refresh failed for %s",
                    attempt,
                    self._guid,
                )
                return

            if self._zone_state_matches(want_mode, want_co2):
                if not ok:
                    _LOGGER.info(
                        "set_zone: send returned False but state matches "
                        "(task timeout / cloud I/O timeout) for %s",
                        self._guid,
                    )
                return

            cur_mode = self._data.get("zone_mode")
            cur_co2 = self._data.get("target_co2")

            if attempt == 1:
                _LOGGER.warning(
                    "set_zone: state mismatch after attempt 1 "
                    "(want mode=%s co2=%s, cloud mode=%s co2=%s) for %s — "
                    "retrying once",
                    want_mode,
                    want_co2,
                    cur_mode,
                    cur_co2,
                    self._guid,
                )

        cur_mode = self._data.get("zone_mode")
        cur_co2 = self._data.get("target_co2")
        _LOGGER.error(
            "set_zone: state still mismatched after retry "
            "(want mode=%s co2=%s, cloud mode=%s co2=%s) for %s",
            want_mode,
            want_co2,
            cur_mode,
            cur_co2,
            self._guid,
        )

    async def async_apply_set_breezer(
        self,
        speed: int | None = None,
        t_set: int | None = None,
        heater_enabled: bool | None = None,
        gate: int | None = None,
        speed_min_set: int | None = None,
        speed_max_set: int | None = None,
    ) -> None:
        """Apply breezer settings.

        Only fields **explicitly passed** are setattr'd on the device and
        verified after refresh. Fields the user did not touch retain
        their current state and are NOT checked — in auto mode the cloud
        legitimately recalculates `speed` from CO₂, and a mismatch there
        is not a failure of this service call.

        Turning off via explicit `speed=0` also zeros `speed_min_set`
        and `speed_max_set` **unless** they were passed explicitly in
        the same call.
        """
        raw_params = {
            "speed": speed,
            "t_set": t_set,
            "heater_enabled": heater_enabled,
            "gate": gate,
            "speed_min_set": speed_min_set,
            "speed_max_set": speed_max_set,
        }

        # Explicit speed=0 = "turn off": zero min/max if not passed
        # explicitly. Matches `async_turn_off` and prevents the cloud
        # from restarting the fan in auto mode.
        if speed is not None and speed == 0:
            if speed_min_set is None:
                speed_min_set = 0
            if speed_max_set is None:
                speed_max_set = 0

        # Build partial `changes` — only fields the user asked to modify
        # (plus turn-off auto-fill). These get setattr'd on the device
        # before send() AND are the fields verified afterwards.
        changes: dict[str, Any] = {}
        if speed is not None:
            changes["speed"] = speed
        if t_set is not None:
            changes["t_set"] = t_set
        if heater_enabled is not None:
            changes["heater_enabled"] = heater_enabled
        if gate is not None:
            changes["gate"] = gate
        if speed_min_set is not None:
            changes["speed_min_set"] = speed_min_set
        if speed_max_set is not None:
            changes["speed_max_set"] = speed_max_set

        _LOGGER.debug(
            "ACTION set_breezer for %s: raw=%s changes=%s",
            self._guid,
            raw_params,
            changes,
        )

        if not changes:
            _LOGGER.warning(
                "set_breezer: no parameters given for %s — nothing to send",
                self._guid,
            )
            return

        data = self._data
        limit = _int_or_none(data.get("speed_limit"))
        if limit is None:
            limit = 6
        if "speed" in changes and changes["speed"] > limit:
            _LOGGER.warning(
                "set_breezer: speed %s exceeds device limit %s for %s",
                changes["speed"],
                limit,
                self._guid,
            )
            return

        for attempt in (1, 2):
            # Recompute gate_changed from fresh data every attempt —
            # previous attempt's refresh may have changed the cloud-side
            # gate value.
            gate_changed = (
                "gate" in changes
                and changes["gate"] != self._data.get("gate")
            )

            ok = False
            try:
                async with self.coordinator.lock:
                    ok = await asyncio.wait_for(
                        self.hass.async_add_executor_job(
                            self._apply_changes_sync,
                            gate_changed,
                            changes,
                        ),
                        timeout=CLOUD_IO_TIMEOUT,
                    )
            except asyncio.TimeoutError:
                _LOGGER.warning(
                    "set_breezer: cloud I/O timeout after %.1fs for %s",
                    CLOUD_IO_TIMEOUT,
                    self._guid,
                )

            await self.coordinator.async_refresh()

            if not self.coordinator.last_update_success:
                _LOGGER.warning(
                    "set_breezer attempt %d: refresh failed for %s",
                    attempt,
                    self._guid,
                )
                return

            if self._breezer_state_matches(changes):
                if not ok:
                    _LOGGER.info(
                        "set_breezer: send returned False but state matches "
                        "(task timeout / cloud I/O timeout) for %s",
                        self._guid,
                    )
                return

            if attempt == 1:
                _LOGGER.warning(
                    "set_breezer: state mismatch after attempt 1 "
                    "(changes=%s) for %s — retrying once",
                    changes,
                    self._guid,
                )

        _LOGGER.error(
            "set_breezer: state still mismatched after retry "
            "(changes=%s) for %s",
            changes,
            self._guid,
        )

    async def async_apply_force_refresh(self) -> None:
        """Re-poll the cloud (full account, not targeted).

        The underlying cloud API does not support partial refresh —
        `get_data()` always returns the whole account. A "targeted"
        refresh on a single breezer is not possible; the service
        description says so explicitly.
        """
        _LOGGER.debug(
            "CLOUD REQUEST: force_refresh for %s "
            "(full account refresh, not targeted)",
            self._guid,
        )
        await self.coordinator.async_refresh()
        _LOGGER.debug(
            "CLOUD RESPONSE: force_refresh for %s -> success=%s",
            self._guid,
            self.coordinator.last_update_success,
        )

    # --- State verification ---------------------------------------------
    def _zone_state_matches(
        self, want_mode: str | None, want_co2: int | None
    ) -> bool:
        data = self._data
        if want_mode is not None and data.get("zone_mode") != want_mode:
            return False
        if want_co2 is not None:
            cur_co2 = data.get("target_co2")
            if cur_co2 is None:
                return False
            try:
                if int(round(float(cur_co2))) != int(round(float(want_co2))):
                    return False
            except (TypeError, ValueError):
                if cur_co2 != want_co2:
                    return False
        return True

    def _breezer_state_matches(self, changes: dict[str, Any]) -> bool:
        """Check only the fields the user actually asked to change.

        Fields not in `changes` are intentionally ignored — in auto mode
        the cloud recalculates `speed` from CO₂ and unrelated fields may
        drift as a side effect (e.g. clamping speed to a lowered
        `speed_max_set`). Such drift is not a failure.
        """
        data = self._data
        for key, want in changes.items():
            cur = data.get(key)
            if cur == want:
                continue
            try:
                if int(round(float(cur))) == int(round(float(want))):
                    continue
            except (TypeError, ValueError):
                pass
            return False
        return True

    # --- Low-level send helpers -----------------------------------------
    def _apply_zone_sync(
        self, mode: str, target_co2: int | None
    ) -> bool:
        device = self.coordinator.get_device(self._guid)
        zone = getattr(device, "zone", None) if device is not None else None
        if device is None or zone is None:
            _LOGGER.debug(
                "set_zone: %s has no attached zone — cannot apply",
                self._guid,
            )
            return False

        try:
            before_zone = {
                "mode": getattr(zone, "mode", "<missing>"),
                "target_co2": getattr(zone, "target_co2", "<missing>"),
            }
        except Exception as err:  # noqa: BLE001
            before_zone = {"<read error>": str(err)}

        try:
            _LOGGER.debug(
                "CLOUD REQUEST: zone.send(mode=%s, target_co2=%s) for %s "
                "(zone before=%s)",
                mode,
                target_co2,
                self._guid,
                before_zone,
            )
            zone.mode = mode
            if target_co2 is not None:
                zone.target_co2 = int(target_co2)
            ok = bool(zone.send())

            # Post-send state: proves what the object held at send() time.
            # If post_send['target_co2'] == 21 while cloud returns 22 →
            # cloud normalized. If post_send shows 22 → `tion` rewrote it.
            try:
                post_zone = {
                    "mode": getattr(zone, "mode", "<missing>"),
                    "target_co2": getattr(
                        zone, "target_co2", "<missing>"
                    ),
                }
            except Exception as err:  # noqa: BLE001
                post_zone = {"<read error>": str(err)}

            _LOGGER.debug(
                "CLOUD RESPONSE: zone.send() for %s -> %s "
                "(zone post-send=%s)",
                self._guid,
                ok,
                post_zone,
            )
            return ok
        except Exception as err:  # noqa: BLE001
            _LOGGER.error(
                "Zone send raised for %s: %s",
                self._guid,
                err,
                exc_info=True,
            )
            return False

    async def _apply_changes(
        self, *, require_manual_zone: bool = False, **changes: Any
    ) -> None:
        """Low-level path for standard climate commands (fan_mode,
        swing_mode, set_temperature, turn_on/off). No verification
        or retry — these are called by HA core and any retry is
        handled by the user repeating the action. Only entity service
        handlers (`async_apply_set_zone`, `async_apply_set_breezer`)
        implement the verify-and-retry pattern."""
        try:
            async with self.coordinator.lock:
                ok = await asyncio.wait_for(
                    self.hass.async_add_executor_job(
                        self._apply_changes_sync,
                        require_manual_zone,
                        changes,
                    ),
                    timeout=CLOUD_IO_TIMEOUT,
                )
        except asyncio.TimeoutError:
            _LOGGER.warning(
                "apply_changes: cloud I/O timeout after %.1fs for %s",
                CLOUD_IO_TIMEOUT,
                self._guid,
            )
            ok = False

        if not ok:
            _LOGGER.warning(
                "Failed to apply changes to %s: %s",
                self._guid,
                changes,
            )
        await self.coordinator.async_request_refresh()

    def _apply_changes_sync(
        self, require_manual_zone: bool, changes: dict[str, Any]
    ) -> bool:
        device = self.coordinator.get_device(self._guid)
        if device is None:
            _LOGGER.warning(
                "Device %s not found in coordinator — skipping send",
                self._guid,
            )
            return False

        # 1. Zone must be manual before a gate change (tion spec).
        if require_manual_zone:
            zone = getattr(device, "zone", None)
            if zone is not None:
                try:
                    if zone.mode != "manual":
                        _LOGGER.debug(
                            "CLOUD REQUEST: zone.send(mode='manual') for %s "
                            "before gate change",
                            self._guid,
                        )
                        zone.mode = "manual"
                        zone_ok = bool(zone.send())
                        _LOGGER.debug(
                            "CLOUD RESPONSE: zone.send() for %s -> %s",
                            self._guid,
                            zone_ok,
                        )
                        if not zone_ok:
                            _LOGGER.warning(
                                "Zone switch failed before gate change "
                                "for %s",
                                self._guid,
                            )
                            return False
                except Exception as err:  # noqa: BLE001
                    _LOGGER.error(
                        "Zone switch raised for %s: %s",
                        self._guid,
                        err,
                        exc_info=True,
                    )
                    return False

        # 2. Mutate attributes. is_on is read-only — never write it.
        before_state: dict[str, Any] = {}
        for key in changes:
            if key == "is_on":
                continue
            before_state[key] = getattr(device, key, "<missing>")

        applied: dict[str, Any] = {}
        for key, value in changes.items():
            if key == "is_on":
                _LOGGER.debug("Skipping is_on write — it is read-only")
                continue
            if not hasattr(device, key):
                _LOGGER.debug(
                    "Breezer %s has no attribute %s; skipping",
                    self._guid,
                    key,
                )
                continue
            try:
                setattr(device, key, value)
                applied[key] = value
            except AttributeError as err:
                _LOGGER.error(
                    "Cannot set %s on %s: %s",
                    key,
                    self._guid,
                    err,
                    exc_info=True,
                )
                return False

        # 3. Single batched send — send() is per-task, not per-attribute.
        _LOGGER.debug(
            "CLOUD REQUEST: breezer.send() for %s with changes=%s "
            "(before=%s)",
            self._guid,
            applied,
            before_state,
        )
        try:
            ok = bool(device.send())
        except Exception as err:  # noqa: BLE001
            _LOGGER.error(
                "Device send raised for %s: %s",
                self._guid,
                err,
                exc_info=True,
            )
            return False

        try:
            post_state = {
                k: getattr(device, k, "<missing>") for k in applied.keys()
            }
        except Exception as err:  # noqa: BLE001
            post_state = {"<read error>": str(err)}

        _LOGGER.debug(
            "CLOUD RESPONSE: breezer.send() for %s -> %s (post-send=%s)",
            self._guid,
            ok,
            post_state,
        )

        if ok:
            self.coordinator.record_last_nonzero(
                self._guid,
                speed=changes.get("speed"),
                speed_min_set=changes.get("speed_min_set"),
                speed_max_set=changes.get("speed_max_set"),
            )
        return ok