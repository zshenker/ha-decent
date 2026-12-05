"""Profile select for the Decent Espresso integration."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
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
    """Set up the DE1 profile select."""
    async_add_entities([DecentProfileSelect(entry.runtime_data)])


class DecentProfileSelect(DecentEntity, SelectEntity):
    """Choose the active brewing profile, by title."""

    _attr_translation_key = "profile"

    def __init__(self, coordinator: DecentCoordinator) -> None:
        """Initialize the select."""
        super().__init__(coordinator, "profile")

    def _labels(self) -> dict[str, str]:
        """Map option label -> file name (hidden profiles left out)."""
        current = self.coordinator.current_profile_file
        visible = [
            info
            for name, info in self.coordinator.profiles.items()
            if not info.hidden or name == current
        ]
        counts: dict[str, int] = {}
        for info in visible:
            counts[info.title] = counts.get(info.title, 0) + 1
        labels = {
            (
                info.title
                if counts[info.title] == 1
                else f"{info.title} ({info.filename.removesuffix('.tcl')})"
            ): info.filename
            for info in visible
        }
        return dict(sorted(labels.items(), key=lambda item: item[0].casefold()))

    @property
    def available(self) -> bool:
        """Return True once the profile list is known."""
        return super().available and bool(self.coordinator.profiles)

    @property
    def options(self) -> list[str]:
        """Return the profile titles."""
        return list(self._labels())

    @property
    def current_option(self) -> str | None:
        """Return the active profile's title."""
        current = self.coordinator.current_profile_file
        if current is None:
            return None
        for label, filename in self._labels().items():
            if filename == current:
                return label
        return None

    async def async_select_option(self, option: str) -> None:
        """Make the chosen profile active."""
        filename = self._labels().get(option)
        if filename is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_profile",
                translation_placeholders={"profile": option},
            )
        try:
            await self.coordinator.async_select_profile(filename)
        except DecentError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
