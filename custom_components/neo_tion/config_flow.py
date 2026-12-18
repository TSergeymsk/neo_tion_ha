"""Config flow and options flow for neo_tion."""
from __future__ import annotations

import logging
from typing import Any

import requests
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from tion import TionApi

from .const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
)
from .probe import probe_cloud_auth

_LOGGER = logging.getLogger(__name__)


class _InvalidAuth(Exception):
    """Cloud rejected the credentials."""


class _CannotConnect(Exception):
    """Cloud unreachable or returned an HTTP/network error."""


class _NoDevicesFound(Exception):
    """Account contains no devices."""


# Shared schema fragments.
_EMAIL_VALIDATOR = vol.All(
    str,
    vol.Match(
        r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        msg="Please enter a valid email address",
    ),
)

# 0 is allowed (disables polling); otherwise enforce MIN_SCAN_INTERVAL.
_SCAN_INTERVAL_VALIDATOR = vol.All(
    vol.Coerce(int),
    vol.Any(vol.Range(min=MIN_SCAN_INTERVAL), vol.In([0])),
)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): _EMAIL_VALIDATOR,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(
            CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
        ): _SCAN_INTERVAL_VALIDATOR,
    }
)


async def _validate_credentials(hass, email: str, password: str) -> None:
    """Validate credentials against the Tion cloud.

    Raises `_InvalidAuth`, `_CannotConnect`, or `_NoDevicesFound`.
    """

    def _sync() -> None:
        try:
            api = TionApi(
                email,
                password,
                auth_fname=None,
                min_update_interval_sec=10,
            )
        except requests.exceptions.HTTPError as err:
            status = getattr(
                getattr(err, "response", None), "status_code", None
            )
            if status in (401, 403):
                raise _InvalidAuth(str(err)) from err
            raise _CannotConnect(str(err)) from err
        except requests.exceptions.RequestException as err:
            raise _CannotConnect(str(err)) from err
        except Exception as err:  # noqa: BLE001
            raise _CannotConnect(str(err)) from err

        try:
            ok = api.get_data(force=True)
        except requests.exceptions.HTTPError as err:
            status = getattr(
                getattr(err, "response", None), "status_code", None
            )
            if status in (401, 403):
                raise _InvalidAuth(str(err)) from err
            if status == 429:
                raise _CannotConnect(
                    "Cloud rate-limited the request — try again later"
                ) from err
            raise _CannotConnect(str(err)) from err
        except requests.exceptions.RequestException as err:
            raise _CannotConnect(str(err)) from err

        if not ok:
            probe = probe_cloud_auth()
            _LOGGER.warning(
                "Credential validation failed; probe=%s detail=%r",
                probe.status,
                probe.detail,
            )
            if probe.status == "auth":
                raise _InvalidAuth(
                    f"Cloud rejected credentials ({probe.detail})"
                )
            if probe.status == "rate_limited":
                raise _CannotConnect(
                    "Cloud rate-limited the request — try again later"
                )
            raise _CannotConnect(
                f"Failed to fetch data from cloud ({probe.detail})"
            )

        if not api.get_devices():
            raise _NoDevicesFound()

    try:
        await hass.async_add_executor_job(_sync)
    except (_InvalidAuth, _CannotConnect, _NoDevicesFound):
        raise
    except Exception as err:  # noqa: BLE001
        _LOGGER.exception(
            "Unexpected error during credential validation: %s", err
        )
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

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> FlowResult:
        """Triggered by ConfigEntryAuthFailed or entry.async_start_reauth."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        entry = self.config_entry

        if user_input is not None:
            email = entry.data[CONF_EMAIL]
            password = user_input[CONF_PASSWORD]

            try:
                await _validate_credentials(self.hass, email, password)
            except _InvalidAuth:
                errors["base"] = "invalid_auth"
            except _CannotConnect:
                errors["base"] = "cannot_connect"
            except _NoDevicesFound:
                errors["base"] = "no_devices"
            except Exception:  # pragma: no cover
                _LOGGER.exception("Unexpected error during re-auth")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data={**entry.data, CONF_PASSWORD: password},
                    reason="reauth_successful",
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            description_placeholders={"email": entry.data[CONF_EMAIL]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return NeoTionOptionsFlow()


class NeoTionOptionsFlow(config_entries.OptionsFlow):
    """Adjust polling interval without reloading the entry."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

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
                ): _SCAN_INTERVAL_VALIDATOR,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)