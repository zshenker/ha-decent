"""Tests for setup, polling and entities."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.decent_de1.api import DecentAuthError, DecentConnectionError
from custom_components.decent_de1.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import ESPRESSO_DETAILS, IDLE_DETAILS, FakeTablet, load_shot


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_setup_asleep(
    hass: HomeAssistant, setup_integration: MockConfigEntry, tablet: FakeTablet
) -> None:
    """Asleep: state known, idle-only values unknown, counts seeded from the last shot."""
    assert setup_integration.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.decent_de1_state").state == "sleep"
    assert hass.states.get("switch.decent_de1_power").state == STATE_OFF
    assert hass.states.get("sensor.decent_de1_group_head_temperature").state == STATE_UNKNOWN
    assert hass.states.get("sensor.decent_de1_espresso_count").state == "1988"
    assert hass.states.get("sensor.decent_de1_tablet_battery").state == "56"
    assert hass.states.get("binary_sensor.decent_de1_tablet_charging").state == STATE_OFF
    # Profile comes from the last shot's settings.
    assert hass.states.get("select.decent_de1_profile").state == "Filter3"
    # Last shot
    assert hass.states.get("sensor.decent_de1_last_shot_weight").state == "36.5"
    assert hass.states.get("sensor.decent_de1_last_shot_dose").state == "18.0"
    assert hass.states.get("sensor.decent_de1_last_shot_ratio").state == "2.03"
    assert hass.states.get("sensor.decent_de1_last_shot_profile").state == "Filter3"
    assert hass.states.get("sensor.decent_de1_last_shot_peak_pressure").state == "9.12"
    assert hass.states.get("sensor.decent_de1_last_shot").state == "2026-12-04T15:29:27+00:00"
    # The startup shot does not fire the event.
    assert hass.states.get("event.decent_de1_shot").state == STATE_UNKNOWN

    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), "decent_test")
    assert (DOMAIN, "decent_test") in device.identifiers
    assert device.sw_version == "1.46.1.1"
    assert device.hw_version == "Firmware 1333"
    assert device.manufacturer == "Decent Espresso"


async def test_hidden_profiles_and_options(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Hidden profiles are left out of the options; titles are used."""
    state = hass.states.get("select.decent_de1_profile")
    assert state.attributes["options"] == ["Blooming espresso", "Default", "Filter3"]


async def test_idle_espresso_and_new_shot(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    tablet: FakeTablet,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Wake, pull a shot, and pick up the new shot file afterwards."""
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.decent_de1_power"}, blocking=True
    )
    await hass.async_block_till_done()
    assert ("set_active", True) in tablet.calls
    assert hass.states.get("switch.decent_de1_power").state == STATE_ON
    assert hass.states.get("sensor.decent_de1_state").state == "idle"
    assert hass.states.get("sensor.decent_de1_group_head_temperature").state == "92.5"
    assert hass.states.get("sensor.decent_de1_water_level").state == "1210"
    assert hass.states.get("binary_sensor.decent_de1_tablet_charging").state == STATE_ON
    assert hass.states.get("sensor.decent_de1_shot_pressure").state == STATE_UNKNOWN

    tablet.details = dict(ESPRESSO_DETAILS)
    await _tick(hass, freezer, 16)
    assert hass.states.get("sensor.decent_de1_state").state == "espresso"
    assert hass.states.get("sensor.decent_de1_shot_pressure").state == "8.95"
    assert hass.states.get("sensor.decent_de1_shot_weight").state == "18.3"
    assert hass.states.get("sensor.decent_de1_shot_time").state == "12.4"
    # Asleep-only values keep their last value while brewing.
    assert hass.states.get("sensor.decent_de1_water_level").state == "1210"
    # While brewing it polls at the live update rate (5 s by default).
    assert setup_integration.runtime_data.update_interval == timedelta(seconds=5)

    # Shot ends; the file appears a little later.
    tablet.details = dict(IDLE_DETAILS)
    await _tick(hass, freezer, 5)
    assert hass.states.get("sensor.decent_de1_shot_pressure").state == STATE_UNKNOWN
    assert hass.states.get("event.decent_de1_shot").state == STATE_UNKNOWN

    new_shot = load_shot()
    new_shot["timestamp"] = new_shot["clock"] = "1796450000"
    new_shot["meta"]["out"] = "40.1"
    tablet.shots["20261205T060000"] = new_shot
    await _tick(hass, freezer, 16)

    event = hass.states.get("event.decent_de1_shot")
    assert event.state != STATE_UNKNOWN
    assert event.attributes["event_type"] == "shot_completed"
    assert event.attributes["drink_weight"] == 40.1
    assert event.attributes["shot_id"] == "20261205T060000"
    assert hass.states.get("sensor.decent_de1_last_shot_weight").state == "40.1"


async def test_select_profile(
    hass: HomeAssistant, setup_integration: MockConfigEntry, tablet: FakeTablet
) -> None:
    """Choosing a title selects its file."""
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.decent_de1_profile", "option": "Blooming espresso"},
        blocking=True,
    )
    assert ("select_profile", "blooming.tcl") in tablet.calls
    assert hass.states.get("select.decent_de1_profile").state == "Blooming espresso"


async def test_profile_titles_cached(
    hass: HomeAssistant, config_entry: MockConfigEntry, tablet: FakeTablet
) -> None:
    """Titles are read once and then cached across reloads."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    reads = [c for c in tablet.calls if c[0] == "get_profile"]
    assert len(reads) == 4

    tablet.calls.clear()
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not [c for c in tablet.calls if c[0] == "get_profile"]

    # The refresh button re-reads everything.
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.decent_de1_refresh_profiles"}, blocking=True
    )
    assert len([c for c in tablet.calls if c[0] == "get_profile"]) == 4


