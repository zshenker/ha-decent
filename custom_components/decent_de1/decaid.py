"""Client for Decaid, Decent's newer app for the DE1 (formerly "REA").

App: https://github.com/decentespresso/decaid
It serves a REST API on the tablet (default port 8080). The machine, profile
and shot routes need no credentials. API reference: ``assets/api/rest_v1.yml``
in the app's repository.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import re
from typing import Any
from urllib.parse import quote

import aiohttp

from .api import DecentApiError, DecentConnectionError, describe_error
from .const import DEFAULT_DECAID_PORT, LOGGER

DEFAULT_TIMEOUT = 10
LONG_TIMEOUT = 30
# Shot IDs: UUIDs for Decaid's own shots, "de1app-<clock>" for imported ones.
DECAID_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,99}$")
# WebSocket feeds (ws/v1/...): pinged so a vanished tablet is noticed, and
# reopened after a growing pause when they drop.
WS_HEARTBEAT = 30
WS_RETRY_MIN = 5
WS_RETRY_MAX = 300


class DecaidClient:
    """Small async client for Decaid's REST API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        port: int = DEFAULT_DECAID_PORT,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._host = host
        self._port = port

    @property
    def base_url(self) -> str:
        """Return the API's base URL."""
        return f"http://{self._host}:{self._port}"

    @property
    def host(self) -> str:
        """Return the tablet's address."""
        return self._host

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Any:
        url = f"{self.base_url}{path}"
        try:
            async with asyncio.timeout(timeout):
                async with self._session.request(
                    method, url, params=params, json=json_body
                ) as resp:
                    text = await resp.text(errors="replace")
                    status = resp.status
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            raise DecentConnectionError(
                f"Error talking to Decaid at {self.base_url}: {describe_error(err)}"
            ) from None
        if status >= 400:
            raise DecentApiError(f"{method} {path} returned HTTP {status}", status)
        if not text.strip():
            return None
        try:
            return json.loads(text)
        except ValueError:
            raise DecentApiError(f"{method} {path} did not return JSON") from None

    async def _object(self, path: str, **kwargs: Any) -> dict[str, Any]:
        result = await self._request("GET", path, **kwargs)
        if not isinstance(result, dict):
            raise DecentApiError(f"Unexpected {path} payload")
        return result

    # App and machine -----------------------------------------------------

    async def get_info(self) -> dict[str, Any]:
        """GET /api/v1/info: the app's build (version, build number)."""
        result = await self._object("/api/v1/info")
        if "version" not in result:
            raise DecentApiError("Unexpected /api/v1/info payload")
        return result

    async def get_machine_info(self) -> dict[str, Any]:
        """GET /api/v1/machine/info: model, firmware and serial number."""
        return await self._object("/api/v1/machine/info")

    async def get_state(self) -> dict[str, Any]:
        """GET /api/v1/machine/state: state, temperatures, pressure and flow.

        Decaid answers 500 while no machine is connected to it.
        """
        try:
            result = await self._object("/api/v1/machine/state")
        except DecentApiError as err:
            if "HTTP 500" in str(err):
                raise DecentApiError("Decaid is running but has no DE1 connected") from None
            raise
        if not isinstance(result.get("state"), dict):
            raise DecentApiError("Unexpected /api/v1/machine/state payload")
        return result

    async def set_state(self, state: str) -> None:
        """PUT /api/v1/machine/state/{state}: e.g. ``idle`` to wake, ``sleeping``."""
        await self._request("PUT", f"/api/v1/machine/state/{quote(state, safe='')}")

    async def get_water_levels(self) -> dict[str, Any]:
        """GET /api/v1/machine/waterLevels: tank level and refill threshold (mm)."""
        return await self._object("/api/v1/machine/waterLevels")

    async def get_settings(self) -> dict[str, Any]:
        """GET /api/v1/settings: app settings, including the tablet's charging state."""
        return await self._object("/api/v1/settings")

    # Workflow and profiles -----------------------------------------------

    async def get_workflow(self) -> dict[str, Any]:
        """GET /api/v1/workflow: the active profile, dose, grinder and coffee."""
        return await self._object("/api/v1/workflow")

    async def update_workflow(self, patch: dict[str, Any]) -> dict[str, Any]:
        """PUT /api/v1/workflow: change part of the workflow (e.g. its profile)."""
        result = await self._request(
            "PUT", "/api/v1/workflow", json_body=patch, timeout=LONG_TIMEOUT
        )
        return result if isinstance(result, dict) else {}

    async def list_profiles(self) -> list[dict[str, Any]]:
        """GET /api/v1/profiles: visible profile records (id, profile, isDefault)."""
        result = await self._request("GET", "/api/v1/profiles", timeout=LONG_TIMEOUT)
        if not isinstance(result, list):
            raise DecentApiError("Unexpected /api/v1/profiles payload")
        return [r for r in result if isinstance(r, dict) and isinstance(r.get("profile"), dict)]

    # Shots ---------------------------------------------------------------

    async def list_shots(self, limit: int = 20, offset: int = 0) -> dict[str, Any]:
        """GET /api/v1/shots: newest first, without measurements."""
        result = await self._object(
            "/api/v1/shots",
            params={"limit": limit, "offset": offset, "order": "desc"},
            timeout=LONG_TIMEOUT,
        )
        if not isinstance(result.get("items"), list):
            raise DecentApiError("Unexpected /api/v1/shots payload")
        return result

    async def get_shot(self, shot_id: str) -> dict[str, Any]:
        """GET /api/v1/shots/{id}: one shot, with its measurements."""
        if not DECAID_ID_RE.match(shot_id):
            raise ValueError(f"Invalid shot ID: {shot_id!r}")
        return await self._object(f"/api/v1/shots/{quote(shot_id, safe='')}", timeout=LONG_TIMEOUT)

    async def update_shot(self, shot_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """PUT /api/v1/shots/{id}: change a shot's annotations (rating, notes)."""
        if not DECAID_ID_RE.match(shot_id):
            raise ValueError(f"Invalid shot ID: {shot_id!r}")
        result = await self._request(
            "PUT", f"/api/v1/shots/{quote(shot_id, safe='')}", json_body=body
        )
        return result if isinstance(result, dict) else {}

    # Presence (wake schedules, auto-sleep) -------------------------------

    async def get_presence(self) -> dict[str, Any]:
        """GET /api/v1/presence/settings: auto-sleep timeout and wake schedules."""
        return await self._object("/api/v1/presence/settings")

    async def update_presence(self, body: dict[str, Any]) -> None:
        """POST /api/v1/presence/settings (partial update)."""
        await self._request("POST", "/api/v1/presence/settings", json_body=body)

    async def update_schedule(self, schedule_id: str, body: dict[str, Any]) -> None:
        """PUT /api/v1/presence/schedules/{id} (partial update)."""
        if not DECAID_ID_RE.match(schedule_id):
            raise ValueError(f"Invalid schedule ID: {schedule_id!r}")
        await self._request(
            "PUT", f"/api/v1/presence/schedules/{quote(schedule_id, safe='')}", json_body=body
        )

    # Scale ---------------------------------------------------------------

    async def get_scale_info(self) -> dict[str, Any] | None:
        """GET /api/v1/scale/info; None when no scale is connected (HTTP 503)."""
        try:
            return await self._object("/api/v1/scale/info")
        except DecentApiError as err:
            if err.status == 503:
                return None
            raise

    async def tare_scale(self) -> None:
        """PUT /api/v1/scale/tare."""
        await self._request("PUT", "/api/v1/scale/tare")

    # Live feeds ----------------------------------------------------------

    async def listen(
        self,
        channel: str,
        on_frame: Callable[[str, Any], None],
        on_connected: Callable[[str, bool], None],
    ) -> None:
        """Follow the ws/v1/{channel} feed until cancelled, reopening it when it drops.

        ``on_frame(channel, data)`` gets each JSON frame, and
        ``on_connected(channel, connected)`` each change of connection.
        """
        url = f"ws://{self._host}:{self._port}/ws/v1/{channel}"
        retry = WS_RETRY_MIN
        while True:
            try:
                async with self._session.ws_connect(url, heartbeat=WS_HEARTBEAT) as ws:
                    on_connected(channel, True)
                    retry = WS_RETRY_MIN
                    async for msg in ws:
                        if msg.type is not aiohttp.WSMsgType.TEXT:
                            continue
                        try:
                            data = json.loads(msg.data)
                        except ValueError:
                            continue
                        on_frame(channel, data)
            except (aiohttp.ClientError, TimeoutError, OSError) as err:
                LOGGER.debug("Decaid feed %s failed: %s", channel, describe_error(err))
            on_connected(channel, False)
            await asyncio.sleep(retry)
            retry = min(retry * 2, WS_RETRY_MAX)
