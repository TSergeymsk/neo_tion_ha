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

from .const import SWING_TO_GATE
from .coordinator import TionDataUpdateCoordinator, _push_zone_mode
from .entity import TionEntity

_LOGGER = logging.getLogger(__name__)

FAN_MODES = ["1", "2", "3", "4", "5", "6"]
SWING_INDOOR = "indoor"
SWING_OUTDOOR = "outdoor"
SWING_BOTH = "both"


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
    _attr_swing_modes = [SWING_INDOOR, SWING_OUTDOOR, SWING_BOTH]
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.FAN_ONLY, HVACMode.AUTO]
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
        if self._device_data.get("zone_mode") == "auto":
            return HVACMode.AUTO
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
        # Облачный speed обновляется с задержкой (в логе при min=max=1 облако
        # ещё отдавало speed=4.0), поэтому при фиксированной скорости берём
        # её из min_speed == max_speed.
        min_speed = self._device_data.get("min_speed")
        max_speed = self._device_data.get("max_speed")
        if min_speed is not None and max_speed is not None and min_speed == max_speed and min_speed > 0:
            return str(int(min_speed))
        speed = self._device_data.get("speed")
        if speed is None or speed == 0:
            return None
        return str(int(speed))

    @property
    def swing_mode(self) -> str:
        return self._device_data.get("swing_mode", SWING_OUTDOOR)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        device = self.coordinator.devices.get(self._device_guid)
        zone = getattr(device, "zone", None) if device else None

        if hvac_mode == HVACMode.OFF:
            await self._send_full_command(
                power=False, speed_min=0, speed_max=0, heater_enabled=False, gate=0
            )
            return

        if hvac_mode == HVACMode.AUTO:
            # auto живёт на зоне, а не на бризере: best-effort push зоны.
            # Локально zone.mode НЕ пишем (общий объект отравлял бы state —
            # прогон 04.12), только при удавшемся push. Payload устройства —
            # manual (auto-payload ломает применение параметров).
            if zone is not None:
                try:
                    pushed = await self.hass.async_add_executor_job(
                        _push_zone_mode, self.coordinator, device, zone, "auto"
                    )
                except Exception as err:
                    pushed = False
                    _LOGGER.debug("zone-mode push (auto) failed: %s", err)
                if pushed:
                    zone.mode = "auto"
            await self._send_full_command(zone_mode="manual", gate=0)
            return

        # FAN_ONLY: payload manual; зону не мутируем (облако manual).
        if zone is not None:
            try:
                pushed = await self.hass.async_add_executor_job(
                    _push_zone_mode, self.coordinator, device, zone, "manual"
                )
            except Exception as err:
                pushed = False
                _LOGGER.debug("zone-mode push (manual) failed: %s", err)
            if pushed:
                zone.mode = "manual"
        limit = int(getattr(self.coordinator.devices.get(self._device_guid), "_speed_limit", 6))
        await self._send_full_command(
            power=True, zone_mode="manual", speed_min=0, speed_max=limit, speed=self._last_speed
        )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        speed = int(fan_mode)
        if speed > 0:
            self._last_speed = speed
        limit = int(
            getattr(self.coordinator.devices.get(self._device_guid), "_speed_limit", 6)
        )
        await self._send_full_command(
            power=True, zone_mode="manual", speed_min=0, speed_max=limit, speed=speed
        )

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        gate = SWING_TO_GATE.get(swing_mode, 2)
        # gate игнорируется API в auto -> принудительно manual в payload;
        # зону локально не мутируем, best-effort push.
        device = self.coordinator.devices.get(self._device_guid)
        zone = getattr(device, "zone", None) if device else None
        if zone is not None:
            try:
                pushed = await self.hass.async_add_executor_job(
                    _push_zone_mode, self.coordinator, device, zone, "manual"
                )
            except Exception as err:
                pushed = False
                _LOGGER.debug("zone-mode push (manual, swing) failed: %s", err)
            if pushed:
                zone.mode = "manual"
        await self._send_full_command(power=True, zone_mode="manual", gate=gate)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (temp := kwargs.get(ATTR_TEMPERATURE)) is not None:
            await self._send_full_command(target_temp=temp, heater_enabled=True)

    async def async_turn_on(self) -> None:
        limit = int(
            getattr(self.coordinator.devices.get(self._device_guid), "_speed_limit", 6)
        )
        await self._send_full_command(
            power=True, zone_mode="manual", speed_min=0, speed_max=limit, speed=self._last_speed
        )

    async def async_turn_off(self) -> None:
        await self._send_full_command(
            power=False, speed_min=0, speed_max=0, heater_enabled=False, gate=0
        )

    async def _send_full_command(
        self,
        zone_mode: str | None = None,
        speed: int | None = None,
        speed_min: int | None = None,
        speed_max: int | None = None,
        target_temp: float | None = None,
        heater_enabled: bool | None = None,
        gate: int | None = None,
        power: bool | None = None,
    ) -> None:
        """Изменяет несколько параметров и отправляет их одним запросом."""
        device = self.coordinator.devices.get(self._device_guid)
        if not device:
            return

        zone = getattr(device, "zone", None)

        # Если меняется скорость или заслонка — принудительно manual в payload.
        if (speed is not None or gate is not None) and zone_mode is None:
            zone_mode = "manual"

        if power is not None:
            device._is_on = power
        # zone.mode локально НЕ пишем: координатор читает тот же объект, и
        # любое «auto» переживает fetch (сброс из coordinator.data для зоны —
        # no-op). Режим зоны меняется только best-effort push при успехе.
        if speed_min is not None:
            device.speed_min_set = speed_min
        if speed_max is not None:
            device.speed_max_set = speed_max
        if speed is not None:
            device.speed = speed
        if target_temp is not None:
            device.t_set = int(target_temp)
        if heater_enabled is not None:
            device.heater_enabled = heater_enabled
        if gate is not None:
            device.gate = gate

        try:
            await self.hass.async_add_executor_job(device.send)
            self.hass.async_create_task(self.coordinator.async_fast_refresh())
        except Exception as err:
            _LOGGER.error("Failed to send full command: %s", err)