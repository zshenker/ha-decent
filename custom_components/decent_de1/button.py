"""Buttons for the Decent Espresso integration."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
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
    """Set up DE1 buttons (and Decaid's scale tare)."""
    coordinator = entry.runtime_data
    buttons: list[ButtonEntity] = [DecentRefreshProfilesButton(coordinator)]
    if coordinator.backend.app == APP_DECAID:
        buttons.append(TareScaleButton(coordinator))
    async_add_entities(buttons)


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


class TareScaleButton(DecentEntity, ButtonEntity):
    """Zero the scale connected to Decaid."""

    _attr_translation_key = "tare_scale"

    def __init__(self, coordinator: DecentCoordinator) -> None:
        """Initialize the button."""
        super().__init__(coordinator, "tare_scale")

    @property
    def available(self) -> bool:
        """Available while a scale is connected."""
        return super().available and self.coordinator.data.value("scale_connected") is True

    async def async_press(self) -> None:
        """Tare the scale."""
        await run_command(self.coordinator.async_tare_scale())
