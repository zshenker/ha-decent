"""Binary sensors for the Decent Espresso integration."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import APP_DECAID
from .coordinator import DecentConfigEntry, DecentCoordinator
from .entity import DecentEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up DE1 binary sensors (and Decaid's scale connection)."""
    coordinator = entry.runtime_data
    sensors: list[BinarySensorEntity] = [DecentChargingSensor(coordinator)]
    if coordinator.backend.app == APP_DECAID:
        sensors.append(ScaleConnectedSensor(coordinator))
    async_add_entities(sensors)


class DecentChargingSensor(DecentEntity, BinarySensorEntity):
    """Whether the machine is charging its tablet (the app cycles the charger)."""

    _attr_translation_key = "tablet_charging"
    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: DecentCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "tablet_charging")

    @property
    def is_on(self) -> bool | None:
        """Return True while the tablet charger is on."""
        value = self.coordinator.data.details.get("charger_on")
        if value is None:
            return None
        return str(value) not in ("0", "false", "False", "")


class ScaleConnectedSensor(DecentEntity, BinarySensorEntity):
    """Whether a Bluetooth scale is connected to Decaid."""

    _attr_translation_key = "scale_connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: DecentCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "scale_connected")

    @property
    def is_on(self) -> bool | None:
        """Return True while a scale is connected."""
        value = self.coordinator.data.value("scale_connected")
        return value if isinstance(value, bool) else None
