"""Tests for Visualizer.coffee sign-in and shot linking."""

from __future__ import annotations

from collections.abc import Generator
from datetime import timedelta
import time
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.decent_de1.const import (
    AUTH_METHOD_PASSWORD,
    CONF_AUTH_METHOD,
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_VISUALIZER,
    VISUALIZER_API,
    VISUALIZER_AUTHORIZE_URL,
    VISUALIZER_TOKEN_URL,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_entry_oauth2_flow

from .conftest import ESPRESSO_DETAILS, IDLE_DETAILS, FakeTablet, load_shot

SHOT_CLOCK = 1796398167  # the sample shot
NEW_CLOCK = 1796450000


@pytest.fixture
def client_id() -> Generator[None]:
    """Pretend the integration ships a Visualizer client ID."""
    with patch("custom_components.decent_de1.visualizer.VISUALIZER_CLIENT_ID", "test-client"):
        yield


@pytest.fixture
def password_entry() -> MockConfigEntry:
    """A Visualizer account signed in with email and password."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Visualizer (Zac)",
        unique_id="visualizer_u-1",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_VISUALIZER,
            CONF_AUTH_METHOD: AUTH_METHOD_PASSWORD,
            CONF_EMAIL: "me@example.com",
            CONF_PASSWORD: "pw",
        },
    )


@pytest.fixture
def visualizer_entry() -> MockConfigEntry:
    """A signed-in Visualizer account."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Visualizer (Zac)",
        unique_id="visualizer_u-1",
        data={
            CONF_ENTRY_TYPE: ENTRY_TYPE_VISUALIZER,
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "a",
                "refresh_token": "r",
                "expires_at": time.time() + 3600,
                "token_type": "Bearer",
            },
        },
    )


@pytest.mark.usefixtures("current_request_with_host", "client_id")
async def test_oauth_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Sign in with PKCE and read-only scope."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "visualizer"}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["visualizer_password", "visualizer_oauth"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "visualizer_oauth"}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    url = result["url"]
    assert url.startswith(VISUALIZER_AUTHORIZE_URL)
    assert "client_id=test-client" in url
    assert "code_challenge_method=S256" in url
    assert "scope=read" in url

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": "https://example.com/auth/external/callback",
        },
    )
    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == 200

    aioclient_mock.post(
        VISUALIZER_TOKEN_URL,
        json={
            "access_token": "a",
            "refresh_token": "r",
            "token_type": "Bearer",
            "expires_in": 604800,
        },
    )
    aioclient_mock.get(f"{VISUALIZER_API}/me", json={"id": "u-1", "name": "Zac"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Visualizer (Zac)"
    assert result["data"][CONF_ENTRY_TYPE] == ENTRY_TYPE_VISUALIZER
    assert result["result"].unique_id == "visualizer_u-1"
    await hass.async_block_till_done()
    assert result["result"].state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("client_id")
async def test_expired_sign_in_starts_reauth(
    hass: HomeAssistant, visualizer_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """A rejected token asks the user to sign in again."""
    aioclient_mock.get(f"{VISUALIZER_API}/me", status=401)
    visualizer_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(visualizer_entry.entry_id)
    assert visualizer_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert flows and flows[0]["step_id"] == "reauth_visualizer"


async def test_links_shots(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    password_entry: MockConfigEntry,
    tablet: FakeTablet,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The startup shot and new shots get their Visualizer links."""
    aioclient_mock.get(f"{VISUALIZER_API}/me", json={"id": "u-1", "name": "Zac"})
    aioclient_mock.get(
        f"{VISUALIZER_API}/shots",
        params={"start_date": "2026-12-04", "items": 100},
        json={
            "data": [
                {"id": "old-id", "clock": SHOT_CLOCK - 3600},
                {"id": "v-1", "clock": SHOT_CLOCK + 1},
            ]
        },
    )
    password_entry.add_to_hass(hass)
    config_entry.add_to_hass(hass)
    # Setting up one entry sets up the integration, which loads both.
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert password_entry.state is ConfigEntryState.LOADED
    # Requests use HTTP Basic with the account's email and password.
    _method, _url, _data, headers = aioclient_mock.mock_calls[0]
    assert headers["Authorization"] == "Basic bWVAZXhhbXBsZS5jb206cHc="
    assert hass.states.get("sensor.decent_de1_last_shot_on_visualizer").state == "unknown"
    # The recent brews list is linked at startup.
    await hass.async_block_till_done(wait_background_tasks=True)
    (row,) = hass.states.get("sensor.decent_de1_recent_brews").attributes["shots"]
    assert row["visualizer_url"] == "https://visualizer.coffee/shots/v-1"

    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    linked = hass.states.get("sensor.decent_de1_last_shot_on_visualizer")
    assert linked.state == "v-1"
    assert linked.attributes["url"] == "https://visualizer.coffee/shots/v-1"
    # The startup shot is linked quietly: no event for an old shot.
    assert hass.states.get("event.decent_de1_shot").state == "unknown"

    # A new shot: not uploaded yet at 1 minute, found at 5 minutes.
    day = "2026-12-05"
    aioclient_mock.get(
        f"{VISUALIZER_API}/shots", params={"start_date": day, "items": 100}, json={"data": []}
    )
    # Brew, then go idle: the integration looks for the new shot file.
    tablet.details = dict(ESPRESSO_DETAILS)
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    tablet.details = dict(IDLE_DETAILS)
    shot = load_shot()
    shot["timestamp"] = shot["clock"] = str(NEW_CLOCK)
    tablet.shots["20261205T060000"] = shot
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("event.decent_de1_shot").attributes["event_type"] == "shot_completed"
    assert hass.states.get("sensor.decent_de1_last_shot_on_visualizer").state == "unknown"

    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.decent_de1_last_shot_on_visualizer").state == "unknown"

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{VISUALIZER_API}/shots",
        params={"start_date": day, "items": 100},
        json={"data": [{"id": "v-2", "clock": NEW_CLOCK}]},
    )
    freezer.tick(timedelta(seconds=301))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    linked = hass.states.get("sensor.decent_de1_last_shot_on_visualizer")
    assert linked.state == "v-2"
    assert linked.attributes["url"] == "https://visualizer.coffee/shots/v-2"
    event = hass.states.get("event.decent_de1_shot")
    assert event.attributes["event_type"] == "visualizer_linked"
    assert event.attributes["visualizer_url"] == "https://visualizer.coffee/shots/v-2"


async def test_password_flow(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Without a client ID, Visualizer goes straight to email and password."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "visualizer"}
    )
    assert result["step_id"] == "visualizer_password"

    aioclient_mock.get(f"{VISUALIZER_API}/me", status=401)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: "me@example.com", CONF_PASSWORD: "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{VISUALIZER_API}/me", json={"id": "u-1", "name": "Zac"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: " me@example.com ", CONF_PASSWORD: "pw"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Visualizer (Zac)"
    assert result["data"] == {
        CONF_ENTRY_TYPE: ENTRY_TYPE_VISUALIZER,
        CONF_AUTH_METHOD: AUTH_METHOD_PASSWORD,
        CONF_EMAIL: "me@example.com",
        CONF_PASSWORD: "pw",
    }


async def test_password_reauth(
    hass: HomeAssistant, password_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """A changed password is asked for again."""
    aioclient_mock.get(f"{VISUALIZER_API}/me", status=401)
    password_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(password_entry.entry_id)
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_visualizer_password"

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{VISUALIZER_API}/me", json={"id": "u-1", "name": "Zac"})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_PASSWORD: "new"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert password_entry.data[CONF_PASSWORD] == "new"


async def test_visualizer_added_later_links_without_reload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,  # before setup, so HA's web session is mocked
    setup_integration: MockConfigEntry,
    password_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Signing in to Visualizer after the DE1 is set up links its current shot."""
    aioclient_mock.get(f"{VISUALIZER_API}/me", json={"id": "u-1", "name": "Zac"})
    aioclient_mock.get(
        f"{VISUALIZER_API}/shots",
        params={"start_date": "2026-12-04", "items": 100},
        json={"data": [{"id": "v-1", "clock": SHOT_CLOCK}]},
    )
    # The DE1's own startup lookup finds no Visualizer account.
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.decent_de1_last_shot_on_visualizer").state == "unknown"

    password_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(password_entry.entry_id)
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    linked = hass.states.get("sensor.decent_de1_last_shot_on_visualizer")
    assert linked.state == "v-1"
    assert linked.attributes["url"] == "https://visualizer.coffee/shots/v-1"
    assert hass.states.get("event.decent_de1_shot").state == "unknown"


async def test_rejected_while_running_starts_reauth(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    password_entry: MockConfigEntry,
    tablet: FakeTablet,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A password changed after startup asks for the new one right away."""
    aioclient_mock.get(f"{VISUALIZER_API}/me", json={"id": "u-1", "name": "Zac"})
    aioclient_mock.get(
        f"{VISUALIZER_API}/shots",
        params={"start_date": "2026-12-04", "items": 100},
        status=401,
    )
    password_entry.add_to_hass(hass)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert password_entry.state is ConfigEntryState.LOADED
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_visualizer_password"
    assert flow["context"]["entry_id"] == password_entry.entry_id

    # The current shot's lookup is rejected too: still one flow, and no retries.
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(hass.config_entries.flow.async_progress()) == 1
    calls = aioclient_mock.call_count
    freezer.tick(timedelta(minutes=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert aioclient_mock.call_count == calls
