"""Client for the DE1 app's "Advanced REST API" plugin.

Plugin: https://github.com/randomcoffeesnob/decent-advanced-rest-api
It runs inside the DE1 app on the machine's tablet (default port 8888).
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import quote

import aiohttp

from .const import DEFAULT_PORT

DEFAULT_TIMEOUT = 10
LONG_TIMEOUT = 30

# Uploaded profile names: the plugin reads the name from a raw "filename:"
# header and splits it on ":" and " ", so keep it to a safe character set.
UPLOAD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}\.tcl$")
SHOT_ID_RE = re.compile(r"^\d{8}T\d{6}$")


def describe_error(err: BaseException) -> str:
    """Describe a request error without the request itself.

    aiohttp's ClientResponseError (and TooManyRedirects) repr includes the
    request URL with its query string and every request header, which would
    put the tablet's auth key or a Visualizer password in the log.
    """
    if isinstance(err, aiohttp.ClientResponseError):
        return f"{type(err).__name__} (HTTP {err.status})"
    return type(err).__name__


class DecentError(Exception):
    """Base error talking to the DE1 tablet."""


class DecentConnectionError(DecentError):
    """The tablet could not be reached."""


class DecentAuthError(DecentError):
    """The tablet rejected the authentication key."""


class DecentApiError(DecentError):
    """The tablet answered with an error or an unexpected payload."""

    def __init__(self, message: str, status: int | None = None) -> None:
        """Initialize the error, with the HTTP status when there was one."""
        super().__init__(message)
        self.status = status


def _safe_segment(name: str) -> str:
    """Quote one path segment, refusing anything that could change the path."""
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        raise ValueError(f"Invalid name: {name!r}")
    return quote(name, safe="")


class DecentClient:
    """Small async client for the Advanced REST API plugin."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        port: int = DEFAULT_PORT,
        auth_key: str | None = None,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._host = host
        self._port = port
        self._auth_key = auth_key or None

    @property
    def base_url(self) -> str:
        """Return the plugin's base URL (also its web dashboard)."""
        return f"http://{self._host}:{self._port}"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> str:
        params = {"auth": self._auth_key} if self._auth_key else None
        url = f"{self.base_url}{path}"
        try:
            async with asyncio.timeout(timeout):
                async with self._session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    data=data,
                    headers=headers,
                ) as resp:
                    text = await resp.text(errors="replace")
                    status = resp.status
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            raise DecentConnectionError(
                f"Error talking to {self.base_url}: {describe_error(err)}"
            ) from None
        if status in (401, 403):
            raise DecentAuthError("The tablet rejected the authentication key")
        if status >= 400:
            raise DecentApiError(f"{method} {path} returned HTTP {status}")
        return text

    async def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        text = await self._request(method, path, **kwargs)
        try:
            return json.loads(text)
        except ValueError as err:
            raise DecentApiError(f"{method} {path} did not return JSON") from err

    # Machine state -------------------------------------------------------

    async def get_status(self) -> dict[str, Any]:
        """GET /api/status: whether the machine is awake (plus counts when awake)."""
        result = await self._json("GET", "/api/status")
        if not isinstance(result, dict):
            raise DecentApiError("Unexpected /api/status payload")
        return result

    async def get_details(self) -> dict[str, Any]:
        """GET /api/status/details: state, substate and state-dependent data."""
        result = await self._json("GET", "/api/status/details")
        if not isinstance(result, dict) or "state" not in result:
            raise DecentApiError("Unexpected /api/status/details payload")
        return result

    async def set_active(self, active: bool) -> None:
        """POST /api/status: wake the machine (idle) or put it to sleep."""
        await self._request(
            "POST",
            "/api/status",
            json_body={"active": "true" if active else "false"},
        )

    # Profiles ------------------------------------------------------------

    async def list_profiles(self) -> list[str]:
        """GET /api/profile: profile file names (e.g. ``filter3.tcl``)."""
        result = await self._json("GET", "/api/profile")
        if not isinstance(result, list):
            raise DecentApiError("Unexpected /api/profile payload")
        return [str(name) for name in result]

    async def get_profile(self, filename: str) -> str:
        """GET /api/profile/{file}: the profile's raw Tcl content."""
        return await self._request(
            "GET", f"/api/profile/{_safe_segment(filename)}", timeout=LONG_TIMEOUT
        )

    async def select_profile(self, filename: str) -> None:
        """PUT /api/profile/{file}: make an existing profile the active one."""
        text = await self._request("PUT", f"/api/profile/{_safe_segment(filename)}")
        # On an unknown name the plugin answers 200 with the profile list.
        if text.lstrip().startswith("["):
            raise DecentApiError(f"Profile {filename!r} not found on the tablet")

    async def upload_profile(self, filename: str, content: str) -> None:
        """POST /api/profile/: add a profile; an existing file is overwritten."""
        if not UPLOAD_NAME_RE.match(filename):
            raise ValueError(f"Invalid profile file name: {filename!r}")
        await self._request(
            "POST",
            "/api/profile/",
            data=content.encode(),
            headers={"filename": filename, "Content-Type": "text/plain"},
            timeout=LONG_TIMEOUT,
        )

    # Shots ---------------------------------------------------------------

    async def list_shots(self) -> list[str]:
        """GET /api/shot/: shot IDs (``YYYYMMDDTHHMMSS``), oldest first."""
        result = await self._json("GET", "/api/shot/", timeout=LONG_TIMEOUT)
        if not isinstance(result, list):
            raise DecentApiError("Unexpected /api/shot/ payload")
        ids = {str(name).removesuffix(".shot") for name in result if str(name).endswith(".shot")}
        return sorted(i for i in ids if SHOT_ID_RE.match(i))

    async def get_shot(self, shot_id: str) -> dict[str, Any]:
        """GET /api/v2/shot/{id}: one shot as JSON (metadata and curves)."""
        if not SHOT_ID_RE.match(shot_id):
            raise ValueError(f"Invalid shot ID: {shot_id!r}")
        result = await self._json("GET", f"/api/v2/shot/{shot_id}", timeout=LONG_TIMEOUT)
        if not isinstance(result, dict):
            raise DecentApiError("Unexpected shot payload")
        return result

    async def get_shot_legacy(self, shot_id: str) -> str:
        """GET /api/shot/{id}.shot: one shot in the app's Tcl format."""
        if not SHOT_ID_RE.match(shot_id):
            raise ValueError(f"Invalid shot ID: {shot_id!r}")
        return await self._request("GET", f"/api/shot/{shot_id}.shot", timeout=LONG_TIMEOUT)

    async def list_shots_sdb(self) -> list[dict[str, Any]]:
        """GET /api/v2/shots: shot metadata from the SDB extension's database.

        Needs the SDB extension enabled in the DE1 app.
        """
        result = await self._json("GET", "/api/v2/shots", timeout=LONG_TIMEOUT)
        if not isinstance(result, list):
            raise DecentApiError("Unexpected /api/v2/shots payload")
        return result

    async def plan_next_shot(self, shot_id: str) -> None:
        """PUT /api/v2/shot/{id}: copy a shot's beans/grind/dose into the next shot.

        Needs the DYE (Describe Your Espresso) extension enabled in the DE1 app.
        """
        if not SHOT_ID_RE.match(shot_id):
            raise ValueError(f"Invalid shot ID: {shot_id!r}")
        await self._request("PUT", f"/api/v2/shot/{shot_id}")
