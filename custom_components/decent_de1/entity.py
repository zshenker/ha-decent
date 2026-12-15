"""Base entity for the Decent Espresso integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import DecentError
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


async def run_command(command: Awaitable[Any]) -> Any:
    """Await a command for the tablet; its failure becomes a Home Assistant error."""
    try:
        return await command
    except DecentError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"error": str(err)},
        ) from err


class DecentScheduleEntity(DecentEntity):
    """An entity for one of Decaid's wake schedules."""

    def __init__(self, coordinator: DecentCoordinator, schedule_id: str, number: int) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, f"wake_schedule_{schedule_id}_{self._key_suffix}")
        self.schedule_id = schedule_id
        self._attr_translation_placeholders = {"number": str(number)}

    _key_suffix = ""

    @property
    def schedule(self) -> dict[str, Any] | None:
        """The schedule, while Decaid still has it."""
        return next(
            (s for s in self.coordinator.wake_schedules if s["id"] == self.schedule_id), None
        )

    @property
    def available(self) -> bool:
        """Unavailable once the schedule is deleted in Decaid."""
        return super().available and self.schedule is not None


@callback
def async_add_schedule_entities(
    coordinator: DecentCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factory: Callable[[DecentCoordinator, str, int], DecentScheduleEntity],
) -> None:
    """Add entities for each wake schedule, now and when Decaid gets new ones."""
    known: set[str] = set()

    @callback
    def _add() -> None:
        new = []
        for schedule in coordinator.wake_schedules:
            if schedule["id"] not in known:
                known.add(schedule["id"])
                # Numbered in the order first seen, so numbers don't shift
                # when a schedule is deleted.
                new.append(factory(coordinator, schedule["id"], len(known)))
        if new:
            async_add_entities(new)

    _add()
    coordinator.config_entry.async_on_unload(coordinator.async_add_listener(_add))
