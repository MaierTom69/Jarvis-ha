import json
from homeassistant import config_entries
from homeassistant.components import conversation
from homeassistant.core import Context
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar, device_registry as dr
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

URL = "http://local-jarvis:8099"

async def test_user_flow(hass, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/conversation/ping", json={"ok": True})
    r = await hass.config_entries.flow.async_init("jarvis", context={"source": config_entries.SOURCE_USER})
    assert r["type"] is FlowResultType.FORM
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"url": URL, "token": "abc"})
    assert r["type"] is FlowResultType.CREATE_ENTRY, r
    assert r["data"] == {"url": URL, "token": "abc"}

async def test_user_flow_bad_token(hass, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/conversation/ping", status=401)
    r = await hass.config_entries.flow.async_init("jarvis", context={"source": config_entries.SOURCE_USER})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"url": URL, "token": "x"})
    assert r["type"] is FlowResultType.FORM and r["errors"] == {"base": "invalid_auth"}

async def test_hassio_discovery(hass, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/conversation/ping", json={"ok": True})
    info = HassioServiceInfo(config={"host": "local-jarvis", "port": 8099, "token": "tok"}, name="Jarvis", slug="local_jarvis", uuid="1")
    r = await hass.config_entries.flow.async_init("jarvis", context={"source": config_entries.SOURCE_HASSIO}, data=info)
    assert r["type"] is FlowResultType.FORM and r["step_id"] == "hassio_confirm"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["type"] is FlowResultType.CREATE_ENTRY and r["data"]["token"] == "tok"

async def test_conversation(hass, aioclient_mock):
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})
    entry = MockConfigEntry(domain="jarvis", data={"url": URL, "token": "tok"}, unique_id="jarvis")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ents = [s.entity_id for s in hass.states.async_all("conversation") if "jarvis" in s.entity_id]
    assert ents, hass.states.async_entity_ids()
    area = ar.async_get(hass).async_create("Küche")
    dev = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={("test", "sat")}, name="Sat")
    dr.async_get(hass).async_update_device(dev.id, area_id=area.id)
    aioclient_mock.post(f"{URL}/api/conversation", json={"reply": "Küchenlicht ist an.", "continue_conversation": False})
    res = await conversation.async_converse(hass, "Licht an", None, Context(user_id="u1"), language="de", agent_id=ents[0], device_id=dev.id)
    assert res.response.speech["plain"]["speech"] == "Küchenlicht ist an."
    assert res.conversation_id
    method, url, body, headers = aioclient_mock.mock_calls[-1]
    assert headers["Authorization"] == "Bearer tok"
    assert body["area"] == "Küche" and body["text"] == "Licht an", body
    assert body["user_id"] == "u1", body
    # Add-on nicht erreichbar
    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{URL}/api/conversation", status=500)
    res = await conversation.async_converse(hass, "Hallo", None, Context(), language="de", agent_id=ents[0])
    assert "nicht" in res.response.speech["plain"]["speech"]
    assert await hass.config_entries.async_unload(entry.entry_id)
