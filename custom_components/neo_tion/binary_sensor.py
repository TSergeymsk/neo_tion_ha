"""Binary sensor platform for neo_tion."""
from __future__ import annotations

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
from .coordinator import NeoTionCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: NeoTionCoordinator = entry.runtime_data

    entities = [
        NeoTionFilterBinarySensor(coordinator, guid)
        for guid, data in coordinator.data.items()
        if data.get("device_type") == "breezer"
    ]
    async_add_entities(entities)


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

    @property
    def is_on(self) -> bool | None:
        value = self._data.get("filter_need_replace")
        return bool(value) if value is not None else None