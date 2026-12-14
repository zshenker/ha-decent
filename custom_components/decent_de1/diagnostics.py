"""Diagnostics for the Decent Espresso integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONF_AUTH_KEY
from .coordinator import DecentConfigEntry
from .visualizer import is_visualizer_entry

TO_REDACT = {CONF_AUTH_KEY, CONF_HOST, "bean_notes", "notes"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DecentConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    if is_visualizer_entry(entry):
        return {"entry_type": "visualizer", "loaded": entry.state.value}
    coordinator = entry.runtime_data
    data = coordinator.data
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "app": coordinator.backend.app,
        "live_feeds": sorted(coordinator.feeds),
        "update_interval": (
            coordinator.update_interval.total_seconds() if coordinator.update_interval else None
        ),
        "state": data.state if data else None,
        "details": async_redact_data(data.details, TO_REDACT) if data else None,
        "sticky": async_redact_data(data.sticky, TO_REDACT) if data else None,
        "machine": {
            "model": coordinator.machine.model,
            "app_version": coordinator.machine.app_version,
            "firmware_version": coordinator.machine.firmware_version,
            "tablet_model": coordinator.machine.tablet_model,
        },
        "profile_count": len(coordinator.profiles),
        "current_profile_file": coordinator.current_profile_file,
        "last_shot": (
            async_redact_data(coordinator.last_shot.as_dict(), TO_REDACT)
            if coordinator.last_shot
            else None
        ),
    }
