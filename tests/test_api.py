"""Tests for the HTTP client and the parsers."""

from __future__ import annotations

import aiohttp
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.decent_de1.api import (
    DecentApiError,
    DecentAuthError,
    DecentClient,
    DecentConnectionError,
)
from custom_components.decent_de1.models import (
    filename_from_title,
    parse_profile,
    parse_shot,
)
from homeassistant.core import HomeAssistant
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
