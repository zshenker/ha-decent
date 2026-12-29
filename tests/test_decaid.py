"""Tests for running against Decaid instead of the DE1 app."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Generator
import copy
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)
import voluptuous as vol

from custom_components.decent_de1.api import DecentApiError, DecentConnectionError
from custom_components.decent_de1.const import DOMAIN
from custom_components.decent_de1.models import parse_decaid_shot, water_ml
from custom_components.decent_de1.visualizer import VisualizerClient
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import FakeTablet, NoDecaid

ASLEEP = {
    "timestamp": "2026-12-14T08:55:39.584153",
    "state": {"state": "sleeping", "substate": "idle"},
    "flow": 0.0,
    "pressure": 0.0,
    "mixTemperature": 37.87,
    "groupTemperature": 38.06,
    "steamTemperature": 96,
}
HEATING = {**ASLEEP, "state": {"state": "heating", "substate": "idle"}, "groupTemperature": 80.2}
POURING = {
    **ASLEEP,
    "state": {"state": "espresso", "substate": "pouring"},
    "pressure": 8.734,
    "flow": 2.05,
    "groupTemperature": 92.31,
    "mixTemperature": 91.02,
}


def _profile(title: str, beverage: str = "espresso") -> dict[str, Any]:
    return {
        "title": title,
        "beverage_type": beverage,
        "steps": [{"name": "pour"}],
        "target_volume_count_start": 0,
        "tank_temperature": 0,
    }


PROFILES = [
    {"id": "profile:aaaa1111bbbb2222cccc", "profile": _profile("Filter3"), "isDefault": True},
    {"id": "profile:dddd3333eeee4444ffff", "profile": _profile("Filter3"), "isDefault": False},
    {"id": "profile:1234567890abcdef1234", "profile": _profile("Gentle and sweet")},
    {
        "id": "profile:9999888877776666aaaa",
        "profile": _profile("Cleaning/Forward Flush", "cleaning"),
    },
]


def _shot(
    shot_id: str,
    timestamp: str,
    title: str = "Filter3",
    beverage: str = "espresso",
    yield_g: float | None = 36.0,
    measurements: bool = False,
) -> dict[str, Any]:
    shot: dict[str, Any] = {
        "id": shot_id,
        "timestamp": timestamp,
        "workflow": {
            "profile": _profile(title, beverage),
            "context": {
                "targetDoseWeight": 18.0,
                "targetYield": 36.0,
                "coffeeName": "Test Coffee",
                "coffeeRoaster": "Test Roaster",
                "grinderModel": "Test Grinder",
                "grinderSetting": "1.0",
            },
            "machine": {"serialNumber": "12345", "model": "DE1Pro", "firmwareVersion": "1333"},
        },
        "annotations": {
            "actualDoseWeight": 18.0,
            "actualYield": yield_g,
            "enjoyment": 8,
            "drinkTds": 1.38,
            "extras": {},
        },
        "stopReason": "targetWeight",
    }
    if measurements:
        shot["measurements"] = [
            {"machine": {"timestamp": "2026-12-14T08:05:05.5", "pressure": 0.1, "flow": 0.5}},
            {"machine": {"timestamp": "2026-12-14T08:05:20.5", "pressure": 9.2, "flow": 2.4}},
            {"machine": {"timestamp": "2026-12-14T08:05:35.0", "pressure": 6.0, "flow": 2.0}},
        ]
    return shot


class FakeDecaid:
    """Stands in for DecaidClient; tests change its attributes."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.host = "192.0.2.10"
        self.base_url = "http://192.0.2.10:8080"
        self.state: dict[str, Any] = copy.deepcopy(ASLEEP)
        self.machine_connected = True
        self.profiles = copy.deepcopy(PROFILES)
        self.workflow: dict[str, Any] = {
            # A skin adjusted the profile, so the hash matches no saved one.
            "profileHash": "profile:0000000000000000ffff",
            "profile": _profile("Filter3"),
            "context": {
                "coffeeName": "Test Coffee",
                "coffeeRoaster": "Test Roaster",
                "targetDoseWeight": 18.0,
                "targetYield": 36.0,
                "grinderModel": "Test Grinder",
                "grinderSetting": "2.5",
            },
            "steamSettings": {
                "targetTemperature": 150,
                "duration": 50,
                "flow": 0.8,
                "stopAtTemperature": 0.0,
            },
            "hotWaterData": {"targetTemperature": 75, "duration": 30, "volume": 50, "flow": 10.0},
        }
        # Newest first, as Decaid lists them.
        self.shots: list[dict[str, Any]] = [
            _shot("uuid-2", "2026-12-14T08:05:05.566480-07:00", measurements=True),
            _shot("uuid-1", "2026-12-13T08:28:51.643367-07:00"),
            _shot("de1app-1797092760", "2026-12-12T16:26:00.000Z"),
        ]
        self.presence: dict[str, Any] = {
            "userPresenceEnabled": True,
            "sleepTimeoutMinutes": 120,
            "schedules": [
                {
                    "id": "sched-1",
                    "time": "07:30",
                    "daysOfWeek": [],
                    "enabled": True,
                    "keepAwakeFor": 40,
                },
                {
                    "id": "sched-2",
                    "time": "06:15",
                    "daysOfWeek": [6, 7],
                    "enabled": False,
                    "keepAwakeFor": None,
                },
            ],
        }
        self.scale: dict[str, Any] | None = None
        self.fail: Exception | None = None
        self.calls: list[tuple[str, Any]] = []
        # Live feeds stay shut unless a test opens them (an open feed never
        # ends, which would stall waiting for background tasks).
        self.live = False
        # Open live feeds: channel -> (on_frame, on_connected).
        self.feeds: dict[str, tuple[Callable[[str, Any], None], Callable[[str, bool], None]]] = {}

    async def get_presence(self) -> dict[str, Any]:
        self._check()
        return copy.deepcopy(self.presence)

    async def update_presence(self, body: dict[str, Any]) -> None:
        self._check()
        self.calls.append(("update_presence", body))
        self.presence.update(body)

    async def update_schedule(self, schedule_id: str, body: dict[str, Any]) -> None:
        self._check()
        self.calls.append(("update_schedule", (schedule_id, body)))
        for schedule in self.presence["schedules"]:
            if schedule["id"] == schedule_id:
                schedule.update(body)
                return
        raise DecentApiError("PUT schedule returned HTTP 404", 404)

    async def get_scale_info(self) -> dict[str, Any] | None:
        self._check()
        return copy.deepcopy(self.scale)

    async def tare_scale(self) -> None:
        self._check()
        if self.scale is None:
            raise DecentApiError("PUT /api/v1/scale/tare returned HTTP 503", 503)
        self.calls.append(("tare_scale", None))

    async def update_shot(self, shot_id: str, body: dict[str, Any]) -> dict[str, Any]:
        self._check()
        self.calls.append(("update_shot", (shot_id, body)))
        return {}

    async def listen(
        self,
        channel: str,
        on_frame: Callable[[str, Any], None],
        on_connected: Callable[[str, bool], None],
    ) -> None:
        if not self.live:
            return
        self.feeds[channel] = (on_frame, on_connected)
        on_connected(channel, True)
        try:
            await asyncio.Event().wait()  # until the entry unloads
        finally:
            self.feeds.pop(channel, None)

    def push(self, channel: str, data: dict[str, Any]) -> None:
        """Send a frame on an open feed."""
        self.feeds[channel][0](channel, copy.deepcopy(data))

    def drop(self, channel: str) -> None:
        """Close a feed (it stays closed)."""
        self.feeds.pop(channel)[1](channel, False)

    def _check(self) -> None:
        if self.fail:
            raise self.fail

    async def get_info(self) -> dict[str, Any]:
        self._check()
        return {"version": "0.9.4", "buildNumber": "3475"}

    async def get_machine_info(self) -> dict[str, Any]:
        self._check()
        if not self.machine_connected:
            raise DecentApiError("GET /api/v1/machine/info returned HTTP 500")
        return {"version": "1333", "model": "DE1Pro", "serialNumber": "12345", "GHC": True}

    async def get_state(self) -> dict[str, Any]:
        self._check()
        if not self.machine_connected:
            raise DecentApiError("Decaid is running but has no DE1 connected")
        return copy.deepcopy(self.state)

    async def set_state(self, state: str) -> None:
        self._check()
        self.calls.append(("set_state", state))
        self.state = copy.deepcopy(HEATING if state == "idle" else ASLEEP)

    async def get_water_levels(self) -> dict[str, Any]:
        self._check()
        return {"currentLevel": 37.65, "refillLevel": 15.0}

    async def get_settings(self) -> dict[str, Any]:
        self._check()
        return {"chargingState": {"batteryPercent": 48, "usbChargerOn": True}}

    async def get_workflow(self) -> dict[str, Any]:
        self._check()
        return copy.deepcopy(self.workflow)

    async def update_workflow(self, patch_: dict[str, Any]) -> dict[str, Any]:
        self._check()
        self.calls.append(("update_workflow", patch_))
        for key, value in copy.deepcopy(patch_).items():
            # Decaid merges sections, keeping fields that aren't sent.
            if key != "profile" and isinstance(value, dict):
                self.workflow[key] = {**self.workflow.get(key, {}), **value}
            else:
                self.workflow[key] = value
        return self.workflow

    async def list_profiles(self) -> list[dict[str, Any]]:
        self._check()
        return copy.deepcopy(self.profiles)

    async def list_shots(self, limit: int = 20, offset: int = 0) -> dict[str, Any]:
        self._check()
        self.calls.append(("list_shots", (limit, offset)))
        items = [
            {k: v for k, v in s.items() if k != "measurements"}
            for s in self.shots[offset : offset + limit]
        ]
        return {"items": items, "total": len(self.shots), "limit": limit, "offset": offset}

    async def get_shot(self, shot_id: str) -> dict[str, Any]:
        self._check()
        self.calls.append(("get_shot", shot_id))
        for shot in self.shots:
            if shot["id"] == shot_id:
                return copy.deepcopy(shot)
        raise DecentApiError("HTTP 404")


