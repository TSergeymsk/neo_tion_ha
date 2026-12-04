"""The Neo Tion integration."""
from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN, PLATFORMS, SWING_TO_GATE, mask_secrets
from .coordinator import (
    TionDataUpdateCoordinator,
    _push_zone_mode,
    _push_zone_target_co2,
)

_LOGGER = logging.getLogger(__name__)

NeoTionConfigEntry = ConfigEntry[TionDataUpdateCoordinator]

SERVICE_SET_BREEZER = "set_breezer"
SERVICE_FORCE_REFRESH = "force_refresh"


async def async_setup_entry(hass: HomeAssistant, entry: NeoTionConfigEntry) -> bool:
    coordinator = TionDataUpdateCoordinator(hass, entry)
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady as err:
        raise ConfigEntryNotReady(
            f"Unable to connect to Tion cloud: {mask_secrets(err)}"
        ) from err
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: NeoTionConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def _get_climate_entity(hass: HomeAssistant, entity_id: str):
    climate_component = hass.data.get("entity_components", {}).get("climate")
    if not climate_component:
        return None
    return climate_component.get_entity(entity_id)


def _find_coordinator(hass: HomeAssistant, guid: str) -> TionDataUpdateCoordinator | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        coordinator = getattr(entry, "runtime_data", None)
        if coordinator and guid in coordinator.devices:
            return coordinator
    return None


def _reset_device_from_cloud(device, cloud: dict) -> None:
    """Reset mutated local attributes to the last cloud snapshot.

    Сервис изменяет живой объект device; coordinator.devices подменяется
    целиком только при refresh. Без сброса параметры предыдущей команды
    (gate, speed_min/max, t_set, heater, target_co2 зоны) «протекают» в следующую.
    is_on у Breezer — read-only property, backing-поле _is_on.

    zone.mode НЕ пишется: облачное значение зоны в снимке — это тот же
    общий Zone-объект (массив dumps показывает «whole house» у обоих
    бризеров), запись сюда была бы no-op и маскировала бы отравление.
    Главное правило: ни один путь кода не пишет zone.mode, кроме облачного
    значения из снимка ниже (безопасно: пишет то, что облако реально держит).
    """
    try:
        device._is_on = bool(cloud.get("is_on", getattr(device, "_is_on", True)))
        device.speed = int(cloud.get("speed", getattr(device, "speed", 1)) or 1)
        device.speed_min_set = int(cloud.get("min_speed", getattr(device, "speed_min_set", 0)))
        device.speed_max_set = int(cloud.get("max_speed", getattr(device, "speed_max_set", 6)))
        device.gate = SWING_TO_GATE.get(cloud.get("swing_mode"), getattr(device, "gate", 2))
        device.heater_enabled = bool(cloud.get("heater_enabled", getattr(device, "heater_enabled", False)))
        device.t_set = int(cloud.get("target_temperature", getattr(device, "t_set", 21)) or 21)
        zone = getattr(device, "zone", None)
        if zone is not None and "target_co2" in cloud:
            try:
                zone.target_co2 = cloud["target_co2"]
            except Exception as err:
                _LOGGER.debug("Failed to reset zone.target_co2 from cloud: %s", mask_secrets(err))
    except Exception as err:
        _LOGGER.debug("Failed to reset device state from cloud snapshot: %s", mask_secrets(err))


