"""Verbindung zu Home Assistant über die WebSocket- und REST-API."""
import asyncio
import json
import logging

import aiohttp

log = logging.getLogger("jarvis.ha")

# Änderungen an Registry und Freigaben: Jarvis lädt dann Räume, Zuordnungen und Freigaben neu
REGISTRY_EVENTS = ("entity_registry_updated", "device_registry_updated", "area_registry_updated")
RELOAD_DELAY = 3          # Sekunden sammeln, bevor neu geladen wird
EXPOSED_REFRESH = 600     # Freigaben ohne Registry-Eintrag lösen kein Ereignis aus: alle 10 min prüfen


class HAClient:
    def __init__(self, base_url: str, token: str, session: aiohttp.ClientSession):
        base = base_url.rstrip("/")
        self.rest_url = base + "/api"
        ws_base = base.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        # Supervisor-Proxy: /core/websocket, direkter Zugriff auf HA: /api/websocket
        self.ws_url = ws_base + ("/websocket" if base.endswith("/core") else "/api/websocket")
        self.token = token
        self.session = session
        self.states: dict[str, dict] = {}
        self.areas: dict[str, str] = {}
        self.entity_area: dict[str, str] = {}
        self.entity_platform: dict[str, str] = {}
        self.exposed: set[str] | None = None
        self._exposed_loaded = False
        self.time_zone: str | None = None
        self.connected = asyncio.Event()
        self._listeners: list = []
        self._ws = None
        self._id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._event_queues: dict[int, asyncio.Queue] = {}
        self._reload_task: asyncio.Task | None = None
        self.on_reload = None  # optionaler Rückruf nach dem Nachladen

    # ---------- Lebenszyklus ----------
    async def run(self):
        delay = 2
        while True:
            try:
                await self._connect()
                delay = 2
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                log.warning("HA-Verbindung getrennt: %s", err)
            self.connected.clear()
            self._fail_pending()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def _connect(self):
        async with self.session.ws_connect(self.ws_url, heartbeat=30, max_msg_size=0) as ws:
            first = await ws.receive_json()
            if first.get("type") != "auth_required":
                raise RuntimeError(f"Unerwartete Antwort: {first}")
            await ws.send_json({"type": "auth", "access_token": self.token})
            auth = await ws.receive_json()
            if auth.get("type") != "auth_ok":
                raise RuntimeError("Anmeldung bei Home Assistant fehlgeschlagen")
            self._ws = ws
            reader = asyncio.create_task(self._reader(ws))
            try:
                await self._load_all()
                await self.command({"type": "subscribe_events", "event_type": "state_changed"})
                for ev in REGISTRY_EVENTS:
                    await self.command({"type": "subscribe_events", "event_type": ev})
                refresher = asyncio.create_task(self._refresh_loop())
                self.connected.set()
                log.info("Mit Home Assistant verbunden (%d Entitäten)", len(self.states))
                self._notify("*")
                try:
                    await reader
                finally:
                    refresher.cancel()
            finally:
                reader.cancel()
                self._ws = None

    async def _reader(self, ws):
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
                continue
            data = json.loads(msg.data)
            for item in data if isinstance(data, list) else [data]:
                self._handle(item)

    def _handle(self, item: dict):
        kind = item.get("type")
        if kind == "result":
            fut = self._pending.pop(item.get("id"), None)
            if fut and not fut.done():
                if item.get("success"):
                    fut.set_result(item.get("result"))
                else:
                    fut.set_exception(RuntimeError((item.get("error") or {}).get("message", "Fehler")))
        elif kind == "event" and item.get("id") in self._event_queues:
            self._event_queues[item["id"]].put_nowait(item.get("event", {}))
        elif kind == "event":
            ev = item.get("event", {})
            if ev.get("event_type") == "state_changed":
                d = ev.get("data", {})
                eid = d.get("entity_id")
                new = d.get("new_state")
                if new is None:
                    self.states.pop(eid, None)
                else:
                    self.states[eid] = new
                self._notify(eid)
            elif ev.get("event_type") in REGISTRY_EVENTS:
                self.schedule_reload()

    def schedule_reload(self, delay: float = RELOAD_DELAY):
        """Sammelt Registry-Ereignisse kurz und lädt dann einmal neu."""
        if self._reload_task is None or self._reload_task.done():
            self._reload_task = asyncio.create_task(self._reload(delay))

    async def _reload(self, delay: float):
        await asyncio.sleep(delay)
        try:
            before = set(self.exposed or ())
            await self._load_registries()
            after = set(self.exposed or ())
            if before != after:
                log.info("Freigaben neu geladen: %d freigegeben (+%d, -%d)", len(after),
                         len(after - before), len(before - after))
            self._notify("*")
            if self.on_reload:
                self.on_reload()
        except Exception as err:  # noqa: BLE001
            log.warning("Registry nicht neu ladbar: %s", err)

    async def _refresh_loop(self):
        while True:
            await asyncio.sleep(EXPOSED_REFRESH)
            self.schedule_reload(0)

    def _fail_pending(self):
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RuntimeError("Verbindung zu Home Assistant verloren"))
        self._pending.clear()
        for q in self._event_queues.values():
            q.put_nowait({"type": "error", "data": {"message": "Verbindung zu Home Assistant verloren"}})

    async def _load_all(self):
        try:
            cfg = await self.command({"type": "get_config"})
            self.time_zone = cfg.get("time_zone")
        except Exception:  # noqa: BLE001
            pass
        states = await self.command({"type": "get_states"})
        self.states = {s["entity_id"]: s for s in states}
        await self._load_registries()

    async def _load_registries(self):
        areas = await self.command({"type": "config/area_registry/list"})
        self.areas = {a["area_id"]: a["name"] for a in areas}
        devices = await self.command({"type": "config/device_registry/list"})
        dev_area = {d["id"]: d.get("area_id") for d in devices}
        entities = await self.command({"type": "config/entity_registry/list"})
        mapping = {}
        self.entity_platform = {e["entity_id"]: e.get("platform") for e in entities}
        for e in entities:
            area = e.get("area_id") or dev_area.get(e.get("device_id"))
            if area:
                mapping[e["entity_id"]] = area
        self.entity_area = mapping
        try:
            res = await self.command({"type": "homeassistant/expose_entity/list"})
            exposed = res.get("exposed_entities", {})
            self.exposed = {eid for eid, v in exposed.items() if v.get("conversation")}
        except Exception as err:  # noqa: BLE001
            if self._exposed_loaded:
                log.warning("Freigaben nicht neu ladbar (%s), behalte die bisherigen", err)
                return
            log.info("Freigegebene Entitäten nicht lesbar (%s), nutze alle", err)
            self.exposed = None
            return
        self._exposed_loaded = True

    # ---------- Befehle ----------
    async def command(self, payload: dict, timeout: float = 20):
        if self._ws is None:
            raise RuntimeError("Nicht mit Home Assistant verbunden")
        self._id += 1
        msg_id = self._id
        fut = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = fut
        await self._ws.send_json({**payload, "id": msg_id})
        return await asyncio.wait_for(fut, timeout)

    async def run_pipeline(self, payload: dict) -> tuple[int, asyncio.Queue]:
        """Startet assist_pipeline/run und liefert die Ereignisse über eine Queue."""
        if self._ws is None:
            raise RuntimeError("Nicht mit Home Assistant verbunden")
        self._id += 1
        msg_id = self._id
        queue: asyncio.Queue = asyncio.Queue()
        self._event_queues[msg_id] = queue
        fut = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = fut
        await self._ws.send_json({**payload, "type": "assist_pipeline/run", "id": msg_id})
        try:
            await asyncio.wait_for(fut, 20)
        except Exception:
            self._event_queues.pop(msg_id, None)
            raise
        return msg_id, queue

    def end_pipeline(self, msg_id: int):
        self._event_queues.pop(msg_id, None)

    async def send_audio(self, handler_id: int, chunk: bytes):
        if self._ws is None:
            raise RuntimeError("Nicht mit Home Assistant verbunden")
        await self._ws.send_bytes(bytes([handler_id]) + chunk)

    async def fetch(self, path: str) -> tuple[bytes, str]:
        """Lädt eine Datei von Home Assistant (z. B. TTS-Audio unter /api/tts_proxy/...)."""
        base = self.rest_url[: -len("/api")]
        headers = {"Authorization": f"Bearer {self.token}"}
        async with self.session.get(base + path, headers=headers, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            resp.raise_for_status()
            return await resp.read(), resp.headers.get("Content-Type", "audio/mpeg")

    async def call_service(self, domain: str, service: str, entity_id: str | None = None, data: dict | None = None,
                           return_response: bool = False, timeout: float = 20):
        payload = {"type": "call_service", "domain": domain, "service": service, "service_data": data or {}}
        if entity_id:
            payload["target"] = {"entity_id": entity_id}
        if return_response:
            payload["return_response"] = True
            res = await self.command(payload, timeout)
            return (res or {}).get("response") or {}
        return await self.command(payload, timeout)

    async def services(self) -> dict:
        """Alle Dienste (zwischengespeichert für 10 Minuten)."""
        import time
        cache = getattr(self, "_services", None)
        if cache and time.time() - cache[0] < 600:
            return cache[1]
        res = await self.command({"type": "get_services"})
        self._services = (time.time(), res or {})
        return self._services[1]

    async def history(self, entity_id: str, hours: float) -> list[dict]:
        """Zustandsverlauf einer Entität: Liste von {state, last_changed}."""
        from datetime import timedelta
        start = self.now() - timedelta(hours=hours)
        hist = await self.rest_get(f"/history/period/{start.isoformat()}",
                                   {"filter_entity_id": entity_id, "minimal_response": "", "no_attributes": ""})
        return hist[0] if hist else []

    async def camera_image(self, entity_id: str) -> bytes:
        data, _ = await self.fetch(f"/api/camera_proxy/{entity_id}")
        return data

    async def rest_get(self, path: str, params: dict | None = None):
        headers = {"Authorization": f"Bearer {self.token}"}
        async with self.session.get(self.rest_url + path, headers=headers, params=params,
                                    timeout=aiohttp.ClientTimeout(total=20)) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def rest_post(self, path: str, body: dict):
        headers = {"Authorization": f"Bearer {self.token}"}
        async with self.session.post(self.rest_url + path, headers=headers, json=body,
                                     timeout=aiohttp.ClientTimeout(total=30)) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"HTTP {resp.status}: {(await resp.text())[:200]}")
            return await resp.json(content_type=None)

    def now(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        try:
            return datetime.now(ZoneInfo(self.time_zone)) if self.time_zone else datetime.now().astimezone()
        except Exception:  # noqa: BLE001
            return datetime.now().astimezone()

    # ---------- Hilfen ----------
    def on_change(self, callback):
        self._listeners.append(callback)

    def _notify(self, entity_id: str):
        for cb in self._listeners:
            try:
                cb(entity_id)
            except Exception:  # noqa: BLE001
                log.exception("Listener-Fehler")

    def name(self, entity_id: str) -> str:
        st = self.states.get(entity_id) or {}
        return (st.get("attributes") or {}).get("friendly_name") or entity_id

    def area_name(self, entity_id: str) -> str | None:
        area = self.entity_area.get(entity_id)
        return self.areas.get(area) if area else None

    def is_visible(self, entity_id: str, respect_exposed: bool) -> bool:
        if entity_id not in self.states:
            return False
        if respect_exposed and self.exposed is not None:
            return entity_id in self.exposed
        return True
