"""Climate platform for neo_tion."""
from __future__ import annotations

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

from .const import DOMAIN
from .coordinator import NeoTionCoordinator

_LOGGER = logging.getLogger(__name__)

SWING_MODES = ["indoor", "mixed", "outdoor"]
GATE_TO_SWING = {0: "indoor", 1: "mixed", 2: "outdoor"}
SWING_TO_GATE = {v: k for k, v in GATE_TO_SWING.items()}

# Zone.mode is "auto" | "manual" per the `tion` spec.
ZONE_MODES = ["auto", "manual"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: NeoTionCoordinator = entry.runtime_data

    entities = [
        NeoTionClimate(coordinator, guid)
        for guid, data in coordinator.data.items()
        if data.get("device_type") == "breezer"
    ]
    async_add_entities(entities)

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
            # min=0: auto mode may fully stop the fan when CO2 target is met.
            vol.Optional("speed_min_set"): vol.Maybe(
                vol.All(vol.Coerce(int), vol.Range(min=0, max=6))
            ),
            # min=0: same reason; 0 also lets "turn off" disable auto control.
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
        return self.coordinator.data.get(self._guid, {})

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
        return float(self._data.get("t_min") or 10)

    @property
    def max_temp(self) -> float:
        return float(self._data.get("t_max") or 30)

    @property
    def native_target_temperature(self) -> float | None:
        value = self._data.get("t_set")
        return float(value) if value is not None else None

    @property
    def native_current_temperature(self) -> float | None:
        value = self._data.get("t_in")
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
        speed = self._data.get("speed") or 0
        return str(speed) if speed > 0 else None

    @property
    def fan_modes(self) -> list[str]:
        limit = int(self._data.get("speed_limit") or 6)
        return [str(i) for i in range(1, limit + 1)]

    @property
    def swing_mode(self) -> str:
        return GATE_TO_SWING.get(self._data.get("gate"), "indoor")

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
        await self._apply_changes(t_set=int(temp))

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        try:
            speed = int(fan_mode)
        except (TypeError, ValueError):
            return
        limit = int(self._data.get("speed_limit") or 6)
        if not 0 <= speed <= limit:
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
        limit = int(self._data.get("speed_limit") or 6)
        speed = min(self.coordinator.get_last_nonzero_speed(self._guid), limit)
        await self._apply_changes(speed=speed)

    async def async_turn_off(self) -> None:
        """Turn the device off completely.

        Sets speed=0 AND min/max=0 so that the cloud's auto-mode
        algorithm cannot bring the fan back up. Without zeroing
        min/max, an "off" breezer in an auto zone can be restarted
        by the cloud when the CO2 target is exceeded.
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
            ok = await self.hass.async_add_executor_job(
                self._apply_zone_sync, want_mode, want_co2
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
                        "(task timeout, change applied) for %s",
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
        """Apply breezer settings. Missing fields fall back to last poll.

        Turning off via explicit `speed=0` also zeros `speed_min_set`
        and `speed_max_set` **unless** they were passed explicitly in
        the same call. This matches `async_turn_off` and prevents the
        cloud from restarting the fan in auto mode.
        """
        # Snapshot raw params BEFORE any mutation — this is what the
        # user (or automation) sent, and it's what we log as `raw=`.
        raw_params = {
            "speed": speed,
            "t_set": t_set,
            "heater_enabled": heater_enabled,
            "gate": gate,
            "speed_min_set": speed_min_set,
            "speed_max_set": speed_max_set,
        }

        # Explicit speed=0 = "turn off": zero min/max if not passed explicitly.
        if speed is not None and speed == 0:
            if speed_min_set is None:
                speed_min_set = 0
            if speed_max_set is None:
                speed_max_set = 0

        data = self._data

        changes: dict[str, Any] = {
            "speed": speed if speed is not None else data.get("speed"),
            "t_set": t_set if t_set is not None else data.get("t_set"),
            "heater_enabled": (
                heater_enabled
                if heater_enabled is not None
                else data.get("heater_enabled")
            ),
            "gate": gate if gate is not None else data.get("gate"),
            "speed_min_set": (
                speed_min_set
                if speed_min_set is not None
                else data.get("speed_min_set")
            ),
            "speed_max_set": (
                speed_max_set
                if speed_max_set is not None
                else data.get("speed_max_set")
            ),
        }
        changes = {k: v for k, v in changes.items() if v is not None}

        _LOGGER.debug(
            "ACTION set_breezer for %s: raw=%s resolved=%s",
            self._guid,
            raw_params,
            changes,
        )

        if not changes:
            _LOGGER.warning(
                "set_breezer: no parameters resolved for %s — nothing to send",
                self._guid,
            )
            return

        limit = int(data.get("speed_limit") or 6)
        if "speed" in changes and changes["speed"] > limit:
            _LOGGER.warning(
                "set_breezer: speed %s exceeds device limit %s for %s",
                changes["speed"],
                limit,
                self._guid,
            )
            return

        gate_changed = (
            "gate" in changes and changes["gate"] != data.get("gate")
        )

        for attempt in (1, 2):
            ok = await self.hass.async_add_executor_job(
                self._apply_changes_sync, gate_changed, changes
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
                        "(task timeout, change applied) for %s",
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
        """Re-poll the cloud. Updates target, its zone, and all siblings."""
        _LOGGER.debug(
            "CLOUD REQUEST: force_refresh for %s "
            "(target + zone + sibling devices)",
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
        if device is None or getattr(device, "zone", None) is None:
            _LOGGER.debug(
                "set_zone: %s has no attached zone — cannot apply",
                self._guid,
            )
            return False

        zone = device.zone
        try:
            _LOGGER.debug(
                "CLOUD REQUEST: zone.send(mode=%s, target_co2=%s) for %s",
                mode,
                target_co2,
                self._guid,
            )
            zone.mode = mode
            if target_co2 is not None:
                zone.target_co2 = int(target_co2)
            ok = bool(zone.send())
            _LOGGER.debug(
                "CLOUD RESPONSE: zone.send() for %s -> %s",
                self._guid,
                ok,
            )
            return ok
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Zone send raised for %s: %s", self._guid, err)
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
        ok = await self.hass.async_add_executor_job(
            self._apply_changes_sync, require_manual_zone, changes
        )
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
            _LOGGER.debug(
                "Device %s not found in coordinator — skipping send",
                self._guid,
            )
            return False

        if require_manual_zone and getattr(device, "zone", None) is not None:
            try:
                if device.zone.mode != "manual":
                    _LOGGER.debug(
                        "CLOUD REQUEST: zone.send(mode='manual') for %s "
                        "before gate change",
                        self._guid,
                    )
                    device.zone.mode = "manual"
                    zone_ok = bool(device.zone.send())
                    _LOGGER.debug(
                        "CLOUD RESPONSE: zone.send() for %s -> %s",
                        self._guid,
                        zone_ok,
                    )
                    if not zone_ok:
                        _LOGGER.warning(
                            "Zone switch failed before gate change for %s",
                            self._guid,
                        )
                        return False
            except Exception as err:  # noqa: BLE001
                _LOGGER.error(
                    "Zone switch raised for %s: %s", self._guid, err
                )
                return False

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
                    "Cannot set %s on %s: %s", key, self._guid, err
                )
                return False

        _LOGGER.debug(
            "CLOUD REQUEST: breezer.send() for %s with changes=%s",
            self._guid,
            applied,
        )
        try:
            ok = bool(device.send())
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Device send raised for %s: %s", self._guid, err)
            return False
        _LOGGER.debug(
            "CLOUD RESPONSE: breezer.send() for %s -> %s",
            self._guid,
            ok,
        )

        if ok and "speed" in changes:
            self.coordinator.record_last_nonzero_speed(
                self._guid, changes["speed"]
            )
        return ok