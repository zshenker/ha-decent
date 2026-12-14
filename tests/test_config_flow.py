"""Tests for the config and options flows."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.decent_de1.api import DecentAuthError, DecentConnectionError
from custom_components.decent_de1.const import (
    CONF_AUTH_KEY,
    CONF_DECAID_PORT,
    CONF_IDLE_INTERVAL,
    CONF_LIVE_INTERVAL,
    CONF_SLEEP_INTERVAL,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import FakeTablet


async def _start_de1(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "de1"}
    )
    assert result["step_id"] == "de1"
    return result


async def test_user_flow(hass: HomeAssistant, tablet: FakeTablet) -> None:
    """A reachable tablet creates an entry."""
    result = await _start_de1(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: " 192.0.2.10 ", CONF_PORT: 8888}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Decent DE1"
    assert result["data"] == {CONF_HOST: "192.0.2.10", CONF_DECAID_PORT: 8080, CONF_PORT: 8888}


async def test_user_flow_errors(hass: HomeAssistant, tablet: FakeTablet) -> None:
    """Errors are shown, and the flow recovers."""
    result = await _start_de1(hass)
    for error, key in (
        (DecentConnectionError("x"), "cannot_connect"),
        (DecentAuthError("x"), "invalid_auth"),
        (RuntimeError("x"), "unknown"),
    ):
        tablet.fail = error
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.10", CONF_PORT: 8888}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": key}
    tablet.fail = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "192.0.2.10", CONF_PORT: 8888, CONF_AUTH_KEY: "secret"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_AUTH_KEY] == "secret"


async def test_already_configured(
    hass: HomeAssistant, config_entry: MockConfigEntry, tablet: FakeTablet
) -> None:
    """The same host and port can only be added once."""
    config_entry.add_to_hass(hass)
    result = await _start_de1(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.10", CONF_PORT: 8888}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure(
    hass: HomeAssistant, setup_integration: MockConfigEntry, tablet: FakeTablet
) -> None:
    """The address can be changed."""
    result = await setup_integration.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.20", CONF_PORT: 8889}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert setup_integration.data[CONF_HOST] == "192.0.2.20"
    assert setup_integration.data[CONF_PORT] == 8889


async def test_reauth(
    hass: HomeAssistant, setup_integration: MockConfigEntry, tablet: FakeTablet
) -> None:
    """A new key can be entered."""
    result = await setup_integration.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    tablet.fail = DecentAuthError("x")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_AUTH_KEY: "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    tablet.fail = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_AUTH_KEY: "right"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert setup_integration.data[CONF_AUTH_KEY] == "right"


async def test_options(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """Polling intervals and the live update rate can be changed."""
    result = await hass.config_entries.options.async_init(setup_integration.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_SLEEP_INTERVAL: 120, CONF_IDLE_INTERVAL: 30, CONF_LIVE_INTERVAL: "2"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert setup_integration.options == {
        CONF_SLEEP_INTERVAL: 120,
        CONF_IDLE_INTERVAL: 30,
        CONF_LIVE_INTERVAL: 2,
    }
    assert setup_integration.runtime_data.update_interval.total_seconds() == 120
