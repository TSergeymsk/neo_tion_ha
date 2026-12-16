"""Sensor platform for neo_tion."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import NeoTionCoordinator


@dataclass(frozen=True)
class SensorSpec:
    key: str
    name: str
    unit: str | None = None
    device_class: SensorDeviceClass | None = None
    state_class: SensorStateClass | None = None
    icon: str | None = None
    options: list[str] | None = None
    value_fn: Callable[[dict[str, Any]], Any] | None = None


def _heater_state(data: dict[str, Any]) -> str | None:
    """Map bool heater_enabled -> enum 'on'/'off'."""
    value = data.get("heater_enabled")
    if value is None:
        return None
    return "on" if value else "off"


def _swing_mode(data: dict[str, Any]) -> str | None:
    """Map int gate -> enum 'indoor'/'mixed'/'outdoor'."""
    value = data.get("gate")
    return {0: "indoor", 1: "mixed", 2: "outdoor"}.get(value)


BREEZER_SENSORS: tuple[SensorSpec, ...] = (
    SensorSpec(
        key="speed_min_set",
        name="Fan speed min",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:fan-plus",
    ),
    SensorSpec(
        key="speed",
        name="Fan speed current",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:fan",
    ),
    SensorSpec(
        key="speed_max_set",
        name="Fan speed max",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:fan-plus",
    ),
    SensorSpec(
        key="zone_mode",
        name="Mode",
        device_class=SensorDeviceClass.ENUM,
        options=["auto", "manual"],
        icon="mdi:cog",
    ),
    SensorSpec(
        key="heater_enabled",
        name="Heater state",
        device_class=SensorDeviceClass.ENUM,
        options=["on", "off"],
        icon="mdi:radiator",
        value_fn=_heater_state,
    ),
    SensorSpec(
        key="gate",
        name="Swing mode",
        device_class=SensorDeviceClass.ENUM,
        options=["indoor", "mixed", "outdoor"],
        icon="mdi:swap-horizontal",
        value_fn=_swing_mode,
    ),
    SensorSpec(
        key="target_co2",
        name="Target CO2",
        unit="ppm",
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:molecule-co2",
    ),
    SensorSpec(
        key="t_set",
        name="Target temperature",
        unit=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorSpec(
        key="t_in",
        name="Temperature in",
        unit=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorSpec(
        key="t_out",
        name="Temperature out",
        unit=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)

MAGICAIR_SENSORS: tuple[SensorSpec, ...] = (
    SensorSpec(
        key="co2",
        name="CO2",
        unit="ppm",
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:molecule-co2",
    ),
    SensorSpec(
        key="temperature",
        name="Temperature",
        unit=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorSpec(
        key="humidity",
        name="Humidity",
        unit=PERCENTAGE,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: NeoTionCoordinator = entry.runtime_data

    entities: list[NeoTionSensor] = []
    for guid, data in coordinator.data.items():
        dtype = data.get("device_type")
        if dtype == "magicair":
            for spec in MAGICAIR_SENSORS:
                entities.append(NeoTionSensor(coordinator, guid, spec))
        elif dtype == "breezer":
            for spec in BREEZER_SENSORS:
                entities.append(NeoTionSensor(coordinator, guid, spec))

    async_add_entities(entities)


class NeoTionSensor(CoordinatorEntity[NeoTionCoordinator], SensorEntity):
    """Read-only value exposed from coordinator.data."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: NeoTionCoordinator,
        guid: str,
        spec: SensorSpec,
    ) -> None:
        super().__init__(coordinator)
        self._guid = guid
        self._spec = spec
        self._attr_unique_id = f"{DOMAIN}_{guid}_{spec.key}"
        self._attr_name = spec.name
        if spec.unit is not None:
            self._attr_native_unit_of_measurement = spec.unit
        if spec.device_class is not None:
            self._attr_device_class = spec.device_class
        if spec.state_class is not None:
            self._attr_state_class = spec.state_class
        if spec.icon is not None:
            self._attr_icon = spec.icon
        if spec.options is not None:
            self._attr_options = spec.options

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
    def native_value(self) -> Any:
        if self._spec.value_fn is not None:
            return self._spec.value_fn(self._data)
        return self._data.get(self._spec.key)