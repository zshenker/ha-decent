"""Tests for the brew counter."""

from __future__ import annotations

import copy
from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.decent_de1.const import DOMAIN
from custom_components.decent_de1.models import is_brew
from homeassistant.core import HomeAssistant

from .conftest import FakeTablet, load_shot

BREWS = "sensor.decent_de1_brews"


def _shot(beverage_type: str, title: str) -> dict[str, Any]:
    shot = copy.deepcopy(load_shot())
    shot["profile"]["beverage_type"] = beverage_type
    shot["profile"]["title"] = title
    return shot


async def _shot_check(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Move past the 15-minute shot check."""
    freezer.tick(timedelta(seconds=901))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def test_is_brew() -> None:
    """Cleaning and calibration runs aren't brews."""
    assert is_brew("espresso", "Default")
    assert is_brew("filter", "Filter3")
    assert not is_brew("cleaning", "Cleaning/Forward Flush x5")
    assert not is_brew("calibrate", "Test/Flow calibration")
    assert not is_brew(None, "Cleaning/Forward flush")
    assert is_brew(None, None)


async def test_counts_new_brews_and_skips_cleaning(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    tablet: FakeTablet,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Starts at zero, then counts each new shot that isn't a cleaning run."""
    assert hass.states.get(BREWS).state == "0"

    # Three runs between two checks: a flush, an espresso and a filter.
    tablet.shots["20261205T070000"] = _shot("cleaning", "Cleaning/Forward Flush x5")
    tablet.shots["20261205T070200"] = _shot("espresso", "Default")
    tablet.shots["20261205T070900"] = _shot("filter", "Filter3")
    await _shot_check(hass, freezer)
    assert hass.states.get(BREWS).state == "2"

    # Nothing new: unchanged.
    await _shot_check(hass, freezer)
    assert hass.states.get(BREWS).state == "2"


async def test_set_brew_count(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    tablet: FakeTablet,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A starting total counts newer shots on top, and survives a reload."""
    tablet.shots["20261205T070200"] = _shot("espresso", "Default")
    await hass.services.async_call(
        DOMAIN,
        "set_brew_count",
        {
            "config_entry_id": setup_integration.entry_id,
            "count": 1700,
            "shot_id": "20261204T232927",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    # The espresso after 20261204T232927 is counted on top.
    assert hass.states.get(BREWS).state == "1701"

    await hass.config_entries.async_reload(setup_integration.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(BREWS).state == "1701"

    tablet.shots["20261205T080000"] = _shot("cleaning", "Cleaning/Forward flush")
    tablet.shots["20261205T080500"] = _shot("espresso", "Default")
    await _shot_check(hass, freezer)
    assert hass.states.get(BREWS).state == "1702"


async def test_recent_brews(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    tablet: FakeTablet,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The list fills from the tablet, then gains new brews but not cleaning runs."""
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("sensor.decent_de1_recent_brews")
    assert state.state == "1"
    (row,) = state.attributes["shots"]
    assert row["shot_id"] == "20261204T232927"
    assert row["profile"] == "Filter3"
    assert row["visualizer_url"] is None

    tablet.shots["20261205T070000"] = _shot("cleaning", "Cleaning/Forward Flush x5")
    tablet.shots["20261205T070200"] = _shot("espresso", "Default")
    await _shot_check(hass, freezer)
    shots = hass.states.get("sensor.decent_de1_recent_brews").attributes["shots"]
    assert [s["shot_id"] for s in shots] == ["20261205T070200", "20261204T232927"]
    assert shots[0]["beverage_type"] == "espresso"


async def test_recent_brews_not_recorded(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The list is kept out of the recorder."""
    from custom_components.decent_de1.sensor import DecentSensor

    assert "shots" in DecentSensor._unrecorded_attributes
