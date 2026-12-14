"""Config flow for the Decent Espresso integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_EMAIL, CONF_HOST, CONF_PASSWORD, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import config_entry_oauth2_flow, selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import DecentAuthError, DecentError
from .backend import async_connect
from .const import (
    AUTH_METHOD_OAUTH,
    AUTH_METHOD_PASSWORD,
    CONF_AUTH_KEY,
    CONF_AUTH_METHOD,
    CONF_DECAID_PORT,
    CONF_ENTRY_TYPE,
    CONF_IDLE_INTERVAL,
    CONF_LIVE_INTERVAL,
    CONF_SLEEP_INTERVAL,
    DEFAULT_DECAID_PORT,
    DEFAULT_IDLE_INTERVAL,
    DEFAULT_LIVE_INTERVAL,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_SLEEP_INTERVAL,
    DOMAIN,
    ENTRY_TYPE_VISUALIZER,
    LIVE_INTERVAL_OPTIONS,
    LOGGER,
    VISUALIZER_SCOPE,
)
from .visualizer import (
    VisualizerAuthError,
    VisualizerClient,
    VisualizerError,
    async_register_visualizer,
    basic_auth,
    is_visualizer_entry,
)

_PASSWORD = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


_PORT_RANGE = vol.All(vol.Coerce(int), vol.Range(min=1, max=65535))


def _connection_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
            vol.Required(
                CONF_DECAID_PORT, default=defaults.get(CONF_DECAID_PORT, DEFAULT_DECAID_PORT)
            ): _PORT_RANGE,
            vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): _PORT_RANGE,
            vol.Optional(
                CONF_AUTH_KEY,
                description={"suggested_value": defaults.get(CONF_AUTH_KEY)},
            ): _PASSWORD,
        }
    )


class DecentConfigFlow(config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN):
    """Set up a DE1 (Decaid, or the DE1 app's REST plugin) or a Visualizer.coffee account."""

    VERSION = 1
    DOMAIN = DOMAIN

    @property
    def logger(self) -> logging.Logger:
        """Return the logger for the OAuth flow."""
        return LOGGER

    @property
    def extra_authorize_data(self) -> dict[str, Any]:
        """Ask Visualizer for read access only."""
        return {"scope": VISUALIZER_SCOPE}

    async def _validate(self, data: Mapping[str, Any]) -> str | None:
        """Return an error key, or None when Decaid or the DE1 app answers."""
        try:
            await async_connect(self.hass, data)
        except DecentAuthError:
            return "invalid_auth"
        except DecentError as err:
            LOGGER.debug("Cannot connect to %s: %s", data[CONF_HOST], err)
            return "cannot_connect"
        except Exception:
            LOGGER.exception("Unexpected error validating the DE1")
            return "unknown"
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose what to add: a DE1, or a Visualizer.coffee account."""
        return self.async_show_menu(step_id="user", menu_options=["de1", "visualizer"])

    async def async_step_visualizer(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in to Visualizer.coffee (email + password unless OAuth is available)."""
        if async_register_visualizer(self.hass):
            return self.async_show_menu(
                step_id="visualizer",
                menu_options=["visualizer_password", "visualizer_oauth"],
            )
        return await self.async_step_visualizer_password()

    async def async_step_visualizer_oauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in to Visualizer.coffee with OAuth."""
        if not async_register_visualizer(self.hass):
            return self.async_abort(reason="visualizer_unavailable")
        return await self.async_step_pick_implementation()

    async def _visualizer_me(
        self, client: VisualizerClient
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Return (account, error key)."""
        try:
            return await client.me(), None
        except VisualizerAuthError:
            return None, "invalid_auth"
        except VisualizerError as err:
            LOGGER.debug("Visualizer /me failed: %s", err)
            return None, "cannot_connect"

    async def _visualizer_finish(
        self, me: dict[str, Any], data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Create the Visualizer entry, or update it on reauth."""
        await self.async_set_unique_id(f"visualizer_{me['id']}")
        data = {**data, CONF_ENTRY_TYPE: ENTRY_TYPE_VISUALIZER}
        if self.source == "reauth":
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=f"Visualizer ({me.get('name')})", data=data)

    async def async_step_visualizer_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in to Visualizer.coffee with email and password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            client = VisualizerClient(
                async_get_clientsession(self.hass),
                basic_auth(email, user_input[CONF_PASSWORD]),
            )
            me, error = await self._visualizer_me(client)
            if me is not None:
                return await self._visualizer_finish(
                    me,
                    {
                        CONF_AUTH_METHOD: AUTH_METHOD_PASSWORD,
                        CONF_EMAIL: email,
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                    },
                )
            errors["base"] = error or "unknown"
        return self.async_show_form(
            step_id="visualizer_password",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_EMAIL, default=(user_input or {}).get(CONF_EMAIL, "")
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.EMAIL, autocomplete="username"
                        )
                    ),
                    vol.Required(CONF_PASSWORD): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.PASSWORD,
                            autocomplete="current-password",
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Create (or update, on reauth) the Visualizer account entry."""
        bearer = f"Bearer {data['token']['access_token']}"

        async def _bearer() -> str:
            return bearer

        me, _error = await self._visualizer_me(
            VisualizerClient(async_get_clientsession(self.hass), _bearer)
        )
        if me is None:
            return self.async_abort(reason="oauth_failed")
        return await self._visualizer_finish(me, {**data, CONF_AUTH_METHOD: AUTH_METHOD_OAUTH})

    async def async_step_de1(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the tablet's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_HOST] = user_input[CONF_HOST].strip()
            self._async_abort_entries_match({CONF_HOST: user_input[CONF_HOST]})
            if not (error := await self._validate(user_input)):
                return self.async_create_entry(title=DEFAULT_NAME, data=user_input)
            errors["base"] = error
        return self.async_show_form(
            step_id="de1",
            data_schema=_connection_schema(user_input or {}),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address, port or key."""
        entry = self._get_reconfigure_entry()
        if is_visualizer_entry(entry):
            return self.async_abort(reason="not_supported")
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_HOST] = user_input[CONF_HOST].strip()
            if not (error := await self._validate(user_input)):
                return self.async_update_reload_and_abort(entry, data_updates=user_input)
            errors["base"] = error
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_connection_schema(user_input or entry.data),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The tablet rejected the key, or the Visualizer sign-in expired."""
        if entry_data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_VISUALIZER:
            if entry_data.get(CONF_AUTH_METHOD) == AUTH_METHOD_PASSWORD:
                return await self.async_step_reauth_visualizer_password()
            return await self.async_step_reauth_visualizer()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_visualizer(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm signing in to Visualizer again."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_visualizer")
        return await self.async_step_visualizer_oauth()

    async def async_step_reauth_visualizer_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the Visualizer password again."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            client = VisualizerClient(
                async_get_clientsession(self.hass),
                basic_auth(entry.data[CONF_EMAIL], user_input[CONF_PASSWORD]),
            )
            me, error = await self._visualizer_me(client)
            if me is not None:
                return await self._visualizer_finish(
                    me, {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
            errors["base"] = error or "unknown"
        return self.async_show_form(
            step_id="reauth_visualizer_password",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PASSWORD): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.PASSWORD,
                            autocomplete="current-password",
                        )
                    )
                }
            ),
            description_placeholders={"email": entry.data[CONF_EMAIL]},
            errors=errors,
        )

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new authentication key."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_AUTH_KEY: user_input.get(CONF_AUTH_KEY)}
            if not (error := await self._validate(data)):
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_AUTH_KEY: data[CONF_AUTH_KEY]}
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Optional(CONF_AUTH_KEY): _PASSWORD}),
            errors=errors,
        )

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Only DE1 entries have options."""
        return not is_visualizer_entry(config_entry)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> DecentOptionsFlow:
        """Return the options flow."""
        return DecentOptionsFlow()


class DecentOptionsFlow(OptionsFlow):
    """Polling intervals and the live update rate."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            user_input[CONF_LIVE_INTERVAL] = int(user_input[CONF_LIVE_INTERVAL])
            return self.async_create_entry(data=user_input)
        options = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SLEEP_INTERVAL,
                        default=options.get(CONF_SLEEP_INTERVAL, DEFAULT_SLEEP_INTERVAL),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=10,
                            max=600,
                            step=5,
                            unit_of_measurement="s",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_IDLE_INTERVAL,
                        default=options.get(CONF_IDLE_INTERVAL, DEFAULT_IDLE_INTERVAL),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=5,
                            max=300,
                            step=5,
                            unit_of_measurement="s",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_LIVE_INTERVAL,
                        default=str(options.get(CONF_LIVE_INTERVAL, DEFAULT_LIVE_INTERVAL)),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=list(LIVE_INTERVAL_OPTIONS),
                            translation_key=CONF_LIVE_INTERVAL,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
        )