async def _handle_set_breezer(hass: HomeAssistant, call: ServiceCall) -> None:
    """Handle the set_breezer action.

    Режим зоны (auto живёт на зоне «whole house», не на устройстве):
      * Явный mode=auto НЕ пишется в zone.mode и НЕ уезжает в payload
        устройства (auto-payload ломал применение device-параметров в
        прогоне 04.12: state=auto, temp/speed/gate застревали). Это
        best-effort push зоны; вызова в этой версии tion нет (warning);
        зона в облаке остаётся manual, состояние fan_only — задокументировано.
      * Явный mode=manual/fan — payload manual (fan у зоны нет).
      * mode не задан -> облачный режим зоны из coordinator.data (НЕ из
        живого zone.mode — объект общий и переживает fetch).
      * Облачный auto + swing («влияющий параметр») -> payload manual,
        swing применяется.
      * auto + swing (явный) -> swing игнорируется (gate в auto не шлём).
    """
    _LOGGER.debug("Action set_breezer called with data: %s", mask_secrets(call.data))

    entity_ids = call.data.get("entity_id", [])
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]

    mode = call.data.get("mode")
    target_co2 = call.data.get("targetco2")
    speed = call.data.get("speed")
    target_temp = call.data.get("targettemp")
    heat = call.data.get("heat")
    swing = call.data.get("swing")

    if all(v is None for v in [mode, target_co2, speed, target_temp, heat, swing]):
        _LOGGER.debug("No parameters provided, exiting")
        return

    for entity_id in entity_ids:
        entity = _get_climate_entity(hass, entity_id)
        if not entity or not hasattr(entity, "_device_guid"):
            _LOGGER.warning("Entity %s is not a Tion breezer", entity_id)
            continue

        guid = entity._device_guid
        coordinator = _find_coordinator(hass, guid)
        if not coordinator:
            _LOGGER.error("Coordinator not found for device %s", guid)
            continue

        device = coordinator.devices.get(guid)
        if not device:
            _LOGGER.error("Device %s not found in coordinator", guid)
            continue

        _LOGGER.debug("Applying changes to %s", getattr(device, "name", guid))

        # Каждая команда стартует с последнего облачного состояния.
        _reset_device_from_cloud(device, coordinator.data.get(guid, {}))
        current_zone = getattr(device, "zone", None)
        # Источник правды облачного режима зоны — снимок coordinator.data,
        # а не живой current_zone.mode (общий объект; локальная мутация
        # «auto» отравляла state во всех последующих тестах 04.12).
        cloud_zone_mode = coordinator.data.get(guid, {}).get("zone_mode", "manual")
        limit = int(getattr(device, "_speed_limit", 6))

        if mode == "off":
            _LOGGER.debug("Mode is OFF for %s", getattr(device, "name", guid))
            device._is_on = False
            device.speed = 0
            device.speed_min_set = 0
            device.speed_max_set = 0
            device.heater_enabled = False
            device.gate = 0  # 0 = indoor
            try:
                await hass.async_add_executor_job(device.send)
                hass.async_create_task(coordinator.async_fast_refresh())
            except Exception as err:
                _LOGGER.error("Failed to send off command to %s: %s", guid, mask_secrets(err))
            continue

        # Любая не-off команда подразумевает включённое устройство
        # (иначе mode=fan после реального off оставит _is_on=False -> state off).
        device._is_on = True

        # ---- Разрешение режима зоны (auto — зона, не устройство) ----
        explicit_mode = mode
        explicit_fan = explicit_mode == "fan"
        explicit_auto = explicit_mode == "auto"

        # auto в payload устройства никогда не шлём.
        payload_zone_mode = "manual"

        if explicit_auto:
            # Команда зоны: best-effort push, zone.mode НЕ пишем локально
            # (push отсутствует -> объект зоны остаётся manual = облако).
            if current_zone is not None:
                pushed = await hass.async_add_executor_job(
                    _push_zone_mode, coordinator, device, current_zone, "auto"
                )
                if pushed:
                    current_zone.mode = "auto"
                    _LOGGER.debug("zone-mode push (auto) succeeded")
                else:
                    _LOGGER.warning(
                        "mode=auto belongs to the zone, not the breezer; this tion version has "
                        "no zone-mode push call (cloud zone stays manual, state stays fan_only "
                        "until the library exposes set_zone_mode / set_auto_mode)"
                    )
        elif explicit_mode in ("manual", "fan"):
            payload_zone_mode = "manual"
        else:
            # mode не задан: облачный режим зоны; swing — «влияющий параметр»:
            # при облачном auto корректируем payload в manual (swing применяется).
            if cloud_zone_mode == "auto":
                payload_zone_mode = "manual"
                if current_zone is not None:
                    pushed = await hass.async_add_executor_job(
                        _push_zone_mode, coordinator, device, current_zone, "manual"
                    )
                    if not pushed:
                        _LOGGER.debug(
                            "zone-mode push (manual) not available in this tion version"
                        )

        # ---- Параметры устройства (payload зоны — всегда manual, кроме note ниже) ----

        # Скорость: в auto (явном или унаследованном облачном) — верхняя граница
        # (min=0); иначе — фикс. Скорость 0 в не-auto недопустима (guard 1/1).
        effective_auto = explicit_auto or (explicit_mode is None and cloud_zone_mode == "auto")
        if effective_auto and speed is not None:
            device.speed_min_set = 0
            device.speed_max_set = int(speed)
        else:
            if explicit_fan:
                device.speed_min_set = 0
                device.speed_max_set = limit
            if speed is not None:
                device.speed_min_set = int(speed)
                device.speed_max_set = int(speed)
                device.speed = int(speed)

        if not effective_auto and speed is None and getattr(device, "speed", 0) == 0:
            device.speed = 1
            device.speed_min_set = 1
            device.speed_max_set = 1

        if target_temp is not None:
            device.t_set = int(target_temp)
            # temp сама по себе нагреватель не включает — только heat.

        if heat is not None:
            device.heater_enabled = heat
            if heat and not effective_auto and getattr(device, "speed", 0) == 0:
                device.speed = 1
                device.speed_min_set = 1
                device.speed_max_set = 1

        # Явный auto + swing: swing игнорируется (gate в auto не применяется).
        # Унаследованный облачный auto + swing -> payload manual, gate применяется.
        if swing is not None and not explicit_auto:
            device.gate = SWING_TO_GATE.get(str(swing).lower(), 2)

        if target_co2 is not None and current_zone is not None:
            try:
                current_zone.target_co2 = int(target_co2)
            except Exception as err:
                _LOGGER.warning("Failed to set target_co2 on zone: %s", mask_secrets(err))
            if not await hass.async_add_executor_job(
                _push_zone_target_co2, coordinator, device, current_zone, int(target_co2)
            ):
                _LOGGER.warning(
                    "targetco2=%s set on the local zone only — this tion version has no zone/co2 "
                    "push call, the cloud value is unchanged (sensor target_co2 still reads the "
                    "local value, so a PASS there proves nothing)",
                    target_co2,
                )

        _LOGGER.debug(
            "Sending single command to %s: speed=%s, heater=%s, payload_zone_mode=%s, min=%s, max=%s, gate=%s",
            getattr(device, "name", guid),
            getattr(device, "speed", "?"),
            getattr(device, "heater_enabled", "?"),
            payload_zone_mode,
            getattr(device, "speed_min_set", "?"),
            getattr(device, "speed_max_set", "?"),
            getattr(device, "gate", "?"),
        )

        try:
            await hass.async_add_executor_job(device.send)
            hass.async_create_task(coordinator.async_fast_refresh())
        except Exception as err:
            _LOGGER.error("Failed to send command to %s: %s", guid, mask_secrets(err))


