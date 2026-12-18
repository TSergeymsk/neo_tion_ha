"""Binary sensor platform for neo_tion."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import (
    NeoTionCoordinator,
    remove_entities_for_guids,
)

_LOGGER = logging.getLogger(__name__)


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
        NeoTionFilterBinarySensor(coordinator, guid)
        for guid in known_guids
    )

    def _handle_device_set_change() -> None:
        nonlocal known_guids
        current = _breezer_guids(coordinator)
        added = current - known_guids
        removed = known_guids - current

        if added:
            known_guids = known_guids | added
            _LOGGER.debug(
                "New breezer(s) discovered for binary_sensors: %s", added
            )
            async_add_entities(
                NeoTionFilterBinarySensor(coordinator, guid)
                for guid in added
            )

        if removed:
            known_guids = known_guids - removed
            _LOGGER.debug(
                "Breezer(s) disappeared for binary_sensors: %s", removed
            )
            remove_entities_for_guids(hass, entry, removed)

    entry.async_on_unload(
        coordinator.async_add_listener(_handle_device_set_change)
    )


class NeoTionFilterBinarySensor(
    CoordinatorEntity[NeoTionCoordinator], BinarySensorEntity
):
    """Reports whether the breezer filter needs replacement."""

    _attr_has_entity_name = True
    _attr_name = "Filter needs replacement"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: NeoTionCoordinator, guid: str) -> None:
        super().__init__(coordinator)
        self._guid = guid
        self._attr_unique_id = f"{DOMAIN}_{guid}_filter_problem"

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

    @property
    def is_on(self) -> bool | None:
        value = self._data.get("filter_need_replace")
        return bool(value) if value is not None else None