"""Base entity for the Decent Espresso integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_NAME, DOMAIN, MANUFACTURER
from .coordinator import DecentCoordinator


class DecentEntity(CoordinatorEntity[DecentCoordinator]):
    """An entity belonging to one DE1."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: DecentCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        machine = coordinator.machine
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            manufacturer=MANUFACTURER,
            model=machine.model or "DE1",
            name=DEFAULT_NAME,
            serial_number=coordinator.backend.serial_number,
            sw_version=machine.app_version,
            hw_version=(
                f"Firmware {machine.firmware_version}" if machine.firmware_version else None
            ),
            configuration_url=coordinator.backend.configuration_url,
        )
