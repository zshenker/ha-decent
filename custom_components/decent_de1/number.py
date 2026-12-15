"""Decaid's auto-sleep timeout."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import APP_DECAID
from .coordinator import DecentConfigEntry, DecentCoordinator
from .entity import DecentEntity, run_command

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Decaid's auto-sleep timeout."""
    coordinator = entry.runtime_data
    if coordinator.backend.app == APP_DECAID:
        async_add_entities([SleepTimeoutNumber(coordinator)])


class SleepTimeoutNumber(DecentEntity, NumberEntity):
    """Minutes the idle machine stays awake before Decaid puts it to sleep (0: never)."""

    _attr_translation_key = "sleep_timeout"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = 0
    _attr_native_max_value = 240
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: DecentCoordinator) -> None:
        """Initialize the number."""
        super().__init__(coordinator, "sleep_timeout")

    @property
    def native_value(self) -> float | None:
        """Return the timeout."""
        value = self.coordinator.data.value("sleep_timeout")
        return value if isinstance(value, int) else None

    async def async_set_native_value(self, value: float) -> None:
        """Change the timeout."""
        await run_command(self.coordinator.async_set_sleep_timeout(int(value)))
