"""Jarvis als Sprachassistent: leitet Gespräche an das Jarvis-Add-on weiter."""
from __future__ import annotations

import logging

import aiohttp

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_TOKEN, CONF_URL, DOMAIN, TIMEOUT

LOCAL_AGENT = "conversation.home_assistant"

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([JarvisConversationEntity(entry)])


class JarvisConversationEntity(conversation.ConversationEntity):
    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, entry: ConfigEntry) -> None:
        self.entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = {"identifiers": {(DOMAIN, entry.entry_id)}, "name": "Jarvis",
                                  "manufacturer": "Jarvis Add-on", "entry_type": dr.DeviceEntryType.SERVICE}

    @property
    def supported_languages(self):
        return MATCH_ALL

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        conversation.async_set_agent(self.hass, self.entry, self)

    async def async_will_remove_from_hass(self) -> None:
        conversation.async_unset_agent(self.hass, self.entry)
        await super().async_will_remove_from_hass()

    def _area_for(self, user_input: conversation.ConversationInput) -> str | None:
        """Raum des Geräts, über das gesprochen wird (für 'Mach das Licht an')."""
        device_id = user_input.device_id
        if not device_id and user_input.satellite_id:
            ent = er.async_get(self.hass).async_get(user_input.satellite_id)
            device_id = ent.device_id if ent else None
            if ent and ent.area_id:
                area = ar.async_get(self.hass).async_get_area(ent.area_id)
                return area.name if area else None
        if not device_id:
            return None
        dev = dr.async_get(self.hass).async_get(device_id)
        if dev and dev.area_id:
            area = ar.async_get(self.hass).async_get_area(dev.area_id)
            return area.name if area else None
        return None

    async def _local(self, user_input: conversation.ConversationInput) -> conversation.ConversationResult | None:
        """Ausfallsicherheit: Ist die App weg, versteht der eingebaute Agent wenigstens Grundbefehle."""
        try:
            result = await conversation.async_converse(
                self.hass, user_input.text, None, user_input.context, user_input.language,
                agent_id=LOCAL_AGENT, device_id=user_input.device_id)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Lokaler Agent fehlgeschlagen: %s", err)
            return None
        if result.response.response_type == intent.IntentResponseType.ERROR:
            return None
        return result

    async def _async_handle_message(self, user_input: conversation.ConversationInput,
                                    chat_log: conversation.ChatLog) -> conversation.ConversationResult:
        payload = {
            "text": user_input.text,
            "conversation_id": chat_log.conversation_id,
            "language": user_input.language,
            "device_id": user_input.device_id,
            "satellite_id": user_input.satellite_id,
            "user_id": user_input.context.user_id if user_input.context else None,
            "area": self._area_for(user_input),
        }
        session = async_get_clientsession(self.hass)
        url = self.entry.data[CONF_URL].rstrip("/") + "/api/conversation"
        try:
            async with session.post(url, json=payload, headers={"Authorization": f"Bearer {self.entry.data[CONF_TOKEN]}"},
                                    timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as resp:
                resp.raise_for_status()
                data = await resp.json()
            reply = data.get("reply") or "Erledigt."
            cont = bool(data.get("continue_conversation"))
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("Jarvis-Add-on nicht erreichbar, antworte mit dem lokalen Agenten: %s", err)
            local = await self._local(user_input)
            if local is not None:
                return local
            reply, cont = ("Ich erreiche das Jarvis-Add-on gerade nicht. Grundbefehle wie „Licht an“ "
                           "gehen trotzdem."), False

        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=user_input.agent_id, content=reply))
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_speech(reply)
        return conversation.ConversationResult(response=response, conversation_id=chat_log.conversation_id,
                                               continue_conversation=cont)
