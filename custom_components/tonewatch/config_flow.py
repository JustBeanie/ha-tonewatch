"""Config flow for ToneWatch API connections."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    API_VALIDATION_PATH,
    CONF_API_TOKEN,
    CONF_HOST,
    CONF_INCLUDE_INCIDENT_ADDRESS,
    CONF_INSTANCE_ID,
    CONF_PORT,
    CONF_SSL,
    CONF_VERIFY_SSL,
    DEFAULT_PORT,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
)
from .urls import api_origin

# Steps whose form lets the user choose an encrypted connection.
_TRANSPORT_STEPS = {"user", "reconfigure", "zeroconf_confirm"}


def _discovery_value(info: object, key: str, default: object = None) -> object:
    """Read a value from a HA discovery mapping or object."""
    if isinstance(info, Mapping):
        return info.get(key, default)
    return getattr(info, key, default)


def _properties(info: object) -> Mapping[object, object]:
    """Return zeroconf TXT properties from discovery information."""
    value = _discovery_value(info, "properties", {})
    return value if isinstance(value, Mapping) else {}


def _property(properties: Mapping[object, object], key: str) -> str | None:
    """Read a zeroconf property with bytes and string key/value support."""
    for raw_key, raw_value in properties.items():
        normalized_key = (
            raw_key.decode(errors="replace") if isinstance(raw_key, bytes) else str(raw_key)
        )
        if normalized_key != key:
            continue
        return (
            raw_value.decode(errors="replace") if isinstance(raw_value, bytes) else str(raw_value)
        )
    return None


def _with_transport_defaults(data: Mapping[str, object]) -> dict[str, object]:
    """Return entry data that always says whether to use and verify TLS."""
    return {CONF_SSL: DEFAULT_SSL, CONF_VERIFY_SSL: DEFAULT_VERIFY_SSL, **data}


class ToneWatchConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle manual and discovered ToneWatch connections."""

    # Version 2 added the ssl and verify_ssl connection settings.
    VERSION = 2

    def __init__(self) -> None:
        self._discovered: dict[str, object] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry[Any]) -> ToneWatchOptionsFlow:
        """Return the options flow."""
        return ToneWatchOptionsFlow()

    async def _validate(self, data: Mapping[str, object]) -> str | None:
        """Validate credentials against an authenticated ToneWatch endpoint."""
        host = str(data[CONF_HOST])
        port = int(str(data[CONF_PORT]))
        token = str(data[CONF_API_TOKEN])
        ssl = bool(data.get(CONF_SSL, DEFAULT_SSL))
        verify_ssl = bool(data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL))
        url = f"{api_origin(host, port, ssl=ssl)}{API_VALIDATION_PATH}"
        session = async_get_clientsession(self.hass, verify_ssl=verify_ssl)
        try:
            async with session.get(
                url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if response.status in (401, 403):
                    return "invalid_auth"
                if response.status >= 400:
                    return "cannot_connect"
        except (aiohttp.ClientError, OSError, RuntimeError, TimeoutError):
            return "cannot_connect"
        return None

    def _duplicate(self, data: Mapping[str, object]) -> bool:
        """Detect a configured instance by stable id, with host/port discovery fallback."""
        instance_id = data.get(CONF_INSTANCE_ID)
        for entry in self._async_current_entries():
            if instance_id and entry.data.get(CONF_INSTANCE_ID) == instance_id:
                return True
            if (
                not instance_id
                and entry.data.get(CONF_HOST) == data.get(CONF_HOST)
                and entry.data.get(CONF_PORT) == data.get(CONF_PORT)
            ):
                return True
        return False

    async def async_step_user(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Handle manual setup."""
        if user_input is not None:
            user_input[CONF_HOST] = str(user_input[CONF_HOST]).strip()
            error = await self._validate(user_input)
            if error:
                return self._form("user", user_input, error)
            if self._duplicate(user_input):
                return self.async_abort(reason="already_configured")
            return self.async_create_entry(
                title=str(user_input[CONF_HOST]), data=_with_transport_defaults(user_input)
            )
        return self._form("user")

    async def async_step_zeroconf(self, discovery_info: object) -> ConfigFlowResult:
        """Handle zeroconf discovery and present a token confirmation form."""
        properties = _properties(discovery_info)
        instance_id = _property(properties, CONF_INSTANCE_ID)
        host = str(_discovery_value(discovery_info, "host", ""))
        port = int(str(_discovery_value(discovery_info, "port", DEFAULT_PORT)))
        self._discovered = {CONF_HOST: host, CONF_PORT: port}
        if instance_id:
            self._discovered[CONF_INSTANCE_ID] = instance_id
            await self.async_set_unique_id(instance_id)
            # The instance id is announced in clear on the LAN, so any host can claim it.
            # A known instance is never moved to the announced address, which would send
            # its API token there; the user can move it with Reconfigure.
            self._abort_if_unique_id_configured()
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Confirm a zeroconf connection and collect its API token."""
        if user_input is not None:
            data = {**self._discovered, **user_input}
            error = await self._validate(data)
            if error:
                return self._form("zeroconf_confirm", user_input, error)
            if self._duplicate(data):
                return self.async_abort(reason="already_configured")
            return self.async_create_entry(
                title=str(data[CONF_HOST]), data=_with_transport_defaults(data)
            )
        return self._form("zeroconf_confirm")

    async def async_step_hassio(self, discovery_info: object) -> ConfigFlowResult:
        """Handle Supervisor discovery and present a token confirmation form."""
        config = _discovery_value(discovery_info, "config", discovery_info)
        if not isinstance(config, Mapping):
            config = {}
        self._discovered = {
            CONF_HOST: str(config.get(CONF_HOST, "tonewatch")),
            CONF_PORT: int(str(config.get(CONF_PORT, DEFAULT_PORT))),
        }
        instance_id = config.get(CONF_INSTANCE_ID)
        # Supervisor discovery comes from Home Assistant itself, not the LAN, so a known
        # add-on may follow its new internal address.
        if instance_id:
            self._discovered[CONF_INSTANCE_ID] = str(instance_id)
            await self.async_set_unique_id(str(instance_id))
            self._abort_if_unique_id_configured(
                updates={
                    CONF_HOST: self._discovered[CONF_HOST],
                    CONF_PORT: self._discovered[CONF_PORT],
                }
            )
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Confirm a Supervisor connection and collect its API token."""
        if user_input is not None:
            data = {**self._discovered, **user_input}
            error = await self._validate(data)
            if error:
                return self._form("hassio_confirm", user_input, error)
            if self._duplicate(data):
                return self.async_abort(reason="already_configured")
            return self.async_create_entry(
                title="ToneWatch add-on", data=_with_transport_defaults(data)
            )
        return self._form("hassio_confirm")

    async def async_step_reauth(self, entry_data: Mapping[str, object]) -> ConfigFlowResult:
        """Start reauthentication for an existing entry."""
        self._discovered = dict(entry_data)
        return await self.async_step_reauth_confirm()

    async def async_step_reconfigure(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Let the user update the host, port, or API token."""
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            if not user_input.get(CONF_API_TOKEN):
                user_input.pop(CONF_API_TOKEN, None)
            data = _with_transport_defaults({**entry.data, **user_input})
            error = await self._validate(data)
            if error:
                return self._form("reconfigure", user_input, error)
            return self.async_update_reload_and_abort(entry, data=data)
        return self._form("reconfigure", dict(entry.data))

    async def async_step_reauth_confirm(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Validate and save a replacement API token."""
        if user_input is not None:
            entry = self._get_reauth_entry()
            data = {**entry.data, CONF_API_TOKEN: user_input[CONF_API_TOKEN]}
            error = await self._validate(data)
            if error:
                return self._form("reauth_confirm", user_input, error)
            # Reloading restarts the push connection, which stops retrying once the
            # token is rejected.
            return self.async_update_reload_and_abort(entry, data=data)
        return self._form("reauth_confirm")

    def _form(
        self,
        step_id: str,
        user_input: dict[str, object] | None = None,
        error: str | None = None,
    ) -> ConfigFlowResult:
        """Return a token-safe config form."""
        token_key = (
            vol.Optional(CONF_API_TOKEN)
            if step_id == "reconfigure"
            else vol.Required(CONF_API_TOKEN)
        )
        values = user_input or {}
        fields: dict[object, object] = {token_key: str}
        if step_id in {"user", "reconfigure"}:
            fields = {
                vol.Required(CONF_HOST, default=values.get(CONF_HOST, "")): str,
                vol.Required(CONF_PORT, default=values.get(CONF_PORT, DEFAULT_PORT)): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                **fields,
            }
        if step_id in _TRANSPORT_STEPS:
            fields[vol.Required(CONF_SSL, default=values.get(CONF_SSL, DEFAULT_SSL))] = bool
            fields[
                vol.Required(
                    CONF_VERIFY_SSL, default=values.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL)
                )
            ] = bool
        schema = vol.Schema(fields)
        return self.async_show_form(
            step_id=step_id,
            # HA 2026.9+ types this as probatio.Schema; at runtime HA aliases voluptuous
            # to probatio, so vol.Schema works on every supported version.
            data_schema=schema,  # type: ignore[arg-type]
            errors={"base": error} if error else None,
        )


class ToneWatchOptionsFlow(config_entries.OptionsFlow):
    """Choose what ToneWatch data Home Assistant publishes."""

    async def async_step_init(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Show and save the privacy options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = bool(self.config_entry.options.get(CONF_INCLUDE_INCIDENT_ADDRESS, False))
        # HA types this as probatio.Schema and aliases voluptuous to probatio at runtime;
        # Any keeps one definition valid on every supported version.
        schema: Any = vol.Schema(
            {vol.Required(CONF_INCLUDE_INCIDENT_ADDRESS, default=current): bool}
        )
        return self.async_show_form(step_id="init", data_schema=schema)
