"""Power switch for the Decent Espresso integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import DecentError
from .const import DOMAIN
from .coordinator import DecentConfigEntry, DecentCoordinator
from .entity import DecentEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the DE1 power switch."""
    async_add_entities([DecentPowerSwitch(entry.runtime_data)])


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
