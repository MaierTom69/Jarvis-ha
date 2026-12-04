"""Jarvis Add-on: Webserver für das HUD, Chat-API und Live-Updates."""
import asyncio
import hmac
import json
import logging
import os
import time
from pathlib import Path

import aiohttp
from aiohttp import web

import bootstrap
from brain import CONTROL_DOMAINS, Approvals, Brain
from butler import Butler
from dashboard import Dashboard
from ha import HAClient
from advisor import Advisor
from learning import Learner
from people import People
from quota import Quota
from reminders import Scheduler
from skills import Skills
from speakers import Speakers, log_wake_words
from store import Memory, Widgets
from voice import Voice, VoiceError

def _load_s6_environment():
    """s6-overlay (HA-Basis-Image) startet Programme mit bereinigter Umgebung.
    Die Container-Variablen (u. a. SUPERVISOR_TOKEN) liegen dann als Dateien hier."""
    env_dir = Path("/run/s6/container_environment")
    if not env_dir.is_dir():
        return
    for f in env_dir.iterdir():
        if f.is_file() and f.name not in os.environ:
            try:
                os.environ[f.name] = f.read_text()
            except OSError:
                pass


_load_s6_environment()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("jarvis")

STATIC = Path(__file__).parent / "static"
INGRESS_IP = "172.30.32.2"
MAX_AUDIO_BYTES = 16000 * 2 * 20  # 20 Sekunden
TOKEN = bootstrap.load_token()
LOCAL_AGENT = "conversation.home_assistant"


def load_options() -> dict:
    path = Path(os.environ.get("JARVIS_OPTIONS", "/data/options.json"))
    opts = {}
    if path.exists():
        opts = json.loads(path.read_text())
    if os.environ.get("GEMINI_API_KEY"):
        opts["gemini_api_key"] = os.environ["GEMINI_API_KEY"]
    return opts


def ha_connection() -> tuple[str, str]:
    """Im Add-on über den Supervisor, sonst über HA_URL und HA_TOKEN (Entwicklung)."""
    if os.environ.get("HA_URL") and os.environ.get("HA_TOKEN"):
        return os.environ["HA_URL"], os.environ["HA_TOKEN"]
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise SystemExit("Weder SUPERVISOR_TOKEN noch HA_URL/HA_TOKEN gesetzt")
    return "http://supervisor/core", token


@web.middleware
async def only_ingress(request, handler):
    # Die Gesprächs-Schnittstelle für die Integration ist per Schlüssel geschützt
    if request.path.startswith("/api/conversation"):
        auth = request.headers.get("Authorization", "")
        if not hmac.compare_digest(auth.encode(), f"Bearer {TOKEN}".encode()):
            raise web.HTTPUnauthorized(text="Falscher Schlüssel")
        return await handler(request)
    # Alles andere nur über Home-Assistant-Ingress (dort ist man bereits angemeldet)
    if os.environ.get("SUPERVISOR_TOKEN") and not os.environ.get("HA_URL"):
        if request.remote not in (INGRESS_IP, "127.0.0.1"):
            raise web.HTTPForbidden(text="Nur über Home Assistant erreichbar")
    resp = await handler(request)
    if isinstance(resp, web.StreamResponse) and not isinstance(resp, web.WebSocketResponse):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


