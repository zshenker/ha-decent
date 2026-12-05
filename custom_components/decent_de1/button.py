"""Buttons for the Decent Espresso integration."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import DecentConfigEntry, DecentCoordinator
from .entity import DecentEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up DE1 buttons."""
    async_add_entities([DecentRefreshProfilesButton(entry.runtime_data)])


class DecentRefreshProfilesButton(DecentEntity, ButtonEntity):
    """Re-read every profile's title from the tablet."""

    _attr_translation_key = "refresh_profiles"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: DecentCoordinator) -> None:
        """Initialize the button."""
        super().__init__(coordinator, "refresh_profiles")

    async def async_press(self) -> None:
        """Refresh the profile list and titles."""
        await self.coordinator.async_refresh_profiles(force=True)
