"""The Decent Espresso integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import (
    config_entry_oauth2_flow,
    config_validation as cv,
    entity_registry as er,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import DecentAuthError, DecentError
from .backend import async_connect
from .const import (
    APP_DECAID,
    AUTH_METHOD_PASSWORD,
    CONF_AUTH_METHOD,
    DECAID_ONLY_KEYS,
    DECAID_ONLY_PREFIXES,
    DOMAIN,
    LOGGER,
)
from .coordinator import DecentConfigEntry, DecentCoordinator
from .sensor import SENSORS
from .services import async_setup_services
from .visualizer import (
    VisualizerAuthError,
    VisualizerClient,
    VisualizerError,
    async_register_visualizer,
    basic_auth,
    is_visualizer_entry,
)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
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

    try:
        backend = await async_connect(hass, entry.data)
    except DecentAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except DecentError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from None
    LOGGER.debug("The DE1 tablet runs %s", backend.app_name)
    coordinator = DecentCoordinator(hass, entry, backend)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    coordinator.async_start_push()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_remove_other_app_entities(hass, entry, backend.app)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


def _entity_app(key: str) -> str | None:
    """The only app that has the entity with this key (None: both)."""
    if key in DECAID_ONLY_KEYS or key.startswith(DECAID_ONLY_PREFIXES):
        return APP_DECAID
    for description in SENSORS:
        if description.key == key and description.apps is not None:
            return next(iter(description.apps)) if len(description.apps) == 1 else None
    return None


def _async_remove_other_app_entities(hass: HomeAssistant, entry: ConfigEntry, app: str) -> None:
    """Remove entities only the other app has, left from before the tablet switched.

    Otherwise they stay behind as unavailable.
    """
    registry = er.async_get(hass)
    prefix = f"{entry.entry_id}_"
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if not entity.unique_id.startswith(prefix):
            continue
        other = _entity_app(entity.unique_id.removeprefix(prefix))
        if other is not None and other != app:
            LOGGER.debug("Removing %s: the tablet no longer runs %s", entity.entity_id, other)
            registry.async_remove(entity.entity_id)


async def _async_setup_visualizer(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a Visualizer.coffee account."""
    if entry.data.get(CONF_AUTH_METHOD) == AUTH_METHOD_PASSWORD:
        client = VisualizerClient(
            async_get_clientsession(hass),
            basic_auth(entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD]),
        )
        return await _async_check_visualizer(hass, entry, client)

    async_register_visualizer(hass)
    try:
        implementation = await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, entry
        )
    except ValueError as err:
        raise ConfigEntryNotReady("Visualizer sign-in is not available") from err
    session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)

    async def _bearer() -> str:
        await session.async_ensure_token_valid()
        return f"Bearer {session.token['access_token']}"

    return await _async_check_visualizer(
        hass, entry, VisualizerClient(async_get_clientsession(hass), _bearer)
    )


async def _async_check_visualizer(
    hass: HomeAssistant, entry: ConfigEntry, client: VisualizerClient
) -> bool:
    """Check the sign-in works, then keep the client."""
    try:
        await client.me()
    except VisualizerAuthError as err:
        raise ConfigEntryAuthFailed("Visualizer rejected the sign-in") from err
    except VisualizerError as err:
        raise ConfigEntryNotReady(str(err)) from err
    entry.runtime_data = client
    # DE1s already running link their current shot now, not at their next restart.
    for other in hass.config_entries.async_loaded_entries(DOMAIN):
        if isinstance(getattr(other, "runtime_data", None), DecentCoordinator):
            other.runtime_data.async_visualizer_added()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if is_visualizer_entry(entry):
        return True
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_options_updated(hass: HomeAssistant, entry: DecentConfigEntry) -> None:
    """Reload when the polling options change."""
    await hass.config_entries.async_reload(entry.entry_id)
