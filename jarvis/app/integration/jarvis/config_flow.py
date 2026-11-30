"""Einrichtung der Jarvis-Integration (automatisch über das Add-on oder von Hand)."""
from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .const import CONF_TOKEN, CONF_URL, DEFAULT_URL, DOMAIN


async def _check(hass, url: str, token: str) -> str | None:
    session = async_get_clientsession(hass)
    try:
        async with session.get(f"{url.rstrip('/')}/api/conversation/ping",
                               headers={"Authorization": f"Bearer {token}"},
                               timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status == 401:
                return "invalid_auth"
            if resp.status != 200:
                return "cannot_connect"
    except (aiohttp.ClientError, TimeoutError):
        return "cannot_connect"
    return None


class JarvisConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._discovery: dict[str, Any] | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            err = await _check(self.hass, user_input[CONF_URL], user_input[CONF_TOKEN])
            if err:
                errors["base"] = err
            else:
                return self.async_create_entry(title="Jarvis", data=user_input)
        schema = vol.Schema({
            vol.Required(CONF_URL, default=DEFAULT_URL): str,
            vol.Required(CONF_TOKEN): str,
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_hassio(self, discovery_info: HassioServiceInfo) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        cfg = discovery_info.config
        url = f"http://{cfg['host']}:{cfg['port']}"
        self._abort_if_unique_id_configured(updates={CONF_URL: url, CONF_TOKEN: cfg["token"]})
        self._discovery = {CONF_URL: url, CONF_TOKEN: cfg["token"]}
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._discovery is not None
        if user_input is not None:
            err = await _check(self.hass, self._discovery[CONF_URL], self._discovery[CONF_TOKEN])
            if err:
                return self.async_abort(reason=err)
            return self.async_create_entry(title="Jarvis", data=self._discovery)
        return self.async_show_form(step_id="hassio_confirm")
