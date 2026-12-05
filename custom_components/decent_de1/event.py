"""Shot event for the Decent Espresso integration."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import EVENT_SHOT_COMPLETED, EVENT_VISUALIZER_LINKED
from .coordinator import DecentConfigEntry, DecentCoordinator
from .entity import DecentEntity
from .models import ShotSummary

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the DE1 shot event."""
    async_add_entities([DecentShotEvent(entry.runtime_data)])


class DecentShotEvent(DecentEntity, EventEntity):
    """Fires when a new shot is saved, with its summary as attributes."""

    _attr_translation_key = "shot"
    _attr_event_types = [EVENT_SHOT_COMPLETED, EVENT_VISUALIZER_LINKED]  # noqa: RUF012

    def __init__(self, coordinator: DecentCoordinator) -> None:
        """Initialize the event entity."""
        super().__init__(coordinator, "shot")

    async def async_added_to_hass(self) -> None:
        """Listen for new shots."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_shot_listener(self._handle_shot)
        )

    @callback
    def _handle_shot(self, event_type: str, shot: ShotSummary) -> None:
        self._trigger_event(event_type, shot.as_dict())
        self.async_write_ha_state()
