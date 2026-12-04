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
from .coordinator import TionDataUpdateCoordinator
from .entity import TionEntity

_LOGGER = logging.getLogger(__name__)

FAN_MODES = ["1", "2", "3", "4", "5", "6"]
SWING_INDOOR = "indoor"
SWING_OUTDOOR = "outdoor"
SWING_BOTH = "both"

# В библиотеке tion: gate 0 = indoor, 1 = both, 2 = outdoor.
# SWING_TO_GATE импортируется из const, но на случай его отсутствия —
# дублируем безопасное отображение.
_GATE_FROM_SWING = {SWING_INDOOR: 0, SWING_BOTH: 1, SWING_OUTDOOR: 2}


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
    # HVAC-режим: off или fan_only. auto/manual — это режим ЗОНЫ (управление
    # скоростью), а не HVAC. Подогрев отражается в hvac_action.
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
        min_speed = self._device_data.get("min_speed")
        max_speed = self._device_data.get("max_speed")
        if (
            min_speed is not None
            and max_speed is not None
            and min_speed == max_speed
            and min_speed > 0
        ):
            return str(int(min_speed))
        speed = self._device_data.get("speed")
        if speed is None or speed == 0:
            return None
        return str(int(speed))

    @property
    def swing_mode(self) -> str:
        return self._device_data.get("swing_mode", SWING_OUTDOOR)

    # ------------------------------------------------------------------
    # Прямые команды через стандартный интерфейс Climate
    # ------------------------------------------------------------------

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self._send_full_command(
                power=False,
                speed=0,
                speed_min=0,
                speed_max=0,
                heater_enabled=False,
                gate=0,
            )
            return

        # FAN_ONLY: фиксированная скорость _last_speed, зона manual.
        await self._apply_zone_mode("manual")
        await self._send_full_command(
            power=True,
            speed=self._last_speed,
            speed_min=self._last_speed,
            speed_max=self._last_speed,
        )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        speed = int(fan_mode)
        if speed > 0:
            self._last_speed = speed
        await self._apply_zone_mode("manual")
        await self._send_full_command(
            power=True,
            speed=speed,
            speed_min=speed,
            speed_max=speed,
        )

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        gate = _GATE_FROM_SWING.get(swing_mode, 2)
        # gate игнорируется в auto -> принудительно manual.
        await self._apply_zone_mode("manual")
        await self._send_full_command(power=True, gate=gate)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (temp := kwargs.get(ATTR_TEMPERATURE)) is not None:
            # Согласно правилу: temp сама по себе не трогает heater_enabled.
            await self._send_full_command(target_temp=temp)

    async def async_turn_on(self) -> None:
        await self._apply_zone_mode("manual")
        await self._send_full_command(
            power=True,
            speed=self._last_speed,
            speed_min=self._last_speed,
            speed_max=self._last_speed,
        )

    async def async_turn_off(self) -> None:
        await self._send_full_command(
            power=False,
            speed=0,
            speed_min=0,
            speed_max=0,
            heater_enabled=False,
            gate=0,
        )

    # ------------------------------------------------------------------
    # Внутренние помощники
    # ------------------------------------------------------------------

    async def _apply_zone_mode(self, zone_mode: str) -> None:
        """Устанавливает режим ЗОНЫ (auto/manual) best-effort."""
        device = self.coordinator.devices.get(self._device_guid)
        zone = getattr(device, "zone", None) if device else None
        if zone is None:
            return
        try:
            await self.hass.async_add_executor_job(
                self._set_zone_mode_sync, device, zone, zone_mode
            )
        except Exception as err:
            _LOGGER.warning("zone-mode push (%s) failed: %s", zone_mode, err)

    def _set_zone_mode_sync(self, device: Any, zone: Any, mode: str) -> None:
        """Синхронно (в executor) меняет режим зоны через библиотеку tion."""
        zone.mode = mode
        zone.send()

    async def _send_full_command(
        self,
        power: bool | None = None,
        speed: int | None = None,
        speed_min: int | None = None,
        speed_max: int | None = None,
        target_temp: float | None = None,
        heater_enabled: bool | None = None,
        gate: int | None = None,
    ) -> None:
        """Собирает изменения и отправляет их одним запросом к устройству."""
        device = self.coordinator.devices.get(self._device_guid)
        if not device:
            return

        if power is not None:
            device.is_on = power
        if speed is not None:
            device.speed = speed
        if speed_min is not None:
            device.speed_min_set = speed_min
        if speed_max is not None:
            device.speed_max_set = speed_max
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


# ----------------------------------------------------------------------
# Обработчик сервиса set_breezer (регистрируется в __init__.py).
# Реализует пользовательские правила mode/swing/heat/temp.
# ----------------------------------------------------------------------

async def async_handle_set_breezer(call: Any) -> None:
    """Обработчик сервиса neo_tion.set_breezer."""
    data = call.data
    entity_ids = data.get("entity_id", [])

    # Если ни один параметр не передан — игнорируем вызов.
    known_params = {"entity_id", "mode", "speed", "targetco2",
                    "targettemp", "heat", "swing"}
    if not (set(data) & (known_params - {"entity_id"})):
        _LOGGER.debug("set_breezer: no parameters, ignoring")
        return

    for entity_id in entity_ids:
        hass = call.hass
        entity_component = hass.data.get("entity_components", {}).get("climate")
        if not entity_component:
            continue
        entity = entity_component.get_entity(entity_id)
        if not isinstance(entity, TionBreezerClimate):
            _LOGGER.warning("set_breezer: %s is not a neo_tion breezer", entity_id)
            continue
        await entity.async_apply_service_call(data)


