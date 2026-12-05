"""Actions for the Decent Espresso integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .api import SHOT_ID_RE, UPLOAD_NAME_RE, DecentApiError, DecentError
from .const import DOMAIN
from .coordinator import DecentConfigEntry, DecentCoordinator
from .models import parse_profile, parse_sdb_row, parse_shot
from .visualizer import VisualizerError, is_visualizer_entry, loaded_visualizer

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_FILENAME = "filename"
ATTR_CONTENT = "content"
ATTR_SHOT_ID = "shot_id"
ATTR_LIMIT = "limit"
ATTR_INCLUDE_CURVES = "include_curves"
ATTR_INCLUDE_METADATA = "include_metadata"
ATTR_INCLUDE_CONTENT = "include_content"
ATTR_SELECT = "select"
ATTR_COUNT = "count"

SERVICE_LIST_PROFILES = "list_profiles"
SERVICE_GET_PROFILE = "get_profile"
SERVICE_UPLOAD_PROFILE = "upload_profile"
SERVICE_LIST_SHOTS = "list_shots"
SERVICE_GET_SHOT = "get_shot"
SERVICE_PLAN_NEXT_SHOT = "plan_next_shot"
SERVICE_SET_BREW_COUNT = "set_brew_count"

_ENTRY = {vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string}

_SHOT_ID = vol.All(cv.string, vol.Match(SHOT_ID_RE.pattern))

SCHEMAS: dict[str, vol.Schema] = {
    SERVICE_LIST_PROFILES: vol.Schema(_ENTRY),
    SERVICE_GET_PROFILE: vol.Schema(
        {
            **_ENTRY,
            vol.Required(ATTR_FILENAME): cv.string,
            vol.Optional(ATTR_INCLUDE_CONTENT, default=True): cv.boolean,
        }
    ),
    SERVICE_UPLOAD_PROFILE: vol.Schema(
        {
            **_ENTRY,
            vol.Required(ATTR_FILENAME): vol.All(cv.string, vol.Match(UPLOAD_NAME_RE.pattern)),
            vol.Required(ATTR_CONTENT): cv.string,
            vol.Optional(ATTR_SELECT, default=False): cv.boolean,
        }
    ),
    SERVICE_LIST_SHOTS: vol.Schema(
        {
            **_ENTRY,
            vol.Optional(ATTR_LIMIT, default=20): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=10000)
            ),
            vol.Optional(ATTR_INCLUDE_METADATA, default=False): cv.boolean,
        }
    ),
    SERVICE_GET_SHOT: vol.Schema(
        {
            **_ENTRY,
            vol.Required(ATTR_SHOT_ID): _SHOT_ID,
            vol.Optional(ATTR_INCLUDE_CURVES, default=False): cv.boolean,
        }
    ),
    SERVICE_PLAN_NEXT_SHOT: vol.Schema({**_ENTRY, vol.Required(ATTR_SHOT_ID): _SHOT_ID}),
    SERVICE_SET_BREW_COUNT: vol.Schema(
        {
            **_ENTRY,
            vol.Required(ATTR_COUNT): vol.All(vol.Coerce(int), vol.Range(min=0)),
            vol.Optional(ATTR_SHOT_ID): _SHOT_ID,
        }
    ),
}


def _coordinator(hass: HomeAssistant, call: ServiceCall) -> DecentCoordinator:
    entry_id = call.data[ATTR_CONFIG_ENTRY_ID]
    entry: DecentConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN or is_visualizer_entry(entry):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_found",
            translation_placeholders={"entry_id": entry_id},
        )
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_loaded",
            translation_placeholders={"title": entry.title},
        )
    return entry.runtime_data


type _Handler = Callable[
    [HomeAssistant, DecentCoordinator, ServiceCall], Awaitable[ServiceResponse]
]


def _wrap(
    hass: HomeAssistant, handler: _Handler
) -> Callable[[ServiceCall], Awaitable[ServiceResponse]]:
    @wraps(handler)
    async def _call(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        try:
            return await handler(hass, coordinator, call)
        except DecentError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    return _call


async def _list_profiles(
    hass: HomeAssistant, coordinator: DecentCoordinator, call: ServiceCall
) -> ServiceResponse:
    await coordinator.async_refresh_profiles()
    current = coordinator.current_profile_file
    return {
        "profiles": [
            {
                "filename": info.filename,
                "title": info.title,
                "hidden": info.hidden,
                "beverage_type": info.beverage_type,
                "active": info.filename == current,
            }
            for info in sorted(coordinator.profiles.values(), key=lambda i: i.title.casefold())
        ]
    }


async def _get_profile(
    hass: HomeAssistant, coordinator: DecentCoordinator, call: ServiceCall
) -> ServiceResponse:
    filename = call.data[ATTR_FILENAME]
    if not filename.endswith(".tcl"):
        filename = f"{filename}.tcl"
    if filename not in await coordinator.client.list_profiles():
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_profile",
            translation_placeholders={"profile": filename},
        )
    content = await coordinator.client.get_profile(filename)
    info = parse_profile(filename, content)
    result: dict[str, Any] = {
        "filename": filename,
        "title": info.title,
        "hidden": info.hidden,
        "beverage_type": info.beverage_type,
    }
    if call.data[ATTR_INCLUDE_CONTENT]:
        result["content"] = content
    return result


async def _upload_profile(
    hass: HomeAssistant, coordinator: DecentCoordinator, call: ServiceCall
) -> ServiceResponse:
    filename = call.data[ATTR_FILENAME]
    content = call.data[ATTR_CONTENT]
    info = parse_profile(filename, content)
    await coordinator.client.upload_profile(filename, content)
    await coordinator.async_refresh_profiles()
    if call.data[ATTR_SELECT]:
        await coordinator.async_select_profile(filename)
    return {"filename": filename, "title": info.title}


async def _list_shots(
    hass: HomeAssistant, coordinator: DecentCoordinator, call: ServiceCall
) -> ServiceResponse:
    limit = call.data[ATTR_LIMIT]
    if call.data[ATTR_INCLUDE_METADATA]:
        try:
            shots = await coordinator.client.list_shots_sdb()
        except DecentApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="sdb_unavailable",
            ) from err
        rows = [parse_sdb_row(row) for row in shots if isinstance(row, dict)]
        rows.sort(key=lambda r: r["time"] or "", reverse=True)
        return {"shots": rows[:limit]}
    ids = await coordinator.client.list_shots()
    return {"shots": [{"shot_id": shot_id} for shot_id in reversed(ids[-limit:])]}


async def _get_shot(
    hass: HomeAssistant, coordinator: DecentCoordinator, call: ServiceCall
) -> ServiceResponse:
    shot_id = call.data[ATTR_SHOT_ID]
    try:
        data = await coordinator.client.get_shot(shot_id)
    except DecentApiError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="shot_not_found",
            translation_placeholders={"shot_id": shot_id},
        ) from err
    summary = parse_shot(shot_id, data)
    if (client := loaded_visualizer(hass)) and summary.time:
        try:
            if found := await client.find_shot(summary.time.timestamp()):
                summary.visualizer_url = client.shot_url(found)
        except VisualizerError:
            pass
    result: dict[str, Any] = {"summary": summary.as_dict()}
    if call.data[ATTR_INCLUDE_CURVES]:
        result["shot"] = data
    return result


async def _plan_next_shot(
    hass: HomeAssistant, coordinator: DecentCoordinator, call: ServiceCall
) -> ServiceResponse:
    shot_id = call.data[ATTR_SHOT_ID]
    try:
        await coordinator.client.plan_next_shot(shot_id)
    except DecentApiError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="dye_unavailable",
        ) from err
    await coordinator.async_request_refresh()
    return None


async def _set_brew_count(
    hass: HomeAssistant, coordinator: DecentCoordinator, call: ServiceCall
) -> ServiceResponse:
    await coordinator.async_set_brew_count(call.data[ATTR_COUNT], call.data.get(ATTR_SHOT_ID))
    return None


HANDLERS: dict[str, tuple[_Handler, SupportsResponse]] = {
    SERVICE_LIST_PROFILES: (_list_profiles, SupportsResponse.ONLY),
    SERVICE_GET_PROFILE: (_get_profile, SupportsResponse.ONLY),
    SERVICE_UPLOAD_PROFILE: (_upload_profile, SupportsResponse.OPTIONAL),
    SERVICE_LIST_SHOTS: (_list_shots, SupportsResponse.ONLY),
    SERVICE_GET_SHOT: (_get_shot, SupportsResponse.ONLY),
    SERVICE_PLAN_NEXT_SHOT: (_plan_next_shot, SupportsResponse.NONE),
    SERVICE_SET_BREW_COUNT: (_set_brew_count, SupportsResponse.NONE),
}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's actions."""
    for name, (handler, supports_response) in HANDLERS.items():
        hass.services.async_register(
            DOMAIN,
            name,
            _wrap(hass, handler),
            schema=SCHEMAS[name],
            supports_response=supports_response,
        )
