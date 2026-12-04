"""Data update coordinator for Neo Tion."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from tion import TionApi  # type: ignore

from .const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    DEFAULT_SCAN_INTERVAL_SECONDS,
    DOMAIN,
    GATE_TO_SWING,
    mask_secrets,
)

_LOGGER = logging.getLogger(__name__)


def create_tion_api(email: str, password: str) -> TionApi:
    try:
        return TionApi(email, password, auth_fname=None)
    except TypeError:
        try:
            return TionApi(email, password, save_auth=False)
        except TypeError:
            return TionApi(email, password)


def _zone_key(zone, device) -> str | None:
    """Идентификатор зоны для вызовов API: guid зоны, иначе guid устройства."""
    return getattr(zone, "guid", None) or getattr(zone, "zone_guid", None) or getattr(device, "guid", None)


def _push_zone_mode(coordinator, device, zone, mode: str) -> bool:
    """Отправить режим зоны (auto/manual) в облако, если библиотека это умеет.

    device.send() в python-tion шлёт состояние устройства (speed/t_set/heater/gate),
    а не zone.mode — auto у зоны «whole house» живёт отдельным вызовом. Пробуем
    известные имена (zone.set_mode / device.set_zone_mode / api.set_zone_mode и т.п.).
    Возвращает False, если вызова в этой версии библиотеки нет (облако не меняется).
    """
    fn = getattr(zone, "set_mode", None) or getattr(device, "set_zone_mode", None)
    if callable(fn):
        try:
            fn(mode)
            return True
        except Exception as err:
            _LOGGER.debug("zone.set_mode(%s) failed: %s", mode, mask_secrets(err))
            return False

    api = getattr(coordinator, "_api", None)
    if api is not None:
        key = _zone_key(zone, device)
        for name in ("set_zone_mode", "set_mode", "set_zone_state", "set_auto_mode"):
            fn = getattr(api, name, None)
            if callable(fn):
                try:
                    fn(key, mode)
                    return True
                except Exception as err:
                    _LOGGER.debug("api.%s(%s, %s) failed: %s", name, key, mode, mask_secrets(err))
                    return False
    return False


def _push_zone_target_co2(coordinator, device, zone, value: int) -> bool:
    """Отправить target_co2 зоны в облако, если библиотека это умеет.

    device.send() не шлёт setpoint CO2 зоны (цель auto-режима). Без вызова
    значение остаётся локальным и сенсор target_co2 читает мутацию — PASS по
    нему ничего не доказывает. Пробуем известные имена библиотеки.
    """
    fn = getattr(zone, "set_target_co2", None) or getattr(device, "set_target_co2", None)
    if callable(fn):
        try:
            fn(value)
            return True
        except Exception as err:
            _LOGGER.debug("zone.set_target_co2(%s) failed: %s", value, mask_secrets(err))
            return False

    api = getattr(coordinator, "_api", None)
    if api is not None:
        key = _zone_key(zone, device)
        for name in ("set_zone_target_co2", "set_target_co2", "set_zone_co2"):
            fn = getattr(api, name, None)
            if callable(fn):
                try:
                    fn(key, value)
                    return True
                except Exception as err:
                    _LOGGER.debug("api.%s(%s, %s) failed: %s", name, key, value, mask_secrets(err))
                    return False
    return False


class TionDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator to fetch data from the Tion cloud API."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._email: str = entry.data[CONF_EMAIL]
        self._password: str = entry.data[CONF_PASSWORD]
        self._api: TionApi | None = None
        self._devices: dict[str, Any] = {}
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL_SECONDS),
            config_entry=entry,
        )

    @property
    def devices(self) -> dict[str, Any]:
        return self._devices

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self.hass.async_add_executor_job(self._fetch_data_sync, True)
        except Exception as err:
            raise UpdateFailed(
                f"Error communicating with Tion API: {mask_secrets(err)}"
            ) from err

    def _fetch_data_sync(self, force: bool = False) -> dict[str, Any]:
        # Всегда свежий fetch: при force=False периодический опрос отдавал кэш
        # библиотеки tion (_last_update), и изменения команд появлялись через ~60 с.
        if self._api is None:
            self._api = create_tion_api(self._email, self._password)

        if hasattr(self._api, "_last_update"):
            self._api._last_update = 0

        devices = self._api.get_devices()
        self._devices = {}
        for device in devices:
            guid = getattr(device, "guid", None) or getattr(device, "device_guid", None)
            if guid:
                self._devices[guid] = device

            if device.__class__.__name__ == "Breezer":
                _LOGGER.debug("=== DEBUG BREEZER [%s] ===", getattr(device, "name", "Unknown"))
                _LOGGER.debug("vars(device): %s", mask_secrets(vars(device)))

        data: dict[str, Any] = {}
        for guid, device in self._devices.items():
            cls_name = device.__class__.__name__
            if cls_name == "Breezer":
                in_temp = getattr(device, "_t_in", None)
                out_temp = getattr(device, "_t_out", None)
                heater_temp = getattr(device, "t_set", None)
                heater_enabled = getattr(device, "heater_enabled", False)
                speed = int(getattr(device, "speed", 0))
                min_speed = int(getattr(device, "speed_min_set", 0))
                max_speed = int(getattr(device, "speed_max_set", getattr(device, "_speed_limit", 6)))
                zone = getattr(device, "zone", None)

                # 0=indoor, 1=both, 2=outdoor
                gate = getattr(device, "gate", 0)
                swing_val = GATE_TO_SWING.get(gate, "indoor")

                data[guid] = {
                    "type": "breezer",
                    "name": getattr(device, "name", "Tion Breezer"),
                    "is_on": getattr(device, "is_on", False),
                    "speed": speed,
                    "zone_mode": getattr(zone, "mode", "manual") if zone else "manual",
                    "target_co2": getattr(zone, "target_co2", None) if zone else None,
                    "min_speed": min_speed,
                    "max_speed": max_speed,
                    "heater_enabled": heater_enabled,
                    "target_temperature": heater_temp,
                    "current_temperature": in_temp,
                    "out_temperature": out_temp,
                    "swing_mode": swing_val,
                }
            elif cls_name == "MagicAir":
                data[guid] = {
                    "type": "magicair",
                    "name": getattr(device, "name", "Tion MagicAir"),
                    "co2": getattr(device, "co2", None),
                    "temperature": getattr(device, "temperature", None),
                    "humidity": getattr(device, "humidity", None),
                }

        return data

    async def async_fast_refresh(self, delay: float = 5.0) -> None:
        """Force refresh from cloud.

        delay — пауза перед опросом (нужна после отправки команды, чтобы API
        успел зафиксировать изменения; облаку Tion 2 с не хватало, по умолчанию 5).
        Для ручного вызова (force_refresh без задержки) — delay=0.
        """
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            data = await self.hass.async_add_executor_job(self._fetch_data_sync, True)
            self.async_set_updated_data(data)
        except Exception as err:
            _LOGGER.error("Force refresh failed: %s", mask_secrets(err))