class App:
    def __init__(self):
        self.opts = load_options()
        self.clients: dict[web.WebSocketResponse, str | None] = {}  # WebSocket -> Person
        self.approvals = Approvals()
        self._push_task = None
        self._locks: dict[str, asyncio.Lock] = {}

    async def startup(self, app):
        url, token = ha_connection()
        self.session = aiohttp.ClientSession()
        self.ha = HAClient(url, token, self.session)
        self.memory = Memory(bootstrap.DATA_DIR / "memory.json")
        self.widgets = Widgets(bootstrap.DATA_DIR / "widgets.json")
        self.brain = Brain(self.ha, self.approvals, self.opts, self.memory, self.widgets,
                           on_change=lambda: self._schedule_push(0.3))
        self.quota = Quota(bootstrap.DATA_DIR / "quota.json", self.opts.get("gemini_daily_limit") or 250,
                           bool(self.opts.get("simulate_quota")))
        self.brain.quota = self.quota
        self.dash = Dashboard(self.ha, self.opts, self.widgets)
        self.advisor = Advisor(self.ha, self.brain, bootstrap.DATA_DIR / "advisor.json",
                               on_change=lambda: self._schedule_push(0.3))
        self.brain.advisor = self.advisor
        self.speakers = Speakers(self.ha, self.opts)
        self.brain.speakers = self.speakers
        self.hud_speaker = (self.opts.get("hud_reply_speaker") or "").strip() or None
        self.dash.advisor = self.advisor
        self.voice = Voice(self.ha, self.opts.get("voice_pipeline", ""))
        # Etappe 5: Personen, Lernen, Zeitplan und neue Werkzeuge
        self.people = People(self.ha, self.opts)
        self.brain.people = self.people
        self.learner = Learner(bootstrap.DATA_DIR, self.memory, self.people, self.brain,
                               wishes_export=(self.opts.get("wishes_export", "/share/jarvis/wuensche.json") or "").strip() or None)
        self.brain.learner = self.learner
        self.scheduler = Scheduler(self.ha, bootstrap.DATA_DIR, self._fire, {
            "briefing": ((self.opts.get("briefing_time") or "").strip() or None, self._briefing),
            "lernen": ((self.opts.get("learning_time") or "03:30").strip() or None, self.learner.run),
        })
        self.skills = Skills(self.ha, self.brain, self.opts, self.people, self.speakers, self.scheduler, self.learner)
        self.brain.skills = self.skills
        self.butler = Butler(self.ha, self.opts, bootstrap.DATA_DIR, self.speakers, self.skills, self.people,
                             self.quota, on_change=lambda: self._schedule_push(0.3))
        self.skills.butler = self.butler
        self.ha.on_change(self._on_change)
        self.ha.on_change(self.butler.on_state)
        self.ha.on_reload = lambda: self._schedule_push(0)
        self.integration = "disabled"
        if self.opts.get("install_integration", True):
            self.integration = bootstrap.install_integration()
        self.tasks = [asyncio.create_task(self.ha.run()), asyncio.create_task(self._system_loop()),
                      asyncio.create_task(self.advisor.schedule_loop()),
                      asyncio.create_task(self.scheduler.loop()),
                      asyncio.create_task(self.butler.loop()),
                      asyncio.create_task(log_wake_words(self.ha)),
                      asyncio.create_task(bootstrap.ensure_sidebar(self.session, bool(self.opts.get("show_in_sidebar", True)))),
                      asyncio.create_task(bootstrap.announce(self.session, TOKEN, int(os.environ.get("PORT", "8099"))))]
        if not self.brain.ready:
            log.warning("Kein Gemini-API-Schlüssel konfiguriert, der Chat ist deaktiviert")
        else:
            log.info("Gemini-Modell: %s, Ausweichmodell: %s", self.brain.model, self.brain.fallback_model or "keins")
            self.tasks.append(asyncio.create_task(self.brain.log_models()))

    async def cleanup(self, app):
        for t in self.tasks:
            t.cancel()
        for ws in list(self.clients):
            await ws.close()
        await self.session.close()

    # ---------- Live-Updates ----------
    def _on_change(self, entity_id: str):
        if self.clients and self.dash.is_relevant(entity_id):
            self._schedule_push()

    def _schedule_push(self, delay: float = 0.5):
        if self._push_task is None or self._push_task.done():
            self._push_task = asyncio.create_task(self._push(delay))

    async def _push(self, delay: float):
        await asyncio.sleep(delay)
        base = await self.snapshot()
        cache: dict = {}
        for ws, person in list(self.clients.items()):
            if person not in cache:
                cache[person] = json.dumps({"type": "dashboard", "data": {**base, **self.personal(person)}},
                                           ensure_ascii=False)
            try:
                await ws.send_str(cache[person])
            except (ConnectionError, RuntimeError):
                self.clients.pop(ws, None)

    async def snapshot(self) -> dict:
        snap = await self.dash.snapshot(self.brain)
        snap["status"]["quota"] = self.quota.status()
        snap["butler"] = self.butler.describe()
        return snap

    # ---------- Personen ----------
    def hud_person(self, request) -> str | None:
        """Wer das HUD geöffnet hat: Home Assistant schickt über Ingress den angemeldeten Benutzer mit."""
        return self.people.from_user(request.headers.get("X-Remote-User-Id"))

    def personal(self, person: str | None) -> dict:
        """Was nur die jeweilige Person im HUD sieht."""
        return {
            "person": {"id": person, "name": self.people.name(person) if person else None},
            "memory": self.memory.visible(person),
            "reminders": self.scheduler.reminders.describe(person),
            "wishes": [w for w in self.learner.wishes.items if not w.get("done")][-30:],
            "learning": {"aliases": len(self.learner.aliases.for_person(person)),
                         "habits": self.learner.usage.habits(person)[:8],
                         "last_run": self.learner.last_run.get("t")},
        }

    async def _fire(self, reminder: dict):
        await self.skills.fire(reminder)
        self._schedule_push(0)

    async def _briefing(self):
        """Tägliches Morgen-Briefing (Option briefing_time) als Durchsage und/oder Push."""
        res = await self.brain.chat("Gib mir das Morgen-Briefing für heute.", session="briefing", voice=True)
        text = res.get("reply") or ""
        via = (self.opts.get("briefing_via") or "speaker").strip()
        if via in ("speaker", "both"):
            await self.speakers.announce(text, (self.opts.get("briefing_speaker") or "").strip() or None)
        if via in ("push", "both"):
            for person in self.people.persons():
                try:
                    await self.skills.notify(person, text, "Morgen-Briefing")
                except LookupError:
                    pass
        self.brain.reset("briefing")

    async def broadcast(self, msg: dict):
        data = json.dumps(msg, ensure_ascii=False)
        for ws in list(self.clients):
            try:
                await ws.send_str(data)
            except (ConnectionError, RuntimeError):
                self.clients.pop(ws, None)

    async def _system_loop(self):
        while True:
            self.dash.refresh_system()
            if self.clients:
                self._schedule_push(0)
            await asyncio.sleep(10)

    # ---------- Routen ----------
    async def index(self, request):
        return web.FileResponse(STATIC / "index.html")

    async def get_dashboard(self, request):
        return web.json_response({**await self.snapshot(), **self.personal(self.hud_person(request))})

    async def websocket(self, request):
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        person = self.hud_person(request)
        self.clients[ws] = person
        try:
            await ws.send_json({"type": "dashboard", "data": {**await self.snapshot(), **self.personal(person)}})
            async for _ in ws:
                pass
        finally:
            self.clients.pop(ws, None)
        return ws

    async def chat(self, request):
        body = await request.json()
        text = str(body.get("text", "")).strip()[:2000]
        if not text:
            raise web.HTTPBadRequest(text="Leere Nachricht")
        person = self.hud_person(request)
        return web.json_response(await self._ask(text, session=f"hud:{person}", person=person))

    async def conversation_ping(self, request):
        return web.json_response({"ok": True, "name": self.brain.name})

    async def conversation(self, request):
        """Anfragen von Sprachgeräten über die Jarvis-Integration in Home Assistant."""
        body = await request.json()
        text = str(body.get("text", "")).strip()[:2000]
        area = body.get("area") or None
        person = self.people.resolve(body.get("user_id"), body.get("device_id"), body.get("satellite_id"))
        session = "conv:" + str(body.get("conversation_id") or "default")
        source = area or "Sprachgerät"
        await self.broadcast({"type": "activity", "phase": "thinking", "source": source, "text": text})
        result = await self._ask(text, session=session, area=area, voice=True, person=person,
                                 device_id=body.get("device_id"))
        await self.broadcast({"type": "activity", "phase": "reply", "source": source, "text": text,
                              "reply": result["reply"], "approvals": result.get("approvals", [])})
        return web.json_response({"reply": result["reply"], "continue_conversation": False})

    async def _ask(self, text: str, **kw) -> dict:
        lock = self._locks.setdefault(kw.get("session", "hud"), asyncio.Lock())
        started = time.monotonic()
        try:
            return await self._ask_locked(lock, text, **kw)
        finally:
            log.info("Anfrage (%s) in %.1f s beantwortet", str(kw.get("session", "hud")).split(":")[0],
                     time.monotonic() - started)

    async def _ask_locked(self, lock, text: str, **kw) -> dict:
        device_id = kw.pop("device_id", None)
        async with lock:
            if self.brain.ready and self.quota.exhausted():
                result = await self._local(text, "Das Gemini-Kontingent ist gerade erschöpft.", device_id)
            else:
                try:
                    result = await self.brain.chat(text, **kw)
                except Exception as err:  # noqa: BLE001
                    log.warning("Gemini-Fehler: %s", err)
                    reason = self._error_text(err)
                    if getattr(err, "jarvis_actions", 0):
                        # Ein Teil ist schon ausgeführt: nicht noch einmal lokal versuchen
                        result = {"reply": reason, "approvals": [], "actions": [], "error": True}
                    else:
                        result = await self._local(text, reason, device_id)
        if result.get("actions"):
            self._schedule_push(0.8)
        if result.get("local"):
            self._schedule_push(0)
        return result

    async def _local(self, text: str, reason: str, device_id: str | None = None) -> dict:
        """Ausfallsicherheit: Ohne Gemini antwortet der eingebaute Agent von Home Assistant (Grundbefehle)."""
        payload = {"type": "conversation/process", "text": text, "language": "de", "agent_id": LOCAL_AGENT}
        if device_id:
            payload["device_id"] = device_id
        self.quota.count("local")
        try:
            res = await self.ha.command(payload, timeout=15)
            resp = (res or {}).get("response") or {}
            speech = (((resp.get("speech") or {}).get("plain") or {}).get("speech") or "").strip()
            kind = resp.get("response_type")
        except Exception as err:  # noqa: BLE001
            log.warning("Lokaler Agent nicht erreichbar: %s", err)
            speech, kind = "", "error"
        if kind in ("action_done", "query_answer") and speech:
            log.info("Lokal beantwortet (ohne Gemini): %s", text[:60])
            return {"reply": speech, "approvals": [], "actions": [{"service": "lokal"}] if kind == "action_done"
                    else [], "local": True}
        return {"reply": f"{reason} Bis dahin verstehe ich nur Grundbefehle, zum Beispiel „Licht im Wohnzimmer an“.",
                "approvals": [], "actions": [], "error": True, "local": True}

    def _error_text(self, err: Exception) -> str:
        msg = str(err)
        if "API key" in msg or "PERMISSION_DENIED" in msg or "401" in msg:
            return "Gemini lehnt den API-Schlüssel ab. Bitte prüf ihn in der Add-on-Konfiguration."
        if isinstance(err, asyncio.TimeoutError) or "504" in msg:
            return "Gemini antwortet gerade zu langsam. Versuch es bitte gleich noch einmal."
        if "503" in msg or "UNAVAILABLE" in msg or "high demand" in msg:
            return "Gemini ist gerade überlastet. Versuch es bitte gleich noch einmal."
        if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
            return "Das Gemini-Kontingent ist gerade erschöpft. Versuch es gleich noch einmal."
        if "404" in msg or "NOT_FOUND" in msg:
            return f"Das Modell {self.brain.model} gibt es so nicht. Bitte prüf den Modellnamen."
        return "Ich erreiche Gemini gerade nicht. Details stehen im Add-on-Log."

    async def voice_input(self, request):
        """Sprechen im HUD: Rohes 16-kHz-PCM rein, erkannter Text, Antwort und Audio raus."""
        pcm = await request.read()
        if len(pcm) < 3200:
            return web.json_response({"error": "Die Aufnahme war zu kurz."})
        pcm = pcm[:MAX_AUDIO_BYTES]
        try:
            text = await self.voice.transcribe(pcm)
        except (VoiceError, asyncio.TimeoutError, RuntimeError) as err:
            log.warning("HUD-Sprache: Spracherkennung fehlgeschlagen (%d Bytes): %s", len(pcm), err)
            return web.json_response({"error": f"Spracherkennung fehlgeschlagen: {err}"})
        if not text:
            log.info("HUD-Sprache: nichts erkannt (%d Bytes Audio)", len(pcm))
            return web.json_response({"error": "Ich habe nichts verstanden."})
        log.info("HUD-Sprache erkannt: %s", text[:80])
        person = self.hud_person(request)
        result = await self._ask(text, session=f"hud:{person}", voice=True, person=person)
        audio = None
        try:
            if self.hud_speaker:
                await self.speakers.announce(result["reply"], self.hud_speaker)
            else:
                audio = await self.voice.speak(result["reply"])
        except Exception as err:  # noqa: BLE001
            log.warning("Sprachausgabe fehlgeschlagen: %s", err)
        return web.json_response({**result, "text": text, "audio": f"api/audio/{audio}" if audio else None})

    async def speak(self, request):
        body = await request.json()
        try:
            audio = await self.voice.speak(str(body.get("text", ""))[:1000])
        except Exception as err:  # noqa: BLE001
            return web.json_response({"audio": None, "error": str(err)})
        return web.json_response({"audio": f"api/audio/{audio}" if audio else None})

    async def audio(self, request):
        item = self.voice.get_audio(request.match_info["audio_id"])
        if not item:
            raise web.HTTPNotFound()
        return web.Response(body=item["data"], content_type=item["type"].split(";")[0])

    async def client_log(self, request):
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        log.warning("HUD-Fehler im Browser (%s): %s | %s", str(body.get("where", "?"))[:20],
                    str(body.get("message", ""))[:800], str(body.get("ua", ""))[:120])
        return web.json_response({"ok": True})

    async def setup_info(self, request):
        return web.json_response({"token": TOKEN, "integration": self.integration,
                                  "url_hint": bootstrap.ADDON_URL["url"] or "http://<hostname>:8099"})

    async def memory_add(self, request):
        body = await request.json()
        try:
            owner = "haushalt" if body.get("household") else self.hud_person(request)
            item = self.memory.add(body.get("text", ""), source="hud", person=owner)
        except ValueError as err:
            raise web.HTTPBadRequest(text=str(err))
        self._schedule_push(0)
        return web.json_response(item)

    async def memory_delete(self, request):
        ok = self.memory.remove(request.match_info["memory_id"], self.hud_person(request) or "haushalt")
        self._schedule_push(0)
        return web.json_response({"ok": ok})

    async def widget_delete(self, request):
        ok = self.widgets.remove(request.match_info["widget_id"])
        self._schedule_push(0)
        return web.json_response({"ok": ok})

    async def advisor_run(self, request):
        asyncio.create_task(self.advisor.run(notify=False))
        return web.json_response({"ok": True})

    async def advisor_apply(self, request):
        return web.json_response(await self.advisor.apply(request.match_info["fid"]))

    async def advisor_status(self, request):
        body = await request.json()
        return web.json_response({"ok": self.advisor.set_status(request.match_info["fid"], str(body.get("status")))})

    async def chat_reset(self, request):
        self.brain.reset(f"hud:{self.hud_person(request)}")
        return web.json_response({"ok": True})

    async def reminder_delete(self, request):
        hit = self.scheduler.reminders.cancel(request.match_info["rid"], self.hud_person(request) or "haushalt")
        self._schedule_push(0)
        return web.json_response({"ok": bool(hit)})

    async def butler_rule(self, request):
        body = await request.json()
        ok = self.butler.set_rule(request.match_info["rid"], bool(body.get("enabled")))
        return web.json_response({"ok": ok})

    async def learning_run(self, request):
        return web.json_response(await self.learner.run())

    async def wish_list(self, request):
        return web.json_response({"wishes": self.learner.wishes.open_items()})

    async def wish_done(self, request):
        ok = self.learner.wishes.set_done(request.match_info["wid"])
        self._schedule_push(0)
        return web.json_response({"ok": ok})

    async def wish_delete(self, request):
        ok = self.learner.wishes.remove(request.match_info["wid"])
        self._schedule_push(0)
        return web.json_response({"ok": ok})

    async def approve(self, request):
        body = await request.json()
        item = self.approvals.pop(str(body.get("id", "")))
        if not item:
            return web.json_response({"ok": False, "message": "Die Anfrage ist abgelaufen."})
        if not body.get("ok"):
            return web.json_response({"ok": True, "message": "Abgelehnt, ich lasse es, wie es ist."})
        a = item["action"]
        try:
            await self.ha.call_service(a["domain"], a["service"], a["entity_id"], a["data"])
        except Exception as err:  # noqa: BLE001
            return web.json_response({"ok": False, "message": f"Das hat nicht geklappt: {err}"})
        self._schedule_push(0.8)
        return web.json_response({"ok": True, "message": f"Erledigt: {item['description']}."})

    async def toggle(self, request):
        """Direkter Klick im HUD. Schlösser nur mit confirm=true (Dialog im HUD)."""
        body = await request.json()
        eid = str(body.get("entity_id", ""))
        st = self.ha.states.get(eid)
        dom = eid.split(".")[0]
        if not st or dom not in CONTROL_DOMAINS:
            raise web.HTTPBadRequest(text="Diese Entität kann Jarvis nicht schalten")
        state = st.get("state")
        if dom in ("lock", "alarm_control_panel"):
            if not body.get("confirm"):
                raise web.HTTPForbidden(text="Bestätigung erforderlich")
            if dom == "lock":
                service = "unlock" if state == "locked" else "lock"
            else:
                raise web.HTTPBadRequest(text="Alarmanlage bitte über Home Assistant bedienen")
        elif dom == "cover":
            service = "close_cover" if state == "open" else "open_cover"
        elif dom in ("scene", "script"):
            service = "turn_on"
        elif dom in ("button", "input_button"):
            service = "press"
        elif dom == "climate":
            service = "turn_off" if state != "off" else "turn_on"
        else:
            await self.ha.call_service("homeassistant", "toggle", eid)
            self._schedule_push(0.8)
            return web.json_response({"ok": True})
        await self.ha.call_service(dom, service, eid)
        self._schedule_push(0.8)
        return web.json_response({"ok": True})