class NoDe1App(FakeTablet):
    """The DE1 app isn't running."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fail = DecentConnectionError("The DE1 app is not running")


@pytest.fixture
def decaid() -> Generator[FakeDecaid]:
    """The tablet runs Decaid (a fake one); the DE1 app isn't running."""
    fake = FakeDecaid()
    with (
        patch("custom_components.decent_de1.backend.DecaidClient", return_value=fake),
        patch("custom_components.decent_de1.backend.DecentClient", NoDe1App),
    ):
        yield fake


@pytest.fixture
async def setup_decaid(
    hass: HomeAssistant, config_entry: MockConfigEntry, decaid: FakeDecaid
) -> MockConfigEntry:
    """Set up the integration against the fake Decaid."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return config_entry


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state.state


async def test_setup_asleep(
    hass: HomeAssistant, setup_decaid: MockConfigEntry, decaid: FakeDecaid
) -> None:
    """Decaid's values land on the same entities as the DE1 app's."""
    assert setup_decaid.state is ConfigEntryState.LOADED
    assert setup_decaid.runtime_data.backend.app == "decaid"
    assert _state(hass, "sensor.decent_de1_state") == "sleep"
    assert _state(hass, "switch.decent_de1_power") == STATE_OFF
    # 37.65 mm + 5 mm offset -> row 42 of the DE1 app's table.
    assert _state(hass, "sensor.decent_de1_water_level") == "1172"
    assert _state(hass, "sensor.decent_de1_tablet_battery") == "48"
    assert _state(hass, "binary_sensor.decent_de1_tablet_charging") == STATE_ON
    # The workflow's (adjusted) Filter3 matches the saved one, not the default.
    select = hass.states.get("select.decent_de1_profile")
    assert select.state == "Filter3 (dddd3333)"
    assert select.attributes["options"] == [
        "Cleaning/Forward Flush",
        "Filter3 (aaaa1111)",
        "Filter3 (dddd3333)",
        "Gentle and sweet",
    ]
    # Last shot: the full record, with duration and peaks from its measurements.
    assert _state(hass, "sensor.decent_de1_last_shot_weight") == "36.0"
    assert _state(hass, "sensor.decent_de1_last_shot_ratio") == "2.0"
    assert _state(hass, "sensor.decent_de1_last_shot_duration") == "29.5"
    assert _state(hass, "sensor.decent_de1_last_shot_peak_pressure") == "9.2"
    assert _state(hass, "sensor.decent_de1_last_shot_enjoyment") == "80"
    assert _state(hass, "sensor.decent_de1_last_shot") == "2026-12-14T15:05:05+00:00"

    # The DE1 app's machine counters don't exist in Decaid.
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, "decent_test_espresso_count") is None
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), "decent_test")
    assert device.model == "DE1Pro"
    assert device.serial_number == "12345"
    assert device.sw_version == "Decaid 0.9.4"
    assert device.hw_version == "Firmware 1333"
    assert device.configuration_url == "http://192.0.2.10:3000"


async def test_power_and_heating(
    hass: HomeAssistant,
    setup_decaid: MockConfigEntry,
    decaid: FakeDecaid,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Waking puts Decaid in idle; heating shows as idle (awake)."""
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.decent_de1_power"}, blocking=True
    )
    await hass.async_block_till_done()
    assert ("set_state", "idle") in decaid.calls
    assert _state(hass, "switch.decent_de1_power") == STATE_ON
    assert _state(hass, "sensor.decent_de1_state") == "idle"
    assert _state(hass, "sensor.decent_de1_substate") == "idle"
    assert _state(hass, "sensor.decent_de1_group_head_temperature") == "80.2"

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.decent_de1_power"}, blocking=True
    )
    await _tick(hass, freezer, 11)  # past the refresh debounce
    assert ("set_state", "sleeping") in decaid.calls
    assert _state(hass, "sensor.decent_de1_state") == "sleep"


