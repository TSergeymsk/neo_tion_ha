"""Climate platform for Neo Tion breezers."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import TionDataUpdateCoordinator
from .entity import TionEntity

_LOGGER = logging.getLogger(__name__)

FAN_MODES = ["1", "2", "3", "4", "5", "6"]
SWING_INDOOR = "indoor"
SWING_OUTDOOR = "outdoor"
SWING_BOTH = "both"

_GATE_FROM_SWING = {SWING_INDOOR: 0, SWING_BOTH: 1, SWING_OUTDOOR: 2}
# gate 2 = outdoor — принудительный swing при переключении в auto.
_GATE_OUTDOOR = 2


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: TionDataUpdateCoordinator = entry.runtime_data
    entities: list[TionBreezerClimate] = []
    for guid, data in coordinator.data.items():
        if data.get("type") == "breezer":
            entities.append(TionBreezerClimate(coordinator, guid, data["name"]))
    async_add_entities(entities)


class TionBreezerClimate(TionEntity, ClimateEntity):
    """Representation of a Tion breezer as a climate entity."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1
    _attr_min_temp = 10
    _attr_max_temp = 30
    _attr_fan_modes = FAN_MODES
    _attr_swing_modes = [SWING_INDOOR, SWING_BOTH, SWING_OUTDOOR]
    # HVAC-режим = состояние устройства (off / fan_only). Авто-режим зоны
    # не является HVAC-режимом; подогрев отражается в hvac_action.
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.FAN_ONLY]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(
        self,
        coordinator: TionDataUpdateCoordinator,
        guid: str,
        name: str,
    ) -> None:
        super().__init__(coordinator, guid, name, "breezer")
        self._attr_unique_id = f"{guid}_climate"
        self._attr_name = None
        self._last_speed: int = 1

    # ---------- state ----------

    @property
    def native_current_temperature(self) -> float | None:
        return self._device_data.get("current_temperature")

    @property
    def native_target_temperature(self) -> float | None:
        return self._device_data.get("target_temperature")

    @property
    def hvac_mode(self) -> HVACMode:
        if not self._device_data.get("is_on"):
            return HVACMode.OFF
        return HVACMode.FAN_ONLY

    @property
    def hvac_action(self) -> HVACAction | None:
        if not self._device_data.get("is_on"):
            return HVACAction.OFF
        if self._device_data.get("heater_enabled"):
            return HVACAction.HEATING
        return HVACAction.FAN

    @property
    def fan_mode(self) -> str | None:
        min_s = self._device_data.get("min_speed")
        max_s = self._device_data.get("max_speed")
        if min_s is not None and max_s is not None and min_s == max_s and min_s > 0:
            return str(int(min_s))
        s = self._device_data.get("speed")
        if s is None or s == 0:
            return None
        return str(int(s))

    @property
    def swing_mode(self) -> str:
        return self._device_data.get("swing_mode", SWING_OUTDOOR)

    # ---------- standard climate interface ----------

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self.async_apply_set_zone(mode="off")
        else:
            await self.async_apply_set_zone(mode="manual", speed=self._last_speed)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        speed = int(fan_mode)
        if speed > 0:
            self._last_speed = speed
        await self.async_apply_set_zone(mode="manual", speed=speed)

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        await self.async_apply_set_swing(swing=swing_mode)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is not None:
            await self.async_apply_set_heat(temp=int(temp))

    async def async_turn_on(self) -> None:
        await self.async_apply_set_zone(mode="manual", speed=self._last_speed)

    async def async_turn_off(self) -> None:
        await self.async_apply_set_zone(mode="off")

    # ---------- helpers ----------

    def _device(self):
        return self.coordinator.devices.get(self._device_guid)

    def _zone(self):
        device = self._device()
        return getattr(device, "zone", None) if device else None

    async def _send_device(self) -> None:
        device = self._device()
        if not device:
            return
        try:
            await self.hass.async_add_executor_job(device.send)
            self.hass.async_create_task(self.coordinator.async_fast_refresh())
        except Exception as err:
            _LOGGER.error("device.send failed: %s", err)

    async def _send_zone(self, zone) -> None:
        if zone is None:
            return
        try:
            await self.hass.async_add_executor_job(zone.send)
        except Exception as err:
            _LOGGER.warning("zone.send failed: %s", err)

    # ---------- service handlers ----------

    async def async_apply_set_zone(
        self,
        mode: str | None = None,
        targetco2: int | None = None,
        speed: int | None = None,
    ) -> None:
        """Обработчик сервиса neo_tion.set_zone."""
        device = self._device()
        if not device:
            return
        zone = self._zone()

        if mode == "off":
            device.is_on = False
            device.speed = 0
            device.speed_min_set = 0
            device.speed_max_set = 0
            device.heater_enabled = False
            device.gate = 0
            await self._send_device()
            return

        if mode == "auto":
            device.is_on = True
            device.gate = _GATE_OUTDOOR  # auto всегда outdoor
            if speed is not None:
                s = int(speed)
                device.speed = s
                device.speed_min_set = 0
                device.speed_max_set = s
            if zone is not None:
                try:
                    zone.mode = "auto"
                except Exception as err:
                    _LOGGER.warning("zone.mode=auto failed: %s", err)
                await self._send_zone(zone)
            await self._send_device()
            return

        if mode == "manual":
            device.is_on = True
            if speed is not None:
                s = int(speed)
                device.speed = s
                device.speed_min_set = s
                device.speed_max_set = s
                self._last_speed = s
            if zone is not None:
                try:
                    zone.mode = "manual"
                except Exception as err:
                    _LOGGER.warning("zone.mode=manual failed: %s", err)
                await self._send_zone(zone)
            await self._send_device()
            return

        # mode не задан — только targetco2 / speed
        if targetco2 is not None and zone is not None:
            try:
                zone.target_co2 = int(targetco2)
            except Exception as err:
                _LOGGER.warning("zone.target_co2 failed: %s", err)
            await self._send_zone(zone)

        if speed is not None:
            s = int(speed)
            device.is_on = True
            device.speed = s
            device.speed_min_set = s
            device.speed_max_set = s
            self._last_speed = s
            await self._send_device()

    async def async_apply_set_heat(
        self,
        heat: bool | None = None,
        temp: int | None = None,
    ) -> None:
        """Обработчик сервиса neo_tion.set_heat."""
        if heat is None and temp is None:
            return
        device = self._device()
        if not device:
            return
        if heat is not None:
            device.heater_enabled = bool(heat)
        if temp is not None:
            device.t_set = int(temp)
        await self._send_device()

    async def async_apply_set_swing(self, swing: str) -> None:
        """Обработчик сервиса neo_tion.set_swing."""
        device = self._device()
        if not device:
            return
        gate = _GATE_FROM_SWING.get(swing)
        if gate is None:
            _LOGGER.warning("set_swing: unknown swing value %s", swing)
            return

        device.gate = gate

        # Если indoor/both и зона в auto — переключаем зону в manual.
        if swing in (SWING_INDOOR, SWING_BOTH):
            zone = self._zone()
            if zone is not None and getattr(zone, "mode", None) == "auto":
                try:
                    zone.mode = "manual"
                except Exception as err:
                    _LOGGER.warning("zone.mode=manual failed: %s", err)
                await self._send_zone(zone)

        await self._send_device()