async def _async_apply_service_call(
    self: TionBreezerClimate, data: dict[str, Any]
) -> None:
    """Применяет параметры сервиса к сущности согласно правилам."""
    device = self.coordinator.devices.get(self._device_guid)
    if not device:
        return

    zone = getattr(device, "zone", None)
    current_zone_mode = getattr(zone, "mode", None) if zone else None

    mode = data.get("mode")
    swing = data.get("swing")
    speed = data.get("speed")
    targetco2 = data.get("targetco2")
    targettemp = data.get("targettemp")
    heat = data.get("heat")

    # --- 1. Определяем целевой режим зоны и флаги ---
    new_zone_mode = current_zone_mode
    force_manual = False

    if mode == "off":
        # off: speed=0 (для fan) или speed_max_set=0 (для auto).
        # Определяем, какой режим был активен, чтобы погасить именно его.
        if current_zone_mode == "auto":
            await self._send_full_command(
                power=False,
                speed_max=0,
                heater_enabled=False,
                gate=0,
            )
        else:
            await self._send_full_command(
                power=False,
                speed=0,
                speed_min=0,
                speed_max=0,
                heater_enabled=False,
                gate=0,
            )
        return

    if mode == "auto":
        new_zone_mode = "auto"
        # При переключении в auto принудительно outdoor.
        await self._send_full_command(power=True, gate=2)
        # speed для auto — верхняя граница; min всегда 0.
        if speed is not None:
            await self._send_full_command(
                speed_min=0, speed_max=int(speed), speed=int(speed)
            )
        # swing при явном mode=auto игнорируется.
        # targetco2 применяется к зоне (если передан).
        if targetco2 is not None and zone is not None:
            try:
                await self.hass.async_add_executor_job(
                    self._set_zone_target_co2_sync, zone, int(targetco2)
                )
            except Exception as err:
                _LOGGER.warning("zone target_co2 push failed: %s", err)
        # heat и temp независимы от mode.
        if heat is not None:
            await self._send_full_command(heater_enabled=bool(heat))
        if targettemp is not None:
            await self._send_full_command(target_temp=int(targettemp))
        if new_zone_mode != current_zone_mode:
            await self._apply_zone_mode("auto")
        return

    if mode == "fan":
        new_zone_mode = "manual"
        # fan: фиксированная скорость.
        if speed is not None:
            await self._send_full_command(
                power=True,
                speed=int(speed),
                speed_min=int(speed),
                speed_max=int(speed),
            )
        else:
            await self._send_full_command(
                power=True,
                speed=self._last_speed,
                speed_min=self._last_speed,
                speed_max=self._last_speed,
            )
        # swing игнорируется при явном fan? Пользователь не указал этого,
        # поэтому считаем, что swing можно применять (кроме auto).
        if swing is not None:
            gate = _GATE_FROM_SWING.get(swing, 2)
            await self._send_full_command(gate=gate)
        if heat is not None:
            await self._send_full_command(heater_enabled=bool(heat))
        if targettemp is not None:
            await self._send_full_command(target_temp=int(targettemp))
        await self._apply_zone_mode("manual")
        return

    # --- 2. Если mode НЕ указан, но есть swing ---
    if swing is not None and mode is None:
        # Если текущий режим auto и задан swing (indoor/both/outdoor) —
        # swing применяется, зона переключается в manual.
        if current_zone_mode == "auto":
            force_manual = True
        gate = _GATE_FROM_SWING.get(swing, 2)
        await self._send_full_command(power=True, gate=gate)

    # --- 3. speed без mode ---
    if speed is not None and mode is None:
        # Действует как fan (фиксированная скорость).
        await self._send_full_command(
            power=True,
            speed=int(speed),
            speed_min=int(speed),
            speed_max=int(speed),
        )

    # --- 4. targetco2 (в любом режиме, кроме off) ---
    if targetco2 is not None and zone is not None:
        try:
            await self.hass.async_add_executor_job(
                self._set_zone_target_co2_sync, zone, int(targetco2)
            )
        except Exception as err:
            _LOGGER.warning("zone target_co2 push failed: %s", err)

    # --- 5. heat (независимо от mode) ---
    if heat is not None:
        await self._send_full_command(heater_enabled=bool(heat))

    # --- 6. targettemp (независимо от mode, не трогает heat) ---
    if targettemp is not None:
        await self._send_full_command(target_temp=int(targettemp))

    # --- 7. Переключение зоны в manual, если этого требует swing ---
    if force_manual:
        await self._apply_zone_mode("manual")


def _set_zone_target_co2_sync(self: TionBreezerClimate, zone: Any, value: int) -> None:
    zone.target_co2 = value
    zone.send()


# Привязываем методы к классу (чтобы не раздувать определение).
TionBreezerClimate.async_apply_service_call = _async_apply_service_call
TionBreezerClimate._set_zone_target_co2_sync = _set_zone_target_co2_sync