def main():
    a = App()
    app = web.Application(middlewares=[only_ingress], client_max_size=MAX_AUDIO_BYTES + 1024)
    app.on_startup.append(a.startup)
    app.on_cleanup.append(a.cleanup)
    app.add_routes([
        web.get("/", a.index),
        web.get("/api/dashboard", a.get_dashboard),
        web.get("/api/ws", a.websocket),
        web.post("/api/chat", a.chat),
        web.post("/api/chat/reset", a.chat_reset),
        web.post("/api/approve", a.approve),
        web.post("/api/toggle", a.toggle),
        web.post("/api/voice", a.voice_input),
        web.post("/api/speak", a.speak),
        web.get("/api/audio/{audio_id}", a.audio),
        web.get("/api/setup", a.setup_info),
        web.post("/api/clientlog", a.client_log),
        web.post("/api/memory", a.memory_add),
        web.delete("/api/memory/{memory_id}", a.memory_delete),
        web.delete("/api/widgets/{widget_id}", a.widget_delete),
        web.post("/api/advisor/run", a.advisor_run),
        web.delete("/api/reminders/{rid}", a.reminder_delete),
        web.post("/api/learning/run", a.learning_run),
        web.post("/api/butler/{rid}", a.butler_rule),
        web.get("/api/wishes", a.wish_list),
        web.post("/api/wishes/{wid}/done", a.wish_done),
        web.delete("/api/wishes/{wid}", a.wish_delete),
        web.post("/api/advisor/{fid}/apply", a.advisor_apply),
        web.post("/api/advisor/{fid}/status", a.advisor_status),
        web.get("/api/conversation/ping", a.conversation_ping),
        web.post("/api/conversation", a.conversation),
        web.static("/static", STATIC),
    ])
    port = int(os.environ.get("PORT", "8099"))
    log.info("Jarvis startet auf Port %d", port)
    web.run_app(app, host="0.0.0.0", port=port, access_log=None)


if __name__ == "__main__":
    main()
