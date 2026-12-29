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
    """Set up DE1 buttons (Stop and the scale's tare: Decaid only)."""
    coordinator = entry.runtime_data
    buttons: list[ButtonEntity] = [DecentRefreshProfilesButton(coordinator)]
    if coordinator.backend.app == APP_DECAID:
        buttons += [StopButton(coordinator), TareScaleButton(coordinator)]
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


class StopButton(DecentEntity, ButtonEntity):
    """Stop the shot, steam, water or flush that is running.

    It isn't made unavailable while the machine is idle: Home Assistant drops
    presses of unavailable buttons, and its state can lag the machine's.
    """

    _attr_translation_key = "stop"

    def __init__(self, coordinator: DecentCoordinator) -> None:
        """Initialize the button."""
        super().__init__(coordinator, "stop")

    async def async_press(self) -> None:
        """Stop (does nothing when nothing is running)."""
        await run_command(self.coordinator.async_stop())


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
