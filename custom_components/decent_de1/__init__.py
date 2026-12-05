"""The Decent Espresso integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_entry_oauth2_flow, config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import DecentClient
from .const import CONF_AUTH_KEY, DEFAULT_PORT, DOMAIN
from .coordinator import DecentConfigEntry, DecentCoordinator
from .services import async_setup_services
from .visualizer import (
    VisualizerAuthError,
    VisualizerClient,
    VisualizerError,
    async_register_visualizer,
    is_visualizer_entry,
)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions and the Visualizer sign-in."""
    async_setup_services(hass)
    async_register_visualizer(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a DE1, or a Visualizer account."""
    if is_visualizer_entry(entry):
        return await _async_setup_visualizer(hass, entry)

    client = DecentClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data.get(CONF_PORT, DEFAULT_PORT),
        entry.data.get(CONF_AUTH_KEY),
    )
    coordinator = DecentCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_setup_visualizer(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a Visualizer.coffee account."""
    async_register_visualizer(hass)
    try:
        implementation = (
            await config_entry_oauth2_flow.async_get_config_entry_implementation(
                hass, entry
            )
        )
    except ValueError as err:
        raise ConfigEntryNotReady("Visualizer sign-in is not available") from err
    session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)

    async def _token() -> str:
        await session.async_ensure_token_valid()
        return session.token["access_token"]

    client = VisualizerClient(async_get_clientsession(hass), _token)
    try:
        await client.me()
    except VisualizerAuthError as err:
        raise ConfigEntryAuthFailed("Visualizer rejected the sign-in") from err
    except VisualizerError as err:
        raise ConfigEntryNotReady(str(err)) from err
    entry.runtime_data = client
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if is_visualizer_entry(entry):
        return True
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_options_updated(hass: HomeAssistant, entry: DecentConfigEntry) -> None:
    """Reload when the polling options change."""
    await hass.config_entries.async_reload(entry.entry_id)