async def _handle_force_refresh(hass: HomeAssistant, call: ServiceCall) -> None:
    """Force-refresh status from the Tion cloud.

    Без entity_id — обновляет все записи интеграции.
    С entity_id — только координаторы указанных бризеров (дубликаты пропускаются).
    """
    _LOGGER.debug("Action force_refresh called with data: %s", mask_secrets(call.data))

    entity_ids = call.data.get("entity_id", [])
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]

    # --- Все записи интеграции ---
    if not entity_ids:
        entries = hass.config_entries.async_entries(DOMAIN)
        if not entries:
            _LOGGER.warning("force_refresh: no neo_tion config entries found")
            return
        for entry in entries:
            coordinator = getattr(entry, "runtime_data", None)
            if coordinator is None:
                continue
            _LOGGER.debug("Force refreshing all devices (entry %s)", entry.entry_id)
            try:
                await coordinator.async_fast_refresh(delay=0)
            except Exception as err:
                _LOGGER.error(
                    "Force refresh failed for entry %s: %s",
                    entry.entry_id, mask_secrets(err),
                )
        return

    # --- Только указанные бризеры ---
    refreshed_coordinators: set[int] = set()
    for entity_id in entity_ids:
        entity = _get_climate_entity(hass, entity_id)
        if not entity or not hasattr(entity, "_device_guid"):
            _LOGGER.warning("Entity %s is not a Tion breezer", entity_id)
            continue

        guid = entity._device_guid
        coordinator = _find_coordinator(hass, guid)
        if not coordinator:
            _LOGGER.error("Coordinator not found for device %s", guid)
            continue

        if id(coordinator) in refreshed_coordinators:
            continue
        refreshed_coordinators.add(id(coordinator))

        _LOGGER.debug("Force refreshing device %s", guid)
        try:
            await coordinator.async_fast_refresh(delay=0)
        except Exception as err:
            _LOGGER.error("Force refresh failed for %s: %s", guid, mask_secrets(err))


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register custom services (Actions)."""

    async def _set_breezer(call: ServiceCall) -> None:
        await _handle_set_breezer(hass, call)

    async def _force_refresh(call: ServiceCall) -> None:
        await _handle_force_refresh(hass, call)

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_BREEZER,
        _set_breezer,
        schema=vol.Schema({
            vol.Required("entity_id"): cv.entity_ids,
            vol.Optional("mode"): vol.In(["off", "fan", "manual", "auto"]),
            vol.Optional("targetco2"): vol.Coerce(int),
            vol.Optional("speed"): vol.All(vol.Coerce(int), vol.Range(min=1, max=6)),
            vol.Optional("targettemp"): vol.All(vol.Coerce(int), vol.Range(min=10, max=30)),
            vol.Optional("heat"): cv.boolean,
            vol.Optional("swing"): vol.In(["both", "indoor", "outdoor"]),
        }),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_FORCE_REFRESH,
        _force_refresh,
        schema=vol.Schema({vol.Optional("entity_id"): cv.entity_ids}),
    )

    return True