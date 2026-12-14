"""Tests for the HTTP client and the parsers."""

from __future__ import annotations

import asyncio
import base64
import json
import traceback
from typing import Any
from unittest.mock import patch

import aiohttp
from aiohttp import web
from multidict import CIMultiDict, CIMultiDictProxy
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from yarl import URL

from custom_components.decent_de1.api import (
    DecentApiError,
    DecentAuthError,
    DecentClient,
    DecentConnectionError,
)
from custom_components.decent_de1.const import VISUALIZER_API
from custom_components.decent_de1.decaid import DecaidClient
from custom_components.decent_de1.models import (
    filename_from_title,
    parse_profile,
    parse_shot,
)
from custom_components.decent_de1.visualizer import (
    VisualizerAuthError,
    VisualizerClient,
    VisualizerError,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .conftest import load_shot

BASE = "http://192.0.2.10:8888"


async def test_auth_param_and_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The key is sent as ?auth=; 403, bad JSON and connection errors raise."""
    client = DecentClient(async_get_clientsession(hass), "192.0.2.10", 8888, "k3y")
    url = f"{BASE}/api/status/details"
    aioclient_mock.get(url, params={"auth": "k3y"}, json={"state": "Sleep"})
    assert (await client.get_details())["state"] == "Sleep"

    aioclient_mock.clear_requests()
    aioclient_mock.get(url, params={"auth": "k3y"}, status=403, text='{status: "unauthorized"}')
    with pytest.raises(DecentAuthError):
        await client.get_details()

    aioclient_mock.clear_requests()
    aioclient_mock.get(url, params={"auth": "k3y"}, text="*** INTERNAL SERVER ERROR ***")
    with pytest.raises(DecentApiError):
        await client.get_details()

    aioclient_mock.clear_requests()
    aioclient_mock.get(url, params={"auth": "k3y"}, exc=aiohttp.ClientConnectionError())
    with pytest.raises(DecentConnectionError):
        await client.get_details()


async def test_requests(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Request shapes match what the plugin expects."""
    client = DecentClient(async_get_clientsession(hass), "192.0.2.10")

    aioclient_mock.post(f"{BASE}/api/status", json={"is_active": "true"})
    await client.set_active(True)
    method, url, data, _headers = aioclient_mock.mock_calls[-1]
    assert (method, str(url), data) == ("POST", f"{BASE}/api/status", {"active": "true"})

    aioclient_mock.post(f"{BASE}/api/profile/", text="x.tcl written")
    await client.upload_profile("x.tcl", "profile_title X")
    _method, _url, data, headers = aioclient_mock.mock_calls[-1]
    assert headers["filename"] == "x.tcl"
    assert data == b"profile_title X"

    aioclient_mock.put(f"{BASE}/api/profile/missing.tcl", text='["a.tcl"]')
    with pytest.raises(DecentApiError):
        await client.select_profile("missing.tcl")

    aioclient_mock.get(
        f"{BASE}/api/shot/", json=["20261204T232927.shot", "20250101T000000.shot", "junk"]
    )
    assert await client.list_shots() == ["20250101T000000", "20261204T232927"]

    with pytest.raises(ValueError):
        await client.upload_profile("../x.tcl", "")
    with pytest.raises(ValueError):
        await client.get_profile("../../etc/passwd")
    with pytest.raises(ValueError):
        await client.get_shot("../x")


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Filter3", "Filter3"),
        ("Blooming espresso", "Blooming_espresso"),
        ("Gentle & sweet", "Gentle__sweet"),
        ("D-Flow / Q", "D-Flow____Q"),
        ("Tea (portafilter): Blue Willow", "Tea_portafilter_Blue_Willow"),
    ],
)
def test_filename_from_title(title: str, expected: str) -> None:
    """Matches the DE1 app's ::profile::filename_from_title."""
    assert filename_from_title(title) == expected


def test_parse_profile() -> None:
    """Titles in bare, braced and quoted forms."""
    assert parse_profile("a.tcl", "profile_title Filter3\n").title == "Filter3"
    assert parse_profile("a.tcl", "x 1\nprofile_title {Two words}\n").title == "Two words"
    assert parse_profile("a.tcl", 'profile_title "Quoted one"\n').title == "Quoted one"
    assert parse_profile("a.tcl", "profile_title Back\\ slash\n").title == "Back slash"
    assert parse_profile("my_file.tcl", "nothing\n").title == "my file"
    assert parse_profile("a.tcl", "profile_title X\nprofile_hidden 1\n").hidden
    assert (
        parse_profile("a.tcl", "profile_title X\nprofile_hide 1\nprofile_hide 0\n").hidden is False
    )
    two = "profile_title Filter3\nbeverage_type filter\nprofile_title {D-Flow / default}\nbeverage_type espresso\n"
    assert parse_profile("a.tcl", two).title == "D-Flow / default"
    assert parse_profile("a.tcl", two).beverage_type == "espresso"
    assert parse_profile("a.tcl", "beverage_type {pourover}\n").beverage_type == "pourover"


def test_parse_shot() -> None:
    """The sample shot's summary."""
    shot = parse_shot("20261204T232927", load_shot())
    assert shot.drink_weight == 36.5
    assert shot.dose == 18.0
    assert shot.ratio == 2.03
    assert shot.duration == 31.4
    assert shot.enjoyment == 80.0
    assert shot.tds is None
    assert shot.peak_pressure == 9.12
    assert shot.bean_brand == "Test Roaster"
    assert shot.machine.app_version == "1.46.1.1"
    assert shot.as_dict()["time"] == "2026-12-04T15:29:27+00:00"


def _leaky_errors(url: str, headers: dict[str, str]) -> list[Exception]:
    """aiohttp errors whose repr carries the full request (URL and headers)."""
    info = aiohttp.RequestInfo(URL(url), "GET", CIMultiDictProxy(CIMultiDict(headers)), URL(url))
    return [
        aiohttp.ClientResponseError(info, (), status=400, message="Bad Request"),
        aiohttp.TooManyRedirects(info, (), status=302),
        aiohttp.ContentTypeError(info, (), status=200),
    ]


def _assert_no_secret(err: BaseException, secret: str) -> None:
    assert err.__cause__ is None
    assert err.__suppress_context__
    text = "".join(traceback.format_exception(err))
    assert secret not in text
    assert secret not in repr(err)


async def test_errors_do_not_leak_auth_key(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The ?auth= key stays out of the error text and the logged traceback."""
    client = DecentClient(async_get_clientsession(hass), "192.0.2.10", 8888, "s3cretkey")
    url = f"{BASE}/api/status/details"
    for leaky in _leaky_errors(f"{url}?auth=s3cretkey", {}):
        aioclient_mock.clear_requests()
        aioclient_mock.get(url, params={"auth": "s3cretkey"}, exc=leaky)
        assert "s3cretkey" in repr(leaky)  # the leak this guards against
        with pytest.raises(DecentConnectionError) as info:
            await client.get_details()
        _assert_no_secret(info.value, "s3cretkey")
        assert type(leaky).__name__ in str(info.value)


async def test_visualizer_errors_do_not_leak_password(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The Basic Authorization header stays out of Visualizer errors."""
    basic = "Basic " + base64.b64encode(b"me@example.com:hunter2pw").decode()
    secret = basic.split()[1]

    async def auth_header() -> str:
        return basic

    client = VisualizerClient(async_get_clientsession(hass), auth_header)
    for leaky in _leaky_errors(f"{VISUALIZER_API}/me", {"Authorization": basic}):
        aioclient_mock.clear_requests()
        aioclient_mock.get(f"{VISUALIZER_API}/me", exc=leaky)
        assert secret in repr(leaky)  # the leak this guards against
        with pytest.raises(VisualizerError) as info:
            await client.me()
        _assert_no_secret(info.value, secret)
        assert "HTTP" in str(info.value)


DECAID = "http://192.0.2.10:8080/api/v1"


async def test_decaid_client(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Paths, query parameters and bodies of the Decaid client."""
    client = DecaidClient(async_get_clientsession(hass), "192.0.2.10")
    aioclient_mock.get(f"{DECAID}/info", json={"version": "0.9.4"})
    aioclient_mock.get(f"{DECAID}/machine/state", json={"state": {"state": "idle"}})
    aioclient_mock.put(f"{DECAID}/machine/state/sleeping", text="")
    aioclient_mock.put(f"{DECAID}/workflow", json={"profileHash": "profile:x"})
    aioclient_mock.get(
        f"{DECAID}/shots",
        params={"limit": 5, "offset": 10, "order": "desc"},
        json={"items": [], "total": 0},
    )
    aioclient_mock.get(f"{DECAID}/shots/uuid-1", json={"id": "uuid-1"})

    assert (await client.get_info())["version"] == "0.9.4"
    assert (await client.get_state())["state"]["state"] == "idle"
    await client.set_state("sleeping")
    assert (await client.update_workflow({"profile": {"title": "A"}}))["profileHash"]
    assert aioclient_mock.mock_calls[3][2] == {"profile": {"title": "A"}}
    assert (await client.list_shots(limit=5, offset=10))["items"] == []
    assert (await client.get_shot("uuid-1"))["id"] == "uuid-1"
    with pytest.raises(ValueError):
        await client.get_shot("../../etc")


async def test_decaid_errors(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """No machine, bad payloads and an unreachable tablet."""
    client = DecaidClient(async_get_clientsession(hass), "192.0.2.10")
    aioclient_mock.get(f"{DECAID}/machine/state", status=500, json={"error": "no de1"})
    with pytest.raises(DecentApiError, match="no DE1 connected"):
        await client.get_state()

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{DECAID}/info", text="<html>")
    with pytest.raises(DecentApiError, match="did not return JSON"):
        await client.get_info()

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{DECAID}/info", json={"nope": 1})
    with pytest.raises(DecentApiError):
        await client.get_info()

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{DECAID}/info", exc=aiohttp.ClientConnectionError())
    with pytest.raises(DecentConnectionError) as info:
        await client.get_info()
    assert info.value.__cause__ is None
    assert str(info.value) == (
        "Error talking to Decaid at http://192.0.2.10:8080: ClientConnectionError"
    )


async def test_decaid_listen_reopens_feed(socket_enabled: None) -> None:
    """A feed passes on JSON frames, skips others, and is reopened when it drops."""
    opened = 0

    async def feed(request: web.Request) -> web.WebSocketResponse:
        nonlocal opened
        opened += 1
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_str(json.dumps({"n": opened}))
        await ws.send_str("not json")
        await ws.close()
        return ws

    app = web.Application()
    app.router.add_get("/ws/v1/machine/snapshot", feed)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    frames: list[Any] = []
    changes: list[bool] = []
    try:
        async with aiohttp.ClientSession() as session:
            client = DecaidClient(session, "127.0.0.1", port)
            with patch("custom_components.decent_de1.decaid.WS_RETRY_MIN", 0.01):
                task = asyncio.create_task(
                    client.listen(
                        "machine/snapshot",
                        lambda _ch, data: frames.append(data),
                        lambda _ch, up: changes.append(up),
                    )
                )
                async with asyncio.timeout(5):
                    while len(frames) < 2:
                        await asyncio.sleep(0.01)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
    finally:
        await runner.cleanup()
    assert frames[:2] == [{"n": 1}, {"n": 2}]
    assert changes[:4] == [True, False, True, False]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConfigEntryAuthFailed("refresh token revoked"), VisualizerAuthError),
        (ConfigEntryNotReady("token endpoint down"), VisualizerError),
        (aiohttp.ClientConnectionError("no route"), VisualizerError),
    ],
)
async def test_visualizer_token_renewal_fails(
    hass: HomeAssistant, error: Exception, expected: type[Exception]
) -> None:
    """A failed OAuth token renewal is a Visualizer error, not an unhandled one."""

    async def _header() -> str:
        raise error

    client = VisualizerClient(async_get_clientsession(hass), _header)
    with pytest.raises(expected) as caught:
        await client.me()
    assert caught.value.__cause__ is None