async def test_unreachable(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    tablet: FakeTablet,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Entities go unavailable when the tablet stops answering."""
    tablet.fail = DecentConnectionError("down")
    await _tick(hass, freezer, 61)
    assert hass.states.get("sensor.decent_de1_state").state == STATE_UNAVAILABLE
    tablet.fail = None
    await _tick(hass, freezer, 61)
    assert hass.states.get("sensor.decent_de1_state").state == "sleep"


async def test_setup_retry(
    hass: HomeAssistant, config_entry: MockConfigEntry, tablet: FakeTablet
) -> None:
    """Setup is retried while the tablet is unreachable."""
    tablet.fail = DecentConnectionError("down")
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_auth_failure_starts_reauth(
    hass: HomeAssistant, config_entry: MockConfigEntry, tablet: FakeTablet
) -> None:
    """A rejected key starts a reauth flow."""
    tablet.fail = DecentAuthError("nope")
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_unload(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """The entry unloads."""
    assert await hass.config_entries.async_unload(setup_integration.entry_id)
    assert setup_integration.state is ConfigEntryState.NOT_LOADED


async def test_coffee_units_with_us_system(
    hass: HomeAssistant, config_entry: MockConfigEntry, tablet: FakeTablet
) -> None:
    """Pressure, flow and water stay in bar, mL/s and mL on a US-unit system."""
    from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

    hass.config.units = US_CUSTOMARY_SYSTEM
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.decent_de1_last_shot_peak_pressure")
    assert state.attributes["unit_of_measurement"] == "bar"
    assert state.state == "9.12"
    assert (
        hass.states.get("sensor.decent_de1_shot_flow").attributes["unit_of_measurement"] == "mL/s"
    )
    assert (
        hass.states.get("sensor.decent_de1_water_level").attributes["unit_of_measurement"] == "mL"
    )


async def test_disabled_by_default(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """Rarely used sensors start disabled."""
    registry = er.async_get(hass)
    for entity_id in (
        "sensor.decent_de1_bean",
        "sensor.decent_de1_last_shot_tds",
        "sensor.decent_de1_shot_flow_by_weight",
    ):
        entry = registry.async_get(entity_id)
        assert entry is not None, entity_id
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_power_switch_holds_requested_state(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    tablet: FakeTablet,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The switch doesn't flip back while the machine is still waking up."""

    async def slow_set_active(active: bool) -> None:
        tablet.calls.append(("set_active", active))  # state changes later

    tablet.set_active = slow_set_active
    coordinator = setup_integration.runtime_data

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.decent_de1_power"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.decent_de1_state").state == "sleep"
    assert hass.states.get("switch.decent_de1_power").state == STATE_ON
    assert coordinator.update_interval == timedelta(seconds=2)

    # Still asleep at the next poll: the switch stays on.
    await _tick(hass, freezer, 2)
    assert hass.states.get("switch.decent_de1_power").state == STATE_ON

    # Awake: confirmed, and polling goes back to the idle interval.
    tablet.details = dict(IDLE_DETAILS)
    await _tick(hass, freezer, 2)
    assert hass.states.get("switch.decent_de1_power").state == STATE_ON
    assert coordinator.power_target is None
    assert coordinator.update_interval == timedelta(seconds=15)


async def test_power_switch_gives_up_after_timeout(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    tablet: FakeTablet,
    freezer: FrozenDateTimeFactory,
) -> None:
    """If the machine never wakes, the switch shows its real state again."""

    async def ignored_set_active(active: bool) -> None:
        tablet.calls.append(("set_active", active))

    tablet.set_active = ignored_set_active
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.decent_de1_power"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("switch.decent_de1_power").state == STATE_ON

    for _ in range(16):
        await _tick(hass, freezer, 2)
    assert hass.states.get("switch.decent_de1_power").state == STATE_OFF
    assert setup_integration.runtime_data.update_interval == timedelta(seconds=60)


async def test_removes_decaid_entities(
    hass: HomeAssistant, config_entry: MockConfigEntry, tablet: FakeTablet
) -> None:
    """Entities only Decaid has are removed once the tablet runs the DE1 app."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    for domain, key in (
        ("sensor", "scale_battery"),
        ("button", "tare_scale"),
        ("switch", "wake_schedule_abc_enabled"),
        ("switch", "power"),
    ):
        registry.async_get_or_create(
            domain,
            DOMAIN,
            f"{config_entry.entry_id}_{key}",
            config_entry=config_entry,
            suggested_object_id=f"decent_de1_{key}",
        )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get("sensor.decent_de1_scale_battery") is None
    assert registry.async_get("button.decent_de1_tare_scale") is None
    assert registry.async_get("switch.decent_de1_wake_schedule_abc_enabled") is None
    assert registry.async_get("switch.decent_de1_power") is not None


async def test_power_leaves_shot_alone(
    hass: HomeAssistant, setup_integration: MockConfigEntry, tablet: FakeTablet
) -> None:
    """With the DE1 app too, neither on nor off cuts a shot short."""
    tablet.details = {**tablet.details, "state": "Espresso", "substate": "pouring"}
    entity = {"entity_id": "switch.decent_de1_power"}
    await hass.services.async_call("switch", "turn_on", entity, blocking=True)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("switch", "turn_off", entity, blocking=True)
    assert not [c for c in tablet.calls if c[0] == "set_active"]
