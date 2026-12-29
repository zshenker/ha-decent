"""Power switch for the Decent Espresso integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import DecentError
from .backend import DecentBusyError
from .const import APP_DECAID, DOMAIN
from .coordinator import DecentConfigEntry, DecentCoordinator
from .entity import DecentEntity, DecentScheduleEntity, async_add_schedule_entities, run_command

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the DE1 power switch, and Decaid's wake schedules."""
    coordinator = entry.runtime_data
    async_add_entities([DecentPowerSwitch(coordinator)])
    if coordinator.backend.app == APP_DECAID:
        async_add_schedule_entities(coordinator, async_add_entities, WakeScheduleSwitch)


class DecentPowerSwitch(DecentEntity, SwitchEntity):
    """Wakes the machine (on) or puts it to sleep (off)."""

    _attr_translation_key = "power"

    def __init__(self, coordinator: DecentCoordinator) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, "power")

    @property
    def is_on(self) -> bool:
        """Return True while the machine is awake, or asked to wake."""
        target = self.coordinator.power_target
        return self.coordinator.data.is_awake if target is None else target

    async def _set(self, active: bool) -> None:
        try:
            await self.coordinator.async_set_active(active)
        except DecentBusyError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="machine_busy"
            ) from err
        except DecentError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Wake the machine."""
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Put the machine to sleep."""
        await self._set(False)


_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class WakeScheduleSwitch(DecentScheduleEntity, SwitchEntity):
    """Turns one of Decaid's wake schedules on or off."""

    _attr_translation_key = "wake_schedule"
    _key_suffix = "enabled"

    @property
    def is_on(self) -> bool | None:
        """Return True while the schedule is enabled."""
        schedule = self.schedule
        return schedule["enabled"] if schedule else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The wake time, days (every day when empty) and keep-awake minutes."""
        schedule = self.schedule
        if schedule is None:
            return None
        return {
            "time": schedule["time"],
            "days": [_DAYS[d - 1] for d in schedule["days"] if 1 <= d <= 7] or list(_DAYS),
            "keep_awake_minutes": schedule["keep_awake"],
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the schedule."""
        await run_command(
            self.coordinator.async_update_schedule(self.schedule_id, {"enabled": True})
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the schedule."""
        await run_command(
            self.coordinator.async_update_schedule(self.schedule_id, {"enabled": False})
        )
