"""Fixtures for the Decent Espresso tests."""

from __future__ import annotations

from collections.abc import Generator
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.decent_de1.api import DecentApiError, DecentConnectionError
from custom_components.decent_de1.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant

FIXTURES = Path(__file__).parent / "fixtures"

IDLE_DETAILS = {
    "state": "Idle",
    "substate": "ready",
    "battery_percent": 56,
    "charger_on": 1,
    "profile": "Filter3",
    "espresso_count": 1988,
    "steaming_count": 14,
    "bean_brand": "Test Roaster",
    "bean_type": "Test Bean",
    "bean_notes": "",
    "roast_date": "2026-11-20",
    "roast_level": "Medium",
    "skin": "Insight_Dark",
    "head_temperature": 92.47,
    "mix_temperature": 88.91,
    "steam_heater_temperature": 140.2,
    "water_level_ml": 1210,
}
SLEEP_DETAILS = {"state": "Sleep", "substate": "ready", "battery_percent": 56, "charger_on": 0}
ESPRESSO_DETAILS = {
    "state": "Espresso",
    "substate": "pouring",
    "battery_percent": 57,
    "charger_on": 1,
    "espresso_elapsed": [0.0, 0.25, 12.4],
    "espresso_pressure": [0.0, 3.1, 8.95],
    "espresso_weight": [0.0, 0.0, 18.3],
    "espresso_flow": [0.0, 1.2, 2.1],
    "espresso_flow_weight": [0.0, 0.5, 1.8],
    "espresso_temperature_basket": [88.0, 90.1, 92.3],
    "espresso_temperature_mix": [87.0, 89.0, 91.0],
}

PROFILE_FILES = {
    "filter3.tcl": "author Decent\nprofile_title Filter3\nbeverage_type filter\nprofile_hidden 0\n",
    "default.tcl": "profile_title {Default}\nbeverage_type espresso\n",
    "blooming.tcl": "profile_title Filter3\nprofile_hide 0\nprofile_title {Blooming espresso}\n",
    "hidden_one.tcl": "profile_title {Old cleaning}\nprofile_hide 1\n",
}


def load_shot() -> dict[str, Any]:
    """Return the sample shot."""
    return json.loads((FIXTURES / "shot_v2.json").read_text())


class FakeTablet:
    """Stands in for DecentClient; tests change its attributes."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.details: dict[str, Any] = dict(SLEEP_DETAILS)
        self.profiles: dict[str, str] = dict(PROFILE_FILES)
        self.shots: dict[str, dict[str, Any]] = {"20261204T232927": load_shot()}
        self.extra_shot_ids: list[str] = ["20261101T080000"]
        self.fail: Exception | None = None
        self.calls: list[tuple[str, Any]] = []
        self.base_url = "http://192.0.2.10:8888"
        self.sdb: list[dict[str, Any]] | None = None
        self.dye = True

    def _check(self) -> None:
        if self.fail:
            raise self.fail

    async def get_status(self) -> dict[str, Any]:
        self._check()
        return {"is_active": "false" if self.details["state"] == "Sleep" else "true"}

    async def get_details(self) -> dict[str, Any]:
        self._check()
        return dict(self.details)

    async def set_active(self, active: bool) -> None:
        self._check()
        self.calls.append(("set_active", active))
        self.details = dict(IDLE_DETAILS if active else SLEEP_DETAILS)

    async def list_profiles(self) -> list[str]:
        self._check()
        return list(self.profiles)

    async def get_profile(self, filename: str) -> str:
        self._check()
        self.calls.append(("get_profile", filename))
        if filename not in self.profiles:
            raise DecentApiError("missing")
        return self.profiles[filename]

    async def select_profile(self, filename: str) -> None:
        self._check()
        self.calls.append(("select_profile", filename))
        if filename not in self.profiles:
            raise DecentApiError("missing")

    async def upload_profile(self, filename: str, content: str) -> None:
        self._check()
        self.calls.append(("upload_profile", filename))
        self.profiles[filename] = content

    async def list_shots(self) -> list[str]:
        self._check()
        return sorted([*self.extra_shot_ids, *self.shots])

    async def get_shot(self, shot_id: str) -> dict[str, Any]:
        self._check()
        if shot_id not in self.shots:
            raise DecentApiError("HTTP 500")
        return self.shots[shot_id]

    async def list_shots_sdb(self) -> list[dict[str, Any]]:
        self._check()
        if self.sdb is None:
            raise DecentApiError("HTTP 500")
        return list(self.sdb)

    async def plan_next_shot(self, shot_id: str) -> None:
        self._check()
        self.calls.append(("plan_next_shot", shot_id))
        if not self.dye:
            raise DecentApiError("HTTP 500")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable custom integrations."""


class NoDecaid:
    """Decaid isn't running: every request fails to connect."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.host = "192.0.2.10"
        self.base_url = "http://192.0.2.10:8080"

    def __getattr__(self, name: str) -> Any:
        async def _fail(*args: Any, **kwargs: Any) -> Any:
            raise DecentConnectionError("Decaid is not running")

        return _fail


@pytest.fixture
def tablet() -> Generator[FakeTablet]:
    """The tablet runs the DE1 app (a fake one); Decaid isn't running."""
    fake = FakeTablet()
    with (
        patch("custom_components.decent_de1.backend.DecentClient", return_value=fake),
        patch("custom_components.decent_de1.backend.DecaidClient", NoDecaid),
    ):
        yield fake


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """A config entry for the test tablet."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Decent DE1",
        data={CONF_HOST: "192.0.2.10", CONF_PORT: 8888},
        entry_id="decent_test",
    )


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant, config_entry: MockConfigEntry, tablet: FakeTablet
) -> MockConfigEntry:
    """Set up the integration with the fake tablet."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


__all__ = ["DecentConnectionError"]
