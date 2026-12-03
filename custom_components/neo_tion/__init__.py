"""The Neo Tion integration."""
from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN, PLATFORMS, SWING_TO_GATE, mask_secrets
from .coordinator import TionDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

NeoTionConfigEntry = ConfigEntry[TionDataUpdateCoordinator]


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


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register custom services (Actions)."""

    async def handle_set_breezer(call: ServiceCall) -> None:
        """Handle the set_breezer action."""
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

        climate_component = hass.data.get("entity_components", {}).get("climate")
        if not climate_component:
            _LOGGER.error("Climate component not found")
            return

        for entity_id in entity_ids:
            entity = climate_component.get_entity(entity_id)
            if not entity or not hasattr(entity, "_device_guid"):
                _LOGGER.warning("Entity %s is not a Tion breezer", entity_id)
                continue

            guid = entity._device_guid
            coordinator = None
            for entry in hass.config_entries.async_entries(DOMAIN):
                if guid in entry.runtime_data.devices:
                    coordinator = entry.runtime_data
                    break
            if not coordinator:
                _LOGGER.error("Coordinator not found for device %s", guid)
                continue

            device = coordinator.devices.get(guid)
            if not device:
                _LOGGER.error("Device %s not found in coordinator", guid)
                continue

            _LOGGER.debug("Applying changes to %s", getattr(device, "name", guid))
            current_zone = getattr(device, "zone", None)
            limit = int(getattr(device, "_speed_limit", 6))

            # --- Выключение ---
            if mode == "off":
                _LOGGER.debug("Mode is OFF for %s", getattr(device, "name", guid))
                device.speed_min_set = 0
                device.speed_max_set = 0
                device.heater_enabled = False
                device.gate = 0  # 0 = indoor
                try:
                    await hass.async_add_executor_job(device.send)
                    hass.async_create_task(coordinator.async_fast_refresh())
                except Exception as err:
                    _LOGGER.error("Failed to send off command to %s: %s", guid, err)
                continue

            # --- Приоритет speed: всегда manual ---
            effective_mode = mode
            if speed is not None:
                effective_mode = "manual"

            # --- Приоритет swing: всегда manual ---
            if swing is not None:
                effective_mode = "manual"

            # --- Приоритет heat: всегда manual ---
            if heat is not None:
                effective_mode = "manual"

            # --- Режимы ---
            if effective_mode in ("fan", "manual"):
                if current_zone:
                    current_zone.mode = "manual"
                device.speed_min_set = 0
                device.speed_max_set = limit
            elif effective_mode == "auto":
                if current_zone:
                    current_zone.mode = "auto"
                if speed is not None:
                    device.speed_min_set = 0
                    device.speed_max_set = int(speed)
            elif effective_mode == "manual":
                if current_zone:
                    current_zone.mode = "manual"

            # --- Скорость ---
            if speed is not None:
                if effective_mode == "manual":
                    # Пользователь явно задал скорость -> фиксируем её
                    device.speed_min_set = int(speed)
                    device.speed_max_set = int(speed)
                    device.speed = int(speed)
                else:
                    # auto: speed = верхняя граница
                    device.speed_min_set = 0
                    device.speed_max_set = int(speed)
                    if getattr(device, "speed", 0) == 0:
                        device.speed = 1
            elif effective_mode in ("fan", "manual") and getattr(device, "speed", 0) == 0:
                device.speed = 1

            # --- Целевая температура ---
            if target_temp is not None:
                device.t_set = int(target_temp)
                device.heater_enabled = True
                if getattr(device, "speed", 0) == 0 and not (current_zone and current_zone.mode == "auto"):
                    device.speed = 1

            # --- Нагреватель ---
            if heat is not None:
                device.heater_enabled = heat
                if heat and getattr(device, "speed", 0) == 0 and not (current_zone and current_zone.mode == "auto"):
                    device.speed = 1

            # --- Заслонка ---
            if swing is not None:
                target_swing = str(swing).lower()
                device.gate = SWING_TO_GATE.get(target_swing, 2)
            elif effective_mode == "auto":
                device.gate = 1  # both

            _LOGGER.debug(
                "Sending single command to %s: speed=%s, heater=%s, zone_mode=%s, min=%s, max=%s, gate=%s",
                getattr(device, "name", guid),
                getattr(device, "speed", "?"),
                getattr(device, "heater_enabled", "?"),
                getattr(getattr(device, "zone", None), "mode", "?"),
                getattr(device, "speed_min_set", "?"),
                getattr(device, "speed_max_set", "?"),
                getattr(device, "gate", "?"),
            )

            try:
                await hass.async_add_executor_job(device.send)
                hass.async_create_task(coordinator.async_fast_refresh())
            except Exception as err:
                _LOGGER.error("Failed to send command to %s: %s", guid, err)

    hass.services.async_register(
        DOMAIN,
        "set_breezer",
        handle_set_breezer,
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
    return True