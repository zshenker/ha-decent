"""Tests for the integration's actions and diagnostics."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.decent_de1.const import DOMAIN
from custom_components.decent_de1.diagnostics import async_get_config_entry_diagnostics
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import FakeTablet


async def _call(hass: HomeAssistant, service: str, data: dict, response: bool = True):
    return await hass.services.async_call(
        DOMAIN,
        service,
        {"config_entry_id": "decent_test", **data},
        blocking=True,
        return_response=response,
    )


async def test_list_profiles(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """Profiles are listed with titles and the active flag."""
    result = await _call(hass, "list_profiles", {})
    by_file = {p["filename"]: p for p in result["profiles"]}
    assert by_file["filter3.tcl"]["title"] == "Filter3"
    assert by_file["filter3.tcl"]["active"] is True
    assert by_file["hidden_one.tcl"]["hidden"] is True


async def test_get_profile(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """A profile can be fetched by name, with or without its content."""
    result = await _call(hass, "get_profile", {"filename": "default"})
    assert result["title"] == "Default"
    assert "profile_title" in result["content"]
    result = await _call(hass, "get_profile", {"filename": "default.tcl", "include_content": False})
    assert "content" not in result
    with pytest.raises(ServiceValidationError):
        await _call(hass, "get_profile", {"filename": "nope.tcl"})


async def test_upload_profile(
    hass: HomeAssistant, setup_integration: MockConfigEntry, tablet: FakeTablet
) -> None:
    """Uploading adds the profile and can make it active."""
    result = await _call(
        hass,
        "upload_profile",
        {"filename": "my_shot.tcl", "content": "profile_title {My shot}\n", "select": True},
    )
    assert result == {"filename": "my_shot.tcl", "title": "My shot"}
    assert ("upload_profile", "my_shot.tcl") in tablet.calls
    assert ("select_profile", "my_shot.tcl") in tablet.calls
    assert hass.states.get("select.decent_de1_profile").state == "My shot"


@pytest.mark.parametrize("filename", ["../evil.tcl", "has space.tcl", "x.txt", "a:b.tcl"])
async def test_upload_profile_bad_name(
    hass: HomeAssistant, setup_integration: MockConfigEntry, filename: str
) -> None:
    """Unsafe file names are refused before anything is sent."""
    with pytest.raises(Exception):  # noqa: B017 - voluptuous invalid
        await _call(hass, "upload_profile", {"filename": filename, "content": "x"})


async def test_list_shots(
    hass: HomeAssistant, setup_integration: MockConfigEntry, tablet: FakeTablet
) -> None:
    """Shots are listed newest first; metadata needs SDB."""
    result = await _call(hass, "list_shots", {"limit": 1})
    assert result == {"shots": [{"shot_id": "20261204T232927"}]}
    with pytest.raises(HomeAssistantError, match="SDB"):
        await _call(hass, "list_shots", {"include_metadata": True})
    tablet.sdb = [
        {
            "clock": 1796313281,
            "filename": "20261203T235441",
            "drink_weight": "36.0",
            "grinder_dose_weight": "18",
            "profile_title": "Default",
            "espresso_enjoyment": "",
        },
        {
            "clock": 1796398167,
            "filename": "20261204T232927",
            "drink_weight": "295.8",
            "grinder_dose_weight": "",
            "profile_title": "Filter3",
        },
    ]
    result = await _call(hass, "list_shots", {"include_metadata": True})
    first, second = result["shots"]
    assert first["shot_id"] == "20261204T232927"
    assert first["time"] == "2026-12-04T15:29:27+00:00"
    assert first["dose"] is None
    assert second["ratio"] == 2.0
    assert second["enjoyment"] is None


async def test_get_shot(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """A shot's summary, and optionally its curves."""
    result = await _call(hass, "get_shot", {"shot_id": "20261204T232927"})
    assert result["summary"]["drink_weight"] == 36.5
    assert "shot" not in result
    result = await _call(hass, "get_shot", {"shot_id": "20261204T232927", "include_curves": True})
    assert "pressure" in result["shot"]
    with pytest.raises(HomeAssistantError):
        await _call(hass, "get_shot", {"shot_id": "20261101T080000"})


async def test_plan_next_shot(
    hass: HomeAssistant, setup_integration: MockConfigEntry, tablet: FakeTablet
) -> None:
    """Planning needs DYE."""
    await _call(hass, "plan_next_shot", {"shot_id": "20261204T232927"}, response=False)
    assert ("plan_next_shot", "20261204T232927") in tablet.calls
    tablet.dye = False
    with pytest.raises(HomeAssistantError, match="DYE"):
        await _call(hass, "plan_next_shot", {"shot_id": "20261204T232927"}, response=False)


async def test_unknown_entry(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """An unknown entry ID is a validation error."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "list_profiles",
            {"config_entry_id": "nope"},
            blocking=True,
            return_response=True,
        )


async def test_diagnostics(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """Diagnostics hide the address and key."""
    diag = await async_get_config_entry_diagnostics(hass, setup_integration)
    assert diag["entry"]["host"] == "**REDACTED**"
    assert diag["profile_count"] == 4
    assert diag["current_profile_file"] == "filter3.tcl"
    assert diag["last_shot"]["drink_weight"] == 36.5
