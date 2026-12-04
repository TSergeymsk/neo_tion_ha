"""The Neo Tion integration."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .coordinator import TionDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["climate", "sensor"]

SET_ZONE_SCHEMA = vol.Schema({
    vol.Required("entity_id"): cv.entity_ids,
    vol.Optional("mode"): vol.In(["auto", "manual", "off"]),
    vol.Optional("targetco2"): vol.All(vol.Coerce(int), vol.Range(min=400, max=2000)),
    vol.Optional("speed"): vol.All(vol.Coerce(int), vol.Range(min=1, max=6)),
})

SET_HEAT_SCHEMA = vol.Schema({
    vol.Required("entity_id"): cv.entity_ids,
    vol.Optional("heat"): cv.boolean,
    vol.Optional("temp"): vol.All(vol.Coerce(int), vol.Range(min=10, max=30)),
})

SET_SWING_SCHEMA = vol.Schema({
    vol.Required("entity_id"): cv.entity_ids,
    vol.Required("swing"): vol.In(["indoor", "both", "outdoor"]),
})

FORCE_REFRESH_SCHEMA = vol.Schema({
    vol.Optional("entity_id"): cv.entity_ids,
})


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator = TionDataUpdateCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await _register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok


def _find_climate_entity(hass: HomeAssistant, entity_id: str):
    component = hass.data.get("entity_components", {}).get("climate")
    if not component:
        return None
    return component.get_entity(entity_id)


async def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, "set_zone"):
        return

    async def handle_set_zone(call: ServiceCall) -> None:
        for entity_id in call.data["entity_id"]:
            ent = _find_climate_entity(hass, entity_id)
            if ent is None or not hasattr(ent, "async_apply_set_zone"):
                _LOGGER.warning("set_zone: %s is not a neo_tion climate", entity_id)
                continue
            await ent.async_apply_set_zone(
                mode=call.data.get("mode"),
                targetco2=call.data.get("targetco2"),
                speed=call.data.get("speed"),
            )

    async def handle_set_heat(call: ServiceCall) -> None:
        if "heat" not in call.data and "temp" not in call.data:
            return
        for entity_id in call.data["entity_id"]:
            ent = _find_climate_entity(hass, entity_id)
            if ent is None or not hasattr(ent, "async_apply_set_heat"):
                _LOGGER.warning("set_heat: %s is not a neo_tion climate", entity_id)
                continue
            await ent.async_apply_set_heat(
                heat=call.data.get("heat"),
                temp=call.data.get("temp"),
            )

    async def handle_set_swing(call: ServiceCall) -> None:
        for entity_id in call.data["entity_id"]:
            ent = _find_climate_entity(hass, entity_id)
            if ent is None or not hasattr(ent, "async_apply_set_swing"):
                _LOGGER.warning("set_swing: %s is not a neo_tion climate", entity_id)
                continue
            await ent.async_apply_set_swing(swing=call.data["swing"])

    async def handle_force_refresh(call: ServiceCall) -> None:
        entity_ids = call.data.get("entity_id")
        if entity_ids:
            seen: set[int] = set()
            for entity_id in entity_ids:
                ent = _find_climate_entity(hass, entity_id)
                if ent is None or not hasattr(ent, "coordinator"):
                    continue
                coord = ent.coordinator
                if id(coord) in seen:
                    continue
                seen.add(id(coord))
                await coord.async_refresh()
        else:
            for coord in hass.data.get(DOMAIN, {}).values():
                await coord.async_refresh()

    hass.services.async_register(DOMAIN, "set_zone", handle_set_zone, schema=SET_ZONE_SCHEMA)
    hass.services.async_register(DOMAIN, "set_heat", handle_set_heat, schema=SET_HEAT_SCHEMA)
    hass.services.async_register(DOMAIN, "set_swing", handle_set_swing, schema=SET_SWING_SCHEMA)
    hass.services.async_register(DOMAIN, "force_refresh", handle_force_refresh, schema=FORCE_REFRESH_SCHEMA)