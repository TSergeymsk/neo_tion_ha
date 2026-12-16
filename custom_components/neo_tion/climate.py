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

ZONE_MODES = ["off", "on", "auto"]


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
        {vol.Required("mode"): vol.In(ZONE_MODES)},
        "async_apply_set_zone",
    )
    platform.async_register_entity_service(
        "set_heat",
        {vol.Required("enabled"): cv.boolean},
        "async_apply_set_heat",
    )
    platform.async_register_entity_service(
        "set_swing",
        {vol.Required("swing_mode"): vol.In(SWING_MODES)},
        "async_apply_set_swing",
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
        await self._apply_changes(speed=0)

    # --- Entity service handlers ----------------------------------------
    async def async_apply_set_zone(self, mode: str) -> None:
        if mode == "off":
            await self.async_turn_off()
        elif mode == "on":
            await self.async_turn_on()
        elif mode == "auto":
            await self._apply_zone_mode("auto")

    async def async_apply_set_heat(self, enabled: bool) -> None:
        await self._apply_changes(heater_enabled=bool(enabled))

    async def async_apply_set_swing(self, swing_mode: str) -> None:
        await self.async_set_swing_mode(swing_mode)

    async def async_apply_force_refresh(self) -> None:
        await self.coordinator.async_request_refresh()

    # --- Low-level send helpers -----------------------------------------
    async def _apply_zone_mode(self, mode: str) -> None:
        ok = await self.hass.async_add_executor_job(
            self._apply_zone_sync, mode
        )
        if not ok:
            _LOGGER.warning(
                "Failed to set zone mode=%s for %s", mode, self._guid
            )
        await self.coordinator.async_request_refresh()

    def _apply_zone_sync(self, mode: str) -> bool:
        device = self.coordinator.get_device(self._guid)
        if device is None or getattr(device, "zone", None) is None:
            _LOGGER.debug(
                "Zone unavailable for %s — cannot set mode=%s",
                self._guid,
                mode,
            )
            return False
        try:
            _LOGGER.debug(
                "CLOUD REQUEST: zone.send(mode=%s) for %s", mode, self._guid
            )
            device.zone.mode = mode
            ok = bool(device.zone.send())
            _LOGGER.debug(
                "CLOUD RESPONSE: zone.send() for %s -> %s", self._guid, ok
            )
            return ok
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Zone send raised for %s: %s", self._guid, err)
            return False

    async def _apply_changes(
        self, *, require_manual_zone: bool = False, **changes: Any
    ) -> None:
        ok = await self.hass.async_add_executor_job(
            self._apply_changes_sync, require_manual_zone, changes
        )
        if not ok:
            _LOGGER.warning(
                "Failed to apply changes to %s: %s", self._guid, changes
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

        # 1. Zone must be manual before a gate change (tion spec).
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

        # 2. Mutate attributes. is_on is read-only — never write it.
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

        # 3. Single batched send — send() is per-task, not per-attribute.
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
            "CLOUD RESPONSE: breezer.send() for %s -> %s", self._guid, ok
        )

        if ok and "speed" in changes:
            self.coordinator.record_last_nonzero_speed(
                self._guid, changes["speed"]
            )
        return ok