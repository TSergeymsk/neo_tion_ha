"""Config flow and options flow for neo_tion."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from tion import TionApi, TionException

from .const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class _InvalidAuth(Exception):
    """Cloud rejected the credentials."""


class _CannotConnect(Exception):
    """Cloud unreachable or returned an HTTP/network error."""


class _NoDevicesFound(Exception):
    """Account contains no devices."""


STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(
            CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
        ): vol.All(int, vol.Range(min=0)),
    }
)


async def _validate_credentials(hass, email: str, password: str) -> None:
    """Validate credentials against the Tion cloud."""

    def _sync() -> None:
        try:
            api = TionApi(
                email,
                password,
                auth_fname=None,
                min_update_interval_sec=10,
            )
        except TionException as err:
            raise _InvalidAuth(str(err)) from err

        if not api.get_data(force=True):
            raise _CannotConnect("Failed to fetch data from cloud")

        if not api.get_devices():
            raise _NoDevicesFound()

    try:
        await hass.async_add_executor_job(_sync)
    except (_InvalidAuth, _CannotConnect, _NoDevicesFound):
        raise
    except Exception as err:
        _LOGGER.exception("Unexpected error during credential validation: %s", err)
        raise _CannotConnect(str(err)) from err


class NeoTionConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for neo_tion."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_EMAIL].lower())
            self._abort_if_unique_id_configured()

            try:
                await _validate_credentials(
                    self.hass,
                    user_input[CONF_EMAIL],
                    user_input[CONF_PASSWORD],
                )
            except _InvalidAuth:
                errors["base"] = "invalid_auth"
            except _CannotConnect:
                errors["base"] = "cannot_connect"
            except _NoDevicesFound:
                errors["base"] = "no_devices"
            except Exception:  # pragma: no cover
                _LOGGER.exception("Unexpected error in config flow")
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(
                    title=user_input[CONF_EMAIL],
                    data={
                        CONF_EMAIL: user_input[CONF_EMAIL],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        CONF_SCAN_INTERVAL: user_input[CONF_SCAN_INTERVAL],
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Create the options flow."""
        return NeoTionOptionsFlow()


class NeoTionOptionsFlow(config_entries.OptionsFlow):
    """Adjust polling interval without reloading the entry."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        # Show the currently-effective value:
        # options override data override default.
        current = self.config_entry.options.get(
            CONF_SCAN_INTERVAL,
            self.config_entry.data.get(
                CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
            ),
        )
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_SCAN_INTERVAL, default=current
                ): vol.All(int, vol.Range(min=0)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)