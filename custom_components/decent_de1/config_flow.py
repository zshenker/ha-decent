"""Config flow for the Decent Espresso integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import DecentAuthError, DecentClient, DecentError
from .const import (
    CONF_AUTH_KEY,
    CONF_IDLE_INTERVAL,
    CONF_SLEEP_INTERVAL,
    DEFAULT_IDLE_INTERVAL,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_SLEEP_INTERVAL,
    DOMAIN,
    LOGGER,
)

_PASSWORD = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


def _connection_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
            vol.Required(
                CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            vol.Optional(
                CONF_AUTH_KEY,
                description={"suggested_value": defaults.get(CONF_AUTH_KEY)},
            ): _PASSWORD,
        }
    )


class DecentConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a DE1 running the Advanced REST API plugin."""

    VERSION = 1

    async def _validate(self, data: Mapping[str, Any]) -> str | None:
        """Return an error key, or None when the tablet answers."""
        client = DecentClient(
            async_get_clientsession(self.hass),
            data[CONF_HOST],
            data[CONF_PORT],
            data.get(CONF_AUTH_KEY),
        )
        try:
            await client.get_status()
        except DecentAuthError:
            return "invalid_auth"
        except DecentError as err:
            LOGGER.debug("Cannot connect to %s: %s", data[CONF_HOST], err)
            return "cannot_connect"
        except Exception:
            LOGGER.exception("Unexpected error validating the DE1")
            return "unknown"
        return None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the tablet's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_HOST] = user_input[CONF_HOST].strip()
            self._async_abort_entries_match(
                {CONF_HOST: user_input[CONF_HOST], CONF_PORT: user_input[CONF_PORT]}
            )
            if not (error := await self._validate(user_input)):
                return self.async_create_entry(title=DEFAULT_NAME, data=user_input)
            errors["base"] = error
        return self.async_show_form(
            step_id="user",
            data_schema=_connection_schema(user_input or {}),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address, port or key."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_HOST] = user_input[CONF_HOST].strip()
            if not (error := await self._validate(user_input)):
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_connection_schema(user_input or entry.data),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The tablet rejected the key."""
        return await self.async_step_reauth_confirm()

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

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> DecentOptionsFlow:
        """Return the options flow."""
        return DecentOptionsFlow()


class DecentOptionsFlow(OptionsFlow):
    """Polling intervals."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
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
                            min=10, max=600, step=5, unit_of_measurement="s",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_IDLE_INTERVAL,
                        default=options.get(CONF_IDLE_INTERVAL, DEFAULT_IDLE_INTERVAL),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=5, max=300, step=5, unit_of_measurement="s",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
        )