async def test_select_profile(
    hass: HomeAssistant, setup_decaid: MockConfigEntry, decaid: FakeDecaid
) -> None:
    """Choosing a profile puts it into Decaid's workflow."""
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.decent_de1_profile", "option": "Gentle and sweet"},
        blocking=True,
    )
    call = next(c for c in decaid.calls if c[0] == "update_workflow")
    assert call[1] == {"profile": _profile("Gentle and sweet")}
    assert _state(hass, "select.decent_de1_profile") == "Gentle and sweet"


async def test_shot_live_values_and_new_shot(
    hass: HomeAssistant,
    setup_decaid: MockConfigEntry,
    decaid: FakeDecaid,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Live pressure and flow while pouring; the new shot is picked up afterwards."""
    decaid.state = copy.deepcopy(POURING)
    await _tick(hass, freezer, 61)
    assert _state(hass, "sensor.decent_de1_state") == "espresso"
    assert _state(hass, "sensor.decent_de1_shot_pressure") == "8.73"
    assert _state(hass, "sensor.decent_de1_shot_flow") == "2.05"
    assert _state(hass, "sensor.decent_de1_shot_time") == "0.0"
    await _tick(hass, freezer, 2)
    assert float(_state(hass, "sensor.decent_de1_shot_time")) >= 0
    # Water and battery keep their values while pouring.
    assert _state(hass, "sensor.decent_de1_water_level") == "1172"

    decaid.state = copy.deepcopy(HEATING)
    new = _shot("uuid-3", "2026-12-14T09:10:00-07:00", yield_g=40.2, measurements=True)
    new["annotations"]["extras"] = {"visualizerId": "abcdef12-3456"}
    decaid.shots.insert(0, new)
    await _tick(hass, freezer, 3)
    event = hass.states.get("event.decent_de1_shot")
    assert event.attributes["event_type"] == "shot_completed"
    assert event.attributes["shot_id"] == "uuid-3"
    assert event.attributes["drink_weight"] == 40.2
    # Decaid's Visualizer plugin already linked it.
    assert event.attributes["visualizer_url"] == "https://visualizer.coffee/shots/abcdef12-3456"
    assert _state(hass, "sensor.decent_de1_last_shot_on_visualizer") == "abcdef12"


async def test_brews_continue_from_de1app(
    hass: HomeAssistant, config_entry: MockConfigEntry, decaid: FakeDecaid, hass_storage
) -> None:
    """A count kept under the DE1 app goes on with Decaid's newer shots."""
    hass_storage[f"{DOMAIN}.{config_entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{config_entry.entry_id}",
        "data": {
            "profiles": {},
            # The DE1 app's last shot (local time), imported into Decaid as
            # de1app-1797092760. hass's test time zone is US/Pacific.
            "brews": {"count": 1415, "through": "20261212T082600"},
            "recent": [],
        },
    }
    decaid.shots.insert(
        1, _shot("uuid-clean", "2026-12-13T09:00:00-07:00", "Cleaning/Forward Flush", "cleaning")
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    # uuid-1 and uuid-2 are brews; the cleaning run and the imported shot aren't counted.
    assert _state(hass, "sensor.decent_de1_brews") == "1417"
    rows = hass.states.get("sensor.decent_de1_recent_brews").attributes["shots"]
    assert [r["shot_id"] for r in rows] == ["uuid-2", "uuid-1"]
    assert rows[0]["duration"] == 29.5
    stored = hass_storage[f"{DOMAIN}.{config_entry.entry_id}"]["data"]["brews"]
    assert stored["through"] == "uuid-2"
    assert stored["through_time"] == "2026-12-14T15:05:05.566480+00:00"


async def test_no_machine_connected(
    hass: HomeAssistant, config_entry: MockConfigEntry, decaid: FakeDecaid
) -> None:
    """Decaid without a DE1: setup is retried."""
    decaid.machine_connected = False
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_actions(
    hass: HomeAssistant, setup_decaid: MockConfigEntry, decaid: FakeDecaid
) -> None:
    """Profile and shot actions work with Decaid; DE1-app-only ones say so."""
    entry = {"config_entry_id": setup_decaid.entry_id}
    result = await hass.services.async_call(
        DOMAIN, "list_profiles", entry, blocking=True, return_response=True
    )
    active = [p for p in result["profiles"] if p["active"]]
    assert active == [
        {
            "id": "profile:dddd3333eeee4444ffff",
            "title": "Filter3",
            "hidden": False,
            "beverage_type": "espresso",
            "active": True,
        }
    ]
    result = await hass.services.async_call(
        DOMAIN,
        "get_profile",
        {**entry, "filename": "Gentle and sweet"},
        blocking=True,
        return_response=True,
    )
    assert result["id"] == "profile:1234567890abcdef1234"
    assert '"title": "Gentle and sweet"' in result["content"]

    result = await hass.services.async_call(
        DOMAIN,
        "list_shots",
        {**entry, "limit": 2, "include_metadata": True},
        blocking=True,
        return_response=True,
    )
    assert [s["shot_id"] for s in result["shots"]] == ["uuid-2", "uuid-1"]
    assert result["shots"][0]["bean_type"] == "Test Coffee"

    result = await hass.services.async_call(
        DOMAIN,
        "get_shot",
        {**entry, "shot_id": "uuid-2", "include_curves": True},
        blocking=True,
        return_response=True,
    )
    assert result["summary"]["duration"] == 29.5
    assert len(result["shot"]["measurements"]) == 3

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "upload_profile",
            {**entry, "filename": "mine.tcl", "content": "profile_title Mine"},
            blocking=True,
        )
    assert err.value.translation_key == "not_supported"
    assert err.value.translation_placeholders == {
        "action": "upload_profile",
        "app": "Decaid",
    }

    await hass.services.async_call(
        DOMAIN, "set_brew_count", {**entry, "count": 10, "shot_id": "uuid-1"}, blocking=True
    )
    await hass.async_block_till_done()
    assert _state(hass, "sensor.decent_de1_brews") == "11"


async def test_switches_apps(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """When the DE1 app stops and Decaid answers, the entry reloads onto Decaid."""
    de1app = FakeTablet()
    decaid = FakeDecaid()
    decaid.fail = DecentConnectionError("not running yet")
    with (
        patch("custom_components.decent_de1.backend.DecentClient", return_value=de1app),
        patch("custom_components.decent_de1.backend.DecaidClient", return_value=decaid),
    ):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert config_entry.runtime_data.backend.app == "de1app"

        de1app.fail = DecentConnectionError("closed")
        decaid.fail = None
        await _tick(hass, freezer, 61)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert config_entry.state is ConfigEntryState.LOADED
        assert config_entry.runtime_data.backend.app == "decaid"
        assert _state(hass, "sensor.decent_de1_state") == "sleep"


async def test_neither_app(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Neither app answering: setup is retried, with both errors in the reason."""
    with (
        patch("custom_components.decent_de1.backend.DecentClient", NoDe1App),
        patch("custom_components.decent_de1.backend.DecaidClient", NoDecaid),
    ):
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert "Decaid" in config_entry.reason
    assert "DE1 app" in config_entry.reason


def test_water_ml() -> None:
    """The DE1 app's table, with its 5 mm offset, clamped at both ends."""
    assert water_ml(0) == 124
    assert water_ml(37.65) == 1172
    assert water_ml(-20) == 0
    assert water_ml(200) == 2058
    assert water_ml(None) is None


def test_parse_decaid_list_item() -> None:
    """A list item (no measurements) has no duration or peaks."""
    summary = parse_decaid_shot(_shot("x", "2026-12-12T16:26:00.000Z"))
    assert summary.time.isoformat() == "2026-12-12T16:26:00+00:00"
    assert summary.duration is None
    assert summary.peak_pressure is None
    assert summary.dose == 18.0
    assert summary.bean_brand == "Test Roaster"
    assert summary.visualizer_url is None


__all__ = ["STATE_UNAVAILABLE", "STATE_UNKNOWN"]


async def test_live_feeds(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    decaid: FakeDecaid,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Decaid's feeds show changes as they happen, at a limited rate."""
    decaid.live = True
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={"live_interval": 1})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = config_entry.runtime_data
    assert set(decaid.feeds) == {
        "machine/snapshot",
        "machine/shotState",
        "machine/waterLevels",
        "scale/snapshot",
        "app/events",
        "devices",
    }
    assert coordinator.push_connected

    async def settle(seconds: float = 0) -> None:
        if seconds:
            freezer.tick(timedelta(seconds=seconds))
            async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # Asleep, the machine's frames (several a second) change nothing.
    decaid.push("machine/snapshot", {**ASLEEP, "groupTemperature": 30.0})
    await settle()
    assert _state(hass, "sensor.decent_de1_state") == "sleep"

    # Water, battery and the workflow: shown at once, then at most every 30 s.
    decaid.push("machine/waterLevels", {"currentLevel": 20.0, "refillLevel": 15.0})
    await settle()
    water = _state(hass, "sensor.decent_de1_water_level")
    assert water != "1172"
    decaid.push("devices", {"charging": {"batteryPercent": 47, "usbChargerOn": True}})
    await settle()
    assert _state(hass, "sensor.decent_de1_tablet_battery") == "48"  # not yet
    await settle(31)
    decaid.push(
        "app/events",
        {
            "version": 1,
            "event": "workflow.updated",
            "data": {
                "revision": 5,
                "workflow": {
                    "profileHash": "profile:1234567890abcdef1234",
                    "profile": _profile("Gentle and sweet"),
                    "context": {"coffeeName": "Other Coffee", "coffeeRoaster": "Test Roaster"},
                },
            },
        },
    )
    await settle()
    assert _state(hass, "sensor.decent_de1_tablet_battery") == "47"
    assert _state(hass, "select.decent_de1_profile") == "Gentle and sweet"

    # A new state is read at once, without waiting for the next poll.
    decaid.state = copy.deepcopy(POURING)
    decaid.push("machine/snapshot", POURING)
    await settle()
    assert _state(hass, "sensor.decent_de1_state") == "espresso"
    assert _state(hass, "sensor.decent_de1_shot_pressure") == "8.73"

    # Live values: at most one update a second (the fastest live update rate).
    decaid.push("scale/snapshot", {"status": "connected"})
    decaid.push("scale/snapshot", {"weight": 12.3, "weightFlow": 1.9})
    decaid.push("machine/snapshot", {**POURING, "pressure": 9.1})
    await settle()
    assert _state(hass, "sensor.decent_de1_shot_weight") == "12.3"
    assert _state(hass, "sensor.decent_de1_shot_pressure") == "8.73"
    await settle(1)
    decaid.push("scale/snapshot", {"weight": 20.5, "weightFlow": 2.1})
    await settle()
    assert _state(hass, "sensor.decent_de1_shot_weight") == "20.5"
    assert _state(hass, "sensor.decent_de1_shot_pressure") == "9.1"

    # The shot ends; Decaid saves it a little later and says so.
    decaid.state = copy.deepcopy(HEATING)
    decaid.push("machine/snapshot", HEATING)
    await settle()
    assert _state(hass, "sensor.decent_de1_state") == "idle"
    decaid.shots.insert(
        0, _shot("uuid-3", "2026-12-14T09:10:00-07:00", yield_g=40.2, measurements=True)
    )
    await settle(11)  # past the refresh cooldown
    decaid.push(
        "machine/shotState",
        {"event": "decision", "state": "finished", "shotId": "uuid-3", "decision": None},
    )
    await settle(11)
    event = hass.states.get("event.decent_de1_shot")
    assert event.attributes["event_type"] == "shot_completed"
    assert event.attributes["shot_id"] == "uuid-3"

    # With live values off, none are shown during a shot.
    hass.config_entries.async_update_entry(config_entry, options={"live_interval": 0})
    await hass.async_block_till_done()  # the entry reloads
    decaid.state = copy.deepcopy(POURING)
    decaid.push("machine/snapshot", POURING)
    await settle(11)
    assert _state(hass, "sensor.decent_de1_state") == "espresso"
    assert _state(hass, "sensor.decent_de1_shot_pressure") == STATE_UNKNOWN

    # A feed that drops is noticed (polling carries on).
    decaid.drop("machine/snapshot")
    assert not config_entry.runtime_data.push_connected


async def test_wake_schedules_and_auto_sleep(
    hass: HomeAssistant,
    setup_decaid: MockConfigEntry,
    decaid: FakeDecaid,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Decaid's wake schedules can be switched and retimed; auto-sleep set."""
    first = hass.states.get("switch.decent_de1_wake_schedule_1")
    assert first.state == STATE_ON
    assert first.attributes["time"] == "07:30"
    assert first.attributes["days"][0] == "monday"
    assert len(first.attributes["days"]) == 7
    assert first.attributes["keep_awake_minutes"] == 40
    second = hass.states.get("switch.decent_de1_wake_schedule_2")
    assert second.state == STATE_OFF
    assert second.attributes["days"] == ["saturday", "sunday"]
    assert _state(hass, "time.decent_de1_wake_schedule_1_time") == "07:30:00"
    assert _state(hass, "number.decent_de1_auto_sleep_after") == "120"

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.decent_de1_wake_schedule_1"}, blocking=True
    )
    assert ("update_schedule", ("sched-1", {"enabled": False})) in decaid.calls
    assert _state(hass, "switch.decent_de1_wake_schedule_1") == STATE_OFF
    await hass.services.async_call(
        "time",
        "set_value",
        {"entity_id": "time.decent_de1_wake_schedule_2_time", "time": "06:45:00"},
        blocking=True,
    )
    assert ("update_schedule", ("sched-2", {"time": "06:45"})) in decaid.calls
    assert _state(hass, "time.decent_de1_wake_schedule_2_time") == "06:45:00"
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.decent_de1_auto_sleep_after", "value": 30},
        blocking=True,
    )
    assert ("update_presence", {"sleepTimeoutMinutes": 30}) in decaid.calls
    assert _state(hass, "number.decent_de1_auto_sleep_after") == "30"

    # A schedule added in Decaid appears; a deleted one becomes unavailable.
    decaid.presence["schedules"].append(
        {"id": "sched-3", "time": "12:00", "daysOfWeek": [3], "enabled": True}
    )
    del decaid.presence["schedules"][1]
    await _tick(hass, freezer, 61)
    assert _state(hass, "switch.decent_de1_wake_schedule_3") == STATE_ON
    assert _state(hass, "switch.decent_de1_wake_schedule_2") == STATE_UNAVAILABLE

    # Decaid refusing a change is an error for whoever made it.
    decaid.fail = DecentApiError("PUT returned HTTP 500", 500)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": "switch.decent_de1_wake_schedule_1"}, blocking=True
        )


async def test_scale_and_recipe(
    hass: HomeAssistant,
    setup_decaid: MockConfigEntry,
    decaid: FakeDecaid,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The scale's connection, battery and tare; the workflow's recipe."""
    assert _state(hass, "binary_sensor.decent_de1_scale_connected") == STATE_OFF
    assert _state(hass, "button.decent_de1_tare_scale") == STATE_UNAVAILABLE
    assert _state(hass, "sensor.decent_de1_dose") == "18.0"
    assert _state(hass, "sensor.decent_de1_target_yield") == "36.0"
    assert _state(hass, "sensor.decent_de1_grinder") == "Test Grinder"
    assert _state(hass, "sensor.decent_de1_grinder_setting") == "2.5"

    decaid.scale = {"name": "Test Scale"}
    await _tick(hass, freezer, 61)
    assert _state(hass, "binary_sensor.decent_de1_scale_connected") == STATE_ON
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.decent_de1_tare_scale"}, blocking=True
    )
    assert ("tare_scale", None) in decaid.calls


async def test_scale_battery_from_feed(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    decaid: FakeDecaid,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The scale's battery comes from its feed and stays when the scale disconnects."""
    decaid.live = True
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    decaid.push("scale/snapshot", {"weight": 0.1, "weightFlow": 0.0, "battery": 81})
    decaid.push("scale/snapshot", {"status": "connected"})
    await hass.async_block_till_done()
    assert _state(hass, "sensor.decent_de1_scale_battery") == "81"
    assert _state(hass, "binary_sensor.decent_de1_scale_connected") == STATE_ON

    decaid.push("scale/snapshot", {"status": "disconnected"})
    # The next poll shows it (pushed battery and scale changes are throttled).
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state(hass, "binary_sensor.decent_de1_scale_connected") == STATE_OFF
    assert _state(hass, "sensor.decent_de1_scale_battery") == "81"


async def test_scale_battery_restored(
    hass: HomeAssistant, config_entry: MockConfigEntry, decaid: FakeDecaid
) -> None:
    """After a restart, the scale's battery shows its last reading until the scale is back."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("sensor.decent_de1_scale_battery", "64"),
                {"native_value": 64, "native_unit_of_measurement": "%"},
            )
        ],
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass, "binary_sensor.decent_de1_scale_connected") == STATE_OFF
    assert _state(hass, "sensor.decent_de1_scale_battery") == "64"


async def test_removes_de1app_entities(
    hass: HomeAssistant, config_entry: MockConfigEntry, decaid: FakeDecaid
) -> None:
    """Entities only the DE1 app has are removed once the tablet runs Decaid."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    for key in ("espresso_count", "steaming_count", "water_level"):
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{config_entry.entry_id}_{key}",
            config_entry=config_entry,
            suggested_object_id=f"decent_de1_{key}",
        )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert registry.async_get("sensor.decent_de1_espresso_count") is None
    assert registry.async_get("sensor.decent_de1_steaming_count") is None
    # Both apps have the water level: it stays.
    assert registry.async_get("sensor.decent_de1_water_level") is not None


async def test_rate_shot(
    hass: HomeAssistant, setup_decaid: MockConfigEntry, decaid: FakeDecaid
) -> None:
    """Rating the last shot (0-100) stores 0-10 in Decaid and updates the sensors."""
    result = await hass.services.async_call(
        DOMAIN,
        "rate_shot",
        {"config_entry_id": setup_decaid.entry_id, "enjoyment": 85, "notes": "Sweet"},
        blocking=True,
        return_response=True,
    )
    assert result == {"shot_id": "uuid-2"}
    assert (
        "update_shot",
        ("uuid-2", {"annotations": {"enjoyment": 8.5, "espressoNotes": "Sweet"}}),
    ) in decaid.calls
    assert _state(hass, "sensor.decent_de1_last_shot_enjoyment") == "85"
    row = hass.states.get("sensor.decent_de1_recent_brews").attributes["shots"][0]
    assert row["enjoyment"] == 85

    # Another shot, by ID; a rating or notes is required.
    await hass.services.async_call(
        DOMAIN,
        "rate_shot",
        {"config_entry_id": setup_decaid.entry_id, "shot_id": "uuid-1", "enjoyment": 40},
        blocking=True,
    )
    assert ("update_shot", ("uuid-1", {"annotations": {"enjoyment": 4.0}})) in decaid.calls
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN, "rate_shot", {"config_entry_id": setup_decaid.entry_id}, blocking=True
        )


@pytest.mark.parametrize(
    ("state", "stops"),
    [
        ("espresso", True),
        ("steam", True),
        ("hotWater", True),
        ("flush", True),
        ("descaling", True),
        ("sleeping", False),
        ("idle", False),
        ("heating", False),
        ("fwUpgrade", False),
    ],
)
async def test_stop(
    hass: HomeAssistant, setup_decaid: MockConfigEntry, decaid: FakeDecaid, state: str, stops: bool
) -> None:
    """Stop ends what is running, by the machine's state now; it never wakes the machine."""
    # Home Assistant still has the state from setup (asleep).
    decaid.state["state"] = {"state": state, "substate": "idle"}
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.decent_de1_stop"}, blocking=True
    )
    assert (("set_state", "idle") in decaid.calls) is stops


async def test_stop_fails(
    hass: HomeAssistant, setup_decaid: MockConfigEntry, decaid: FakeDecaid
) -> None:
    """A stop that didn't reach the machine is an error."""
    decaid.fail = DecentConnectionError("no answer")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button", "press", {"entity_id": "button.decent_de1_stop"}, blocking=True
        )


@pytest.mark.parametrize(
    ("entity", "before", "value", "patch_", "after"),
    [
        (
            "steam_target_temperature",
            "150",
            145,
            ("steamSettings", "targetTemperature", 145),
            "145",
        ),
        ("steam_duration", "50", 60, ("steamSettings", "duration", 60), "60"),
        ("steam_flow", "0.8", 1.2, ("steamSettings", "flow", 1.2), "1.2"),
        ("hot_water_temperature", "75", 80, ("hotWaterData", "targetTemperature", 80), "80"),
        ("hot_water_volume", "50", 120, ("hotWaterData", "volume", 120), "120"),
        ("hot_water_duration", "30", 40, ("hotWaterData", "duration", 40), "40"),
        ("hot_water_flow", "10.0", 6.5, ("hotWaterData", "flow", 6.5), "6.5"),
    ],
)
async def test_steam_and_hot_water_settings(
    hass: HomeAssistant,
    setup_decaid: MockConfigEntry,
    decaid: FakeDecaid,
    freezer: FrozenDateTimeFactory,
    entity: str,
    before: str,
    value: float,
    patch_: tuple[str, str, float],
    after: str,
) -> None:
    """Each setting is read from the workflow, and changed without touching the others."""
    entity_id = f"number.decent_de1_{entity}"
    assert _state(hass, entity_id) == before
    others = {k: v for k, v in decaid.workflow[patch_[0]].items() if k != patch_[1]}
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True
    )
    (sent,) = [body for name, body in decaid.calls if name == "update_workflow"]
    assert sent == {patch_[0]: {patch_[1]: patch_[2]}}
    assert type(sent[patch_[0]][patch_[1]]) is type(patch_[2])
    assert _state(hass, entity_id) == after
    assert others.items() <= decaid.workflow[patch_[0]].items()
    await _tick(hass, freezer, 61)
    assert _state(hass, entity_id) == after


async def test_steam_settings_limits_and_off(
    hass: HomeAssistant,
    setup_decaid: MockConfigEntry,
    decaid: FakeDecaid,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Too hot or too cold is refused; steam turned off in Decaid shows as 0."""
    entity_id = "number.decent_de1_steam_target_temperature"
    for value in (134, 161):
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                "number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True
            )
    assert not [c for c in decaid.calls if c[0] == "update_workflow"]
    decaid.workflow["steamSettings"]["targetTemperature"] = 0
    await _tick(hass, freezer, 61)
    assert _state(hass, entity_id) == "0"


async def _power(hass: HomeAssistant, on: bool) -> None:
    await hass.services.async_call(
        "switch",
        "turn_on" if on else "turn_off",
        {"entity_id": "switch.decent_de1_power"},
        blocking=True,
    )


@pytest.mark.parametrize(
    "state", ["espresso", "steam", "hotWater", "flush", "cleaning", "fwUpgrade", "pistonPurge"]
)
async def test_power_leaves_busy_machine_alone(
    hass: HomeAssistant, setup_decaid: MockConfigEntry, decaid: FakeDecaid, state: str
) -> None:
    """Neither on nor off cuts short what the machine is doing."""
    # Home Assistant still has the state from setup (asleep).
    decaid.state["state"] = {"state": state, "substate": "pouring"}
    await _power(hass, True)
    with pytest.raises(HomeAssistantError) as err:
        await _power(hass, False)
    assert err.value.translation_key == "machine_busy"
    assert not [c for c in decaid.calls if c[0] == "set_state"]


@pytest.mark.parametrize("state", ["idle", "heating", "schedIdle"])
async def test_power_when_idle(
    hass: HomeAssistant, setup_decaid: MockConfigEntry, decaid: FakeDecaid, state: str
) -> None:
    """On sends nothing to an awake machine; off puts it to sleep."""
    decaid.state["state"] = {"state": state, "substate": "idle"}
    await _power(hass, True)
    assert not [c for c in decaid.calls if c[0] == "set_state"]
    await _power(hass, False)
    assert [c for c in decaid.calls if c[0] == "set_state"] == [("set_state", "sleeping")]


async def test_power_on_right_after_off(
    hass: HomeAssistant, setup_decaid: MockConfigEntry, decaid: FakeDecaid
) -> None:
    """On is sent while the machine is still falling asleep (and reports idle)."""
    decaid.state["state"] = {"state": "idle", "substate": "idle"}

    async def slow_set_state(state: str) -> None:
        decaid.calls.append(("set_state", state))  # the state changes later

    with patch.object(decaid, "set_state", slow_set_state):
        await _power(hass, False)
        await _power(hass, True)
    assert [c for c in decaid.calls if c[0] == "set_state"] == [
        ("set_state", "sleeping"),
        ("set_state", "idle"),
    ]


URL = "https://visualizer.coffee/shots/"


async def test_recent_brews_follow_changes(
    hass: HomeAssistant,
    setup_decaid: MockConfigEntry,
    decaid: FakeDecaid,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A weight, rating or link that changes in Decaid later reaches the table and last shot."""
    rows = hass.states.get("sensor.decent_de1_recent_brews").attributes["shots"]
    assert [row["visualizer_url"] for row in rows] == [None, None, None]
    duration = rows[0]["duration"]

    decaid.shots[0]["annotations"].update(actualYield=37.2, enjoyment=9)
    decaid.shots[0]["annotations"]["extras"] = {"visualizerId": "v-new"}
    decaid.shots[2]["annotations"]["extras"] = {"visualizerId": "v-old"}
    await _tick(hass, freezer, 901)

    rows = hass.states.get("sensor.decent_de1_recent_brews").attributes["shots"]
    assert [row["visualizer_url"] for row in rows] == [f"{URL}v-new", None, f"{URL}v-old"]
    assert (rows[0]["drink_weight"], rows[0]["ratio"]) == (37.2, 2.07)
    assert rows[0]["enjoyment"] == 90
    assert rows[0]["duration"] == duration  # the list has no duration: kept
    assert _state(hass, "sensor.decent_de1_last_shot_weight") == "37.2"
    link = hass.states.get("sensor.decent_de1_last_shot_on_visualizer")
    assert link.attributes["url"] == f"{URL}v-new"

    # Nothing changed: the store isn't written again.
    with patch.object(setup_decaid.runtime_data, "_async_save_store") as save:
        await _tick(hass, freezer, 901)
    save.assert_not_called()


async def test_new_shot_linked_by_decaid(
    hass: HomeAssistant,
    setup_decaid: MockConfigEntry,
    decaid: FakeDecaid,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Decaid uploads a shot just after saving it: linked a minute later, with an event."""
    decaid.shots.insert(0, _shot("uuid-3", "2026-12-14T10:00:00-07:00", measurements=True))
    await _tick(hass, freezer, 901)
    event = hass.states.get("event.decent_de1_shot")
    assert event.attributes["event_type"] == "shot_completed"

    decaid.shots[0]["annotations"]["extras"] = {"visualizerId": "v-3"}
    await _tick(hass, freezer, 61)
    event = hass.states.get("event.decent_de1_shot")
    assert event.attributes["event_type"] == "visualizer_linked"
    rows = hass.states.get("sensor.decent_de1_recent_brews").attributes["shots"]
    assert rows[0]["shot_id"] == "uuid-3"
    assert rows[0]["visualizer_url"] == f"{URL}v-3"


def test_visualizer_match_closest() -> None:
    """Decaid's start time is a few seconds before Visualizer's; the closest shot wins."""
    items = [{"id": "far", "clock": 1010}, {"id": "near", "clock": 1005}, {"id": "bad"}]
    assert VisualizerClient.match(items, 1000.4) == "near"
    assert VisualizerClient.match(items, 1040) is None
