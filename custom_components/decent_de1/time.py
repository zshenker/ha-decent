"""Wake times of Decaid's wake schedules."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import APP_DECAID
from .coordinator import DecentConfigEntry
from .entity import DecentScheduleEntity, async_add_schedule_entities, run_command

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a wake time for each of Decaid's wake schedules."""
    coordinator = entry.runtime_data
    if coordinator.backend.app == APP_DECAID:
        async_add_schedule_entities(coordinator, async_add_entities, WakeScheduleTime)


class WakeScheduleTime(DecentScheduleEntity, TimeEntity):
    """When one of Decaid's wake schedules wakes the machine (the tablet's time)."""

    _attr_translation_key = "wake_schedule_time"
    _attr_entity_category = EntityCategory.CONFIG
    _key_suffix = "time"

    @property
    def native_value(self) -> time | None:
        """Return the wake time."""
        schedule = self.schedule
        if schedule is None:
            return None
        try:
            hour, minute = (int(part) for part in schedule["time"].split(":"))
            return time(hour, minute)
        except ValueError:
            return None

    async def async_set_value(self, value: time) -> None:
        """Change the wake time."""
        await run_command(
            self.coordinator.async_update_schedule(
                self.schedule_id, {"time": f"{value.hour:02d}:{value.minute:02d}"}
            )
        )
