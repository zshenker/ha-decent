"""Visualizer.coffee support: link DE1 shots to their Visualizer pages.

Link only: the DE1 app's own Visualizer extension uploads shots; this finds
each uploaded shot by its start time and records its link. Sign-in is OAuth
with PKCE (no client secret), as Visualizer recommends for distributed apps.
API: https://apidocs.visualizer.coffee/
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_entry_oauth2_flow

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
# Start times can differ by a second between the app and Visualizer's parser.
CLOCK_TOLERANCE = 2


class VisualizerError(Exception):
    """Visualizer request failed."""


class VisualizerAuthError(VisualizerError):
    """Visualizer rejected the token."""


class VisualizerClient:
    """Minimal read-only Visualizer API client."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token_getter: Callable[[], Awaitable[str]],
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._token_getter = token_getter

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        token = await self._token_getter()
        try:
            async with asyncio.timeout(TIMEOUT):
                async with self._session.get(
                    f"{VISUALIZER_API}{path}",
                    params=params,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                    },
                ) as resp:
                    if resp.status in (401, 403):
                        raise VisualizerAuthError(f"HTTP {resp.status}")
                    if resp.status >= 400:
                        raise VisualizerError(f"GET {path} returned HTTP {resp.status}")
                    return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise VisualizerError(f"GET {path} failed: {err!r}") from err

    async def me(self) -> dict[str, Any]:
        """Return the signed-in account (id, name)."""
        result = await self._get("/me")
        if not isinstance(result, dict) or "id" not in result:
            raise VisualizerError("Unexpected /me payload")
        return result

    async def find_shot(self, clock: float) -> str | None:
        """Return the ID of the account's shot that started at ``clock``."""
        day = datetime.fromtimestamp(clock, UTC).date().isoformat()
        result = await self._get("/shots", {"start_date": day, "items": 100})
        items = result.get("data") if isinstance(result, dict) else None
        for item in items or []:
            try:
                if abs(int(item["clock"]) - int(clock)) <= CLOCK_TOLERANCE:
                    return str(item["id"])
            except (KeyError, TypeError, ValueError):
                continue
        return None

    @staticmethod
    def shot_url(shot_id: str) -> str:
        """Return the shot's web page."""
        return VISUALIZER_SHOT_URL.format(id=shot_id)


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
