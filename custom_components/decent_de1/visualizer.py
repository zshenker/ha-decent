"""Visualizer.coffee support: link DE1 shots to their Visualizer pages.

Link only: the DE1 app's own Visualizer extension uploads shots; this finds
each uploaded shot by its start time and records its link. Sign-in is the
account's email and password (HTTP Basic), or OAuth with PKCE when the
integration ships a client ID (Visualizer only lets developer accounts
register OAuth apps).
API: https://apidocs.visualizer.coffee/
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import config_entry_oauth2_flow

from .api import describe_error
from .const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_VISUALIZER,
    VISUALIZER_API,
    VISUALIZER_AUTHORIZE_URL,
    VISUALIZER_CLIENT_ID,
    VISUALIZER_SHOT_URL,
    VISUALIZER_TOKEN_URL,
)

TIMEOUT = 20
# How far apart (seconds) a shot's start may be here and on Visualizer. Decaid's
# time is some 5 s before the first measurement, which Visualizer goes by.
CLOCK_TOLERANCE = 15


class VisualizerError(Exception):
    """Visualizer request failed."""


class VisualizerAuthError(VisualizerError):
    """Visualizer rejected the token."""


class VisualizerClient:
    """Minimal read-only Visualizer API client."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        auth_header: Callable[[], Awaitable[str]],
    ) -> None:
        """Initialize the client with a function returning the Authorization header."""
        self._session = session
        self._auth_header = auth_header

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            authorization = await self._auth_header()
        except ConfigEntryAuthFailed:
            # Visualizer refused to renew the sign-in (OAuth).
            raise VisualizerAuthError("Visualizer refused to renew the sign-in") from None
        except (HomeAssistantError, aiohttp.ClientError) as err:
            raise VisualizerError(
                f"Could not renew the Visualizer sign-in: {describe_error(err)}"
            ) from None
        try:
            async with asyncio.timeout(TIMEOUT):
                async with self._session.get(
                    f"{VISUALIZER_API}{path}",
                    params=params,
                    headers={
                        "Authorization": authorization,
                        "Accept": "application/json",
                    },
                ) as resp:
                    if resp.status in (401, 403):
                        raise VisualizerAuthError(f"HTTP {resp.status}")
                    if resp.status >= 400:
                        raise VisualizerError(f"GET {path} returned HTTP {resp.status}")
                    return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise VisualizerError(f"GET {path} failed: {describe_error(err)}") from None

    async def me(self) -> dict[str, Any]:
        """Return the signed-in account (id, name)."""
        result = await self._get("/me")
        if not isinstance(result, dict) or "id" not in result:
            raise VisualizerError("Unexpected /me payload")
        return result

    async def shots_on_day_of(self, clock: float) -> list[dict[str, Any]]:
        """Return the account's shots that started on the day (UTC) of ``clock``."""
        day = datetime.fromtimestamp(clock, UTC).date().isoformat()
        result = await self._get("/shots", {"start_date": day, "items": 100})
        items = result.get("data") if isinstance(result, dict) else None
        return [item for item in items or [] if isinstance(item, dict)]

    @staticmethod
    def match(items: list[dict[str, Any]], clock: float) -> str | None:
        """Return the ID of the shot in ``items`` that started closest to ``clock``."""
        best: tuple[int, str] | None = None
        for item in items:
            try:
                apart = abs(int(item["clock"]) - int(clock))
                shot_id = str(item["id"])
            except (KeyError, TypeError, ValueError):
                continue
            if apart <= CLOCK_TOLERANCE and (best is None or apart < best[0]):
                best = (apart, shot_id)
        return best[1] if best else None

    async def find_shot(self, clock: float) -> str | None:
        """Return the ID of the account's shot that started at ``clock``."""
        return self.match(await self.shots_on_day_of(clock), clock)

    @staticmethod
    def shot_url(shot_id: str) -> str:
        """Return the shot's web page."""
        return VISUALIZER_SHOT_URL.format(id=shot_id)


def basic_auth(email: str, password: str) -> Callable[[], Awaitable[str]]:
    """Authorization header for email + password sign-in."""
    credentials = base64.b64encode(f"{email}:{password}".encode()).decode()
    header = f"Basic {credentials}"

    async def _header() -> str:
        return header

    return _header


def is_visualizer_entry(entry: ConfigEntry) -> bool:
    """Return True for a Visualizer account entry."""
    return entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_VISUALIZER


@callback
def async_register_visualizer(hass: HomeAssistant) -> bool:
    """Register the PKCE OAuth implementation once. False if not configured."""
    if not VISUALIZER_CLIENT_ID:
        return False
    key = f"{DOMAIN}_visualizer_registered"
    if not hass.data.get(key):
        config_entry_oauth2_flow.async_register_implementation(
            hass,
            DOMAIN,
            config_entry_oauth2_flow.LocalOAuth2ImplementationWithPkce(
                hass,
                DOMAIN,
                VISUALIZER_CLIENT_ID,
                VISUALIZER_AUTHORIZE_URL,
                VISUALIZER_TOKEN_URL,
            ),
        )
        hass.data[key] = True
    return True


def loaded_visualizer(hass: HomeAssistant) -> VisualizerClient | None:
    """Return the client of the first loaded Visualizer entry, if any."""
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if is_visualizer_entry(entry) and isinstance(
            getattr(entry, "runtime_data", None), VisualizerClient
        ):
            return entry.runtime_data
    return None


@callback
def async_visualizer_auth_failed(hass: HomeAssistant, client: VisualizerClient) -> None:
    """Visualizer rejected the sign-in while running: ask for it again now."""
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if is_visualizer_entry(entry) and getattr(entry, "runtime_data", None) is client:
            # Does nothing if a reauth flow for the entry is already open.
            entry.async_start_reauth(hass)
