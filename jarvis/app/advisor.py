"""Automations-Berater: prüft Automationen, erkennt wiederkehrende Handgriffe und schlägt Verbesserungen vor.

Alle Befunde sind Vorschläge. Nichts wird ohne Klick im HUD geändert. Das Übernehmen legt nur NEUE
Automationen an, bestehende werden nie verändert (dafür gibt es einen Link in den Home-Assistant-Editor).
"""
import asyncio
import hashlib
import json
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from google.genai import types

from store import JsonStore

log = logging.getLogger("jarvis.advisor")

PATTERN_DAYS = 21
STALE_DAYS = 60
PATTERN_DOMAINS = ("light", "switch", "fan", "cover", "media_player")
STATE_MAP = {"open": "on", "closed": "off", "playing": "on", "idle": "off", "standby": "off"}
AUTOMATED_DOMAINS = {"automation", "script", "scene", "schedule"}
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]
WEEKEND = ["sat", "sun"]
ENTITY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
SEVERITY_ORDER = {"error": 0, "warning": 1, "pattern": 2, "hint": 3}


def _fid(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:12]


def _entity_refs(node, out: set):
    """Sammelt entity_ids aus Konfigurationen (Schlüssel entity_id/entity/entities)."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("entity_id", "entity", "entities"):
                vals = v if isinstance(v, list) else [v]
                for x in vals:
                    if isinstance(x, str) and ENTITY_RE.match(x):
                        out.add(x)
                    elif isinstance(x, dict) and isinstance(x.get("entity"), str):
                        out.add(x["entity"])
            else:
                _entity_refs(v, out)
    elif isinstance(node, list):
        for x in node:
            _entity_refs(x, out)


def _created_scenes(node, out: set):
    """Szenen, die die Automation selbst per scene.create anlegt (existieren nur zeitweise)."""
    if isinstance(node, dict):
        if node.get("action", node.get("service")) == "scene.create":
            sid = (node.get("data") or {}).get("scene_id")
            if isinstance(sid, str):
                out.add(f"scene.{sid}")
        for v in node.values():
            _created_scenes(v, out)
    elif isinstance(node, list):
        for x in node:
            _created_scenes(x, out)


def _has_key(node, key: str) -> bool:
    if isinstance(node, dict):
        return key in node or any(_has_key(v, key) for v in node.values())
    if isinstance(node, list):
        return any(_has_key(x, key) for x in node)
    return False


def _action_targets(actions) -> set:
    out: set = set()
    _entity_refs(actions, out)
    return out


class AdvisorStore(JsonStore):
    """Ablage: {"last_run": ts, "findings": [...], "dismissed": [ids]} als einelementige Liste."""

    @property
    def data(self) -> dict:
        if not self.items:
            self.items = [{"last_run": None, "findings": [], "dismissed": []}]
        return self.items[0]


class Advisor:
    def __init__(self, ha, brain, path, on_change=None):
        self.ha = ha
        self.brain = brain
        self.store = AdvisorStore(path)
        self.on_change = on_change or (lambda: None)
        self.running = False

    # ---------- Zeit ----------
    def _tz(self):
        try:
            return ZoneInfo(self.ha.time_zone or "UTC")
        except Exception:  # noqa: BLE001
            return ZoneInfo("UTC")

    # ---------- Öffentlich ----------
    def summary(self) -> dict:
        d = self.store.data
        visible = [f for f in d["findings"] if f.get("status") in ("open", "applied")]
        visible.sort(key=lambda f: (f.get("status") == "applied", SEVERITY_ORDER.get(f["severity"], 9)))
        return {"last_run": d.get("last_run"), "running": self.running,
                "open": sum(1 for f in visible if f["status"] == "open"), "findings": visible[:30]}

    def get(self, fid: str) -> dict | None:
        return next((f for f in self.store.data["findings"] if f["id"] == fid), None)

    def set_status(self, fid: str, status: str) -> bool:
        f = self.get(fid)
        if not f or status not in ("later", "dismissed", "done"):
            return False
        f["status"] = status
        if status == "dismissed":
            self.store.data["dismissed"] = list(set(self.store.data["dismissed"]) | {fid})
        self.store.save()
        self.on_change()
        return True

    async def apply(self, fid: str) -> dict:
        """Legt die vorgeschlagene neue Automation an. Bestehende Automationen werden nie verändert."""
        f = self.get(fid)
        if not f or not f.get("proposal"):
            return {"ok": False, "message": "Zu diesem Vorschlag gibt es nichts automatisch zu übernehmen."}
        if f.get("status") == "applied":
            return {"ok": False, "message": "Schon übernommen."}
        new_id = f"jarvis_{int(time.time() * 1000)}"
        try:
            await self.ha.rest_post(f"/config/automation/config/{new_id}", f["proposal"])
        except Exception as err:  # noqa: BLE001
            log.warning("Automation konnte nicht angelegt werden: %s", err)
            return {"ok": False, "message": f"Home Assistant hat die Automation abgelehnt: {err}"}
        f["status"] = "applied"
        f["applied_id"] = new_id
        self.store.save()
        self.on_change()
        return {"ok": True, "message": f"Automation „{f['proposal']['alias']}“ angelegt. "
                                       "Du findest sie unter Einstellungen → Automationen.", "automation_id": new_id}

    async def run(self, notify: bool = False) -> dict:
        if self.running:
            return self.summary()
        self.running = True
        self.on_change()
        try:
            automations = await self._load_automations()
            findings = self._static_checks(automations)
            findings += await self._trace_errors(automations)
            findings += await self._patterns(automations)
            findings += await self._ai_review(automations, findings)
            self._merge(findings)
            if notify:
                await self._notify()
            log.info("Automations-Analyse fertig: %d Befunde, %d offen", len(findings), self.summary()["open"])
        except Exception:  # noqa: BLE001
            log.exception("Automations-Analyse fehlgeschlagen")
        finally:
            self.running = False
            self.on_change()
        return self.summary()

    async def schedule_loop(self):
        """Läuft sonntags gegen 3 Uhr, beim allerersten Start nach 2 Minuten."""
        await self.ha.connected.wait()
        if not self.store.data.get("last_run"):
            await asyncio.sleep(120)
            await self.run(notify=True)
        while True:
            await asyncio.sleep(900)
            now = datetime.now(self._tz())
            last = self.store.data.get("last_run") or 0
            if now.weekday() == 6 and now.hour == 3 and time.time() - last > 5 * 86400:
                await self.run(notify=True)

    # ---------- Daten ----------
    async def _load_automations(self) -> list[dict]:
        out = []
        for eid, st in sorted(self.ha.states.items()):
            if not eid.startswith("automation."):
                continue
            a = st.get("attributes") or {}
            item = {"entity_id": eid, "id": a.get("id"), "alias": a.get("friendly_name") or eid,
                    "state": st.get("state"), "last_triggered": a.get("last_triggered"), "config": None}
            try:
                res = await self.ha.command({"type": "automation/config", "entity_id": eid})
                item["config"] = res.get("config")
            except Exception as err:  # noqa: BLE001
                log.debug("Konfiguration von %s nicht lesbar: %s", eid, err)
            out.append(item)
        return out

    # ---------- Prüfungen ----------
    def _finding(self, kind, severity, title, detail, auto=None, proposal=None, key=None) -> dict:
        return {"id": _fid(kind, auto["entity_id"] if auto else "", key or title), "kind": kind,
                "severity": severity, "title": title, "detail": detail,
                "automation_id": auto.get("id") if auto else None,
                "automation_entity": auto["entity_id"] if auto else None,
                "proposal": proposal, "status": "open", "created": int(time.time())}

    def _static_checks(self, autos: list[dict]) -> list[dict]:
        res = []
        now = time.time()
        signatures = defaultdict(list)
        for a in autos:
            cfg = a["config"]
            name = a["alias"]
            if a["state"] == "unavailable":
                res.append(self._finding("broken", "error", f"„{name}“ lädt nicht",
                                         "Home Assistant kann diese Automation nicht laden, meist wegen eines "
                                         "Fehlers in der Konfiguration. Öffne sie im Editor, dort steht die Ursache.", a))
                continue
            if not cfg:
                continue
            refs: set = set()
            _entity_refs(cfg, refs)
            temp_scenes: set = set()
            _created_scenes(cfg, temp_scenes)
            missing = sorted(r for r in refs if r not in self.ha.states and r not in temp_scenes
                             and not r.startswith(("group.all", "all")))
            if missing:
                res.append(self._finding("missing_entity", "error", f"„{name}“ nutzt Geräte, die es nicht mehr gibt",
                                         "Nicht gefunden: " + ", ".join(missing[:6]) +
                                         ". Wurden sie umbenannt oder entfernt? Dann läuft dieser Teil ins Leere.",
                                         a, key=",".join(missing)))
            if _has_key(cfg.get("triggers", cfg.get("trigger")), "device_id") or \
                    _has_key(cfg.get("conditions", cfg.get("condition")), "device_id"):
                res.append(self._finding("device_id", "hint", f"„{name}“ nutzt Geräte-IDs",
                                         "Auslöser oder Bedingungen verweisen auf eine Geräte-ID. Wird das Gerät neu "
                                         "angelernt, bricht die Automation. Stabiler sind Entitäten (z. B. "
                                         "binary_sensor.…) als Ziel.", a))
            lt = a.get("last_triggered")
            if a["state"] == "on":
                if not lt:
                    res.append(self._finding("never", "hint", f"„{name}“ hat noch nie ausgelöst",
                                             "Bei Alarmen und Warnungen ist das gut so. Sonst lohnt ein Blick auf den "
                                             "Auslöser, vielleicht passt er nicht mehr.", a))
                else:
                    try:
                        age = (now - datetime.fromisoformat(lt).timestamp()) / 86400
                    except ValueError:
                        age = 0
                    if age > STALE_DAYS:
                        res.append(self._finding("stale", "hint", f"„{name}“ lief seit {int(age)} Tagen nicht",
                                                 "Wird sie noch gebraucht? Falls nicht, deaktivieren schafft "
                                                 "Übersicht.", a))
            trig = cfg.get("triggers", cfg.get("trigger"))
            mode = cfg.get("mode", "single")
            trig_refs: set = set()
            _entity_refs(trig, trig_refs)
            if mode == "single" and any(re.search(r"motion|bewegung|praesenz|presence|occupancy", r) for r in trig_refs) \
                    and (_has_key(cfg.get("actions", cfg.get("action")), "delay")
                         or _has_key(cfg.get("actions", cfg.get("action")), "wait_for_trigger")):
                res.append(self._finding("mode", "warning", f"„{name}“: Modus „single“ bei Bewegung mit Wartezeit",
                                         "Erneute Bewegung während der Wartezeit wird ignoriert, das Licht geht "
                                         "trotzdem aus. Mit Modus „restart“ beginnt die Wartezeit neu.", a))
            if trig:
                sig = json.dumps(trig, sort_keys=True)
                signatures[sig].append((a, _action_targets(cfg.get("actions", cfg.get("action")))))
        for group in signatures.values():
            if len(group) < 2:
                continue
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    (a1, t1), (a2, t2) = group[i], group[j]
                    common = t1 & t2
                    if common:
                        res.append(self._finding(
                            "duplicate", "warning", f"„{a1['alias']}“ und „{a2['alias']}“ überschneiden sich",
                            "Beide reagieren auf denselben Auslöser und steuern dieselben Geräte ("
                            + ", ".join(sorted(common)[:4]) + "). Das kann zu Widersprüchen führen; "
                            "eine Automation reicht meist.", a1, key=a2["entity_id"]))
        return res

    async def _trace_errors(self, autos: list[dict]) -> list[dict]:
        by_id = {a["id"]: a for a in autos if a.get("id")}
        try:
            traces = await self.ha.command({"type": "trace/list", "domain": "automation"})
        except Exception as err:  # noqa: BLE001
            log.info("Traces nicht lesbar: %s", err)
            return []
        errors = defaultdict(list)
        for t in traces or []:
            if t.get("script_execution") == "error" or t.get("error"):
                errors[t.get("item_id")].append(t)
        res = []
        for item_id, lst in errors.items():
            a = by_id.get(item_id)
            if not a:
                continue
            msg = (lst[0].get("error") or "unbekannter Fehler")[:200]
            res.append(self._finding("trace_error", "error", f"„{a['alias']}“ bricht mit Fehler ab",
                                     f"{len(lst)} der zuletzt gespeicherten Abläufe endeten mit einem Fehler: {msg}",
                                     a, key=msg[:60]))
        return res

    # ---------- Gewohnheiten ----------
    async def _patterns(self, autos: list[dict]) -> list[dict]:
        tz = self._tz()
        end = datetime.now(tz)
        start = end - timedelta(days=PATTERN_DAYS)
        entities = [e for e in self.ha.states if e.startswith(tuple(d + "." for d in PATTERN_DOMAINS))
                    and self.ha.is_visible(e, True)]
        if not entities:
            return []
        try:
            events = await self.ha.command({"type": "logbook/get_events", "start_time": start.isoformat(),
                                            "end_time": end.isoformat(), "entity_ids": entities}, timeout=60)
        except Exception as err:  # noqa: BLE001
            log.info("Logbuch nicht lesbar: %s", err)
            return []
        automated_targets: set = set()
        for a in autos:
            if a["config"] and a["state"] == "on":
                automated_targets |= _action_targets(a["config"].get("actions", a["config"].get("action")))
        # manuelle Schaltungen sammeln: (entity, state, daytype) -> {datum: minute}
        manual = defaultdict(dict)
        prev: dict[str, str] = {}
        days_by_type = {"werktags": set(), "am Wochenende": set()}
        d = start.date()
        while d <= end.date():
            days_by_type["werktags" if d.weekday() < 5 else "am Wochenende"].add(d)
            d += timedelta(days=1)
        for ev in sorted(events or [], key=lambda e: e.get("when", 0)):
            eid, state = ev.get("entity_id"), ev.get("state")
            state = STATE_MAP.get(state, state)
            if not eid or state not in ("on", "off"):
                if eid:
                    prev[eid] = state
                continue
            before, prev[eid] = prev.get(eid), state
            if before in ("unavailable", "unknown", None):
                continue
            if ev.get("context_domain") in AUTOMATED_DOMAINS or \
                    str(ev.get("context_event_type", "")).startswith(("automation", "script")):
                continue
            when = ev.get("when")
            ts = datetime.fromtimestamp(when, tz) if isinstance(when, (int, float)) else \
                datetime.fromisoformat(str(when)).astimezone(tz)
            dtype = "werktags" if ts.weekday() < 5 else "am Wochenende"
            day_map = manual[(eid, state, dtype)]
            minute = ts.hour * 60 + ts.minute
            # pro Tag nur die erste Schaltung in diese Richtung zählen; merken, ob ein Nutzer dahintersteht
            day_map.setdefault(ts.date(), (minute, bool(ev.get("context_user_id"))))
        res = []
        for (eid, state, dtype), day_map in manual.items():
            n_days = len(days_by_type[dtype])
            minutes = sorted(m for m, _ in day_map.values())
            by_user = sum(1 for _, u in day_map.values() if u)
            if len(minutes) < 4:
                continue
            best = (0, 0, 0)
            for i, m in enumerate(minutes):
                window = [x for x in minutes[i:] if x - m <= 45]
                if len(window) > best[0]:
                    best = (len(window), m, window)
            count, _, window = best
            if count < max(4, 0.5 * n_days):
                continue
            med = sorted(window)[len(window) // 2]
            med = int(round(med / 5) * 5) % 1440
            hh, mm = divmod(med, 60)
            at = f"{hh:02d}:{mm:02d}"
            name = self.ha.name(eid)
            verb = "eingeschaltet" if state == "on" else "ausgeschaltet"
            dom = eid.split(".")[0]
            service = {"on": "turn_on", "off": "turn_off"}[state]
            if dom == "cover":
                service = "open_cover" if state == "on" else "close_cover"
            days = WEEKDAYS if dtype == "werktags" else WEEKEND
            proposal = {
                "alias": f"Jarvis: {name} {dtype} {at} {'an' if state == 'on' else 'aus'}",
                "description": f"Von Jarvis vorgeschlagen: {name} wurde an {count} von {n_days} Tagen {dtype} "
                               f"gegen {at} von Hand {verb}.",
                "triggers": [{"trigger": "time", "at": f"{at}:00"}],
                "conditions": [{"condition": "time", "weekday": days}],
                "actions": [{"action": f"{dom}.{service}", "target": {"entity_id": eid}}],
                "mode": "single",
            }
            who = "von Hand" if by_user * 2 >= len(day_map) else \
                "ohne erkennbaren Auslöser (am Schalter, per Fernbedienung oder durch einen Zeitplan im Gerät selbst)"
            overlap = " Achtung: Eine bestehende Automation steuert dieses Gerät bereits, prüfe, ob sie sich ergänzen." \
                if eid in automated_targets else ""
            res.append(self._finding(
                "pattern", "pattern", f"{name} wird {dtype} gegen {at} {verb}",
                f"An {count} von {n_days} Tagen {dtype} hast du {name} zwischen "
                f"{divmod(min(window), 60)[0]:02d}:{divmod(min(window), 60)[1]:02d} und "
                f"{divmod(max(window), 60)[0]:02d}:{divmod(max(window), 60)[1]:02d} {who} {verb}. "
                f"Vorschlag: eine Automation, die das {dtype} um {at} erledigt.{overlap}",
                None, proposal, key=f"{eid}:{state}:{dtype}:{at}"))
        return res

    # ---------- KI-Hinweise ----------
    async def _ai_review(self, autos: list[dict], found: list[dict]) -> list[dict]:
        if not self.brain.ready:
            return []
        parts, total = [], 0
        for a in autos:
            if not a["config"] or a["state"] != "on":
                continue
            txt = json.dumps({k: a["config"].get(k) for k in ("alias", "triggers", "trigger", "conditions",
                                                             "condition", "actions", "action", "mode")
                              if a["config"].get(k) is not None}, ensure_ascii=False)[:1800]
            if total + len(txt) > 30000:
                break
            parts.append(txt)
            total += len(txt)
        if not parts:
            return []
        known = "; ".join(f["title"] for f in found)[:2000]
        prompt = (
            "Du prüfst Home-Assistant-Automationen. Finde bis zu 5 konkrete, lohnende Verbesserungen: "
            "Widersprüche, fehlende Bedingungen (z. B. nur wenn jemand zu Hause ist), Energiesparpotenzial, "
            "Vereinfachungen, robustere Auslöser. Keine Hinweise, die schon hier bekannt sind: " + known + ". "
            "Antworte auf Deutsch, knapp, sachlich. Nenne die Automation exakt mit ihrem alias.\n\n"
            + "\n".join(parts))
        schema = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "alias": {"type": "STRING"}, "title": {"type": "STRING"}, "detail": {"type": "STRING"}},
            "required": ["alias", "title", "detail"]}}
        try:
            resp = await self.brain._generate(
                [types.Content(role="user", parts=[types.Part(text=prompt)])],
                types.GenerateContentConfig(response_mime_type="application/json", response_schema=schema,
                                            temperature=0.3))
            items = json.loads(resp.text or "[]")
        except Exception as err:  # noqa: BLE001
            log.info("KI-Prüfung übersprungen: %s", err)
            return []
        by_alias = {a["alias"]: a for a in autos}
        res = []
        for it in items[:5]:
            a = by_alias.get(it.get("alias"))
            if not a:
                continue
            res.append(self._finding("ai", "hint", str(it.get("title", ""))[:120], str(it.get("detail", ""))[:600],
                                     a, key=str(it.get("title", ""))[:60]))
        return res

    # ---------- Ablage ----------
    def _merge(self, new: list[dict]):
        d = self.store.data
        dismissed = set(d.get("dismissed", []))
        old = {f["id"]: f for f in d["findings"]}
        merged = []
        for f in new:
            if f["id"] in dismissed:
                continue
            prevf = old.get(f["id"])
            if prevf and prevf.get("status") in ("applied", "done"):
                continue  # bereits erledigt, nicht wieder vorschlagen
            if prevf:
                f["created"] = prevf.get("created", f["created"])
                f["new"] = False
            else:
                f["new"] = True
            merged.append(f)
        # übernommene Vorschläge 30 Tage sichtbar lassen
        keep = [f for f in d["findings"] if f.get("status") == "applied"
                and time.time() - f.get("created", 0) < 30 * 86400 and f["id"] not in {m["id"] for m in merged}]
        d["findings"] = merged + keep
        d["last_run"] = int(time.time())
        self.store.save()

    async def _notify(self):
        new = [f for f in self.store.data["findings"] if f.get("new") and f["status"] == "open"]
        if not new:
            return
        lines = "\n".join(f"- {f['title']}" for f in new[:8])
        try:
            await self.ha.call_service("persistent_notification", "create", None, {
                "notification_id": "jarvis_advisor",
                "title": f"Jarvis: {len(new)} neue Vorschläge für deine Automationen",
                "message": f"{lines}\n\nDetails und Übernehmen im Jarvis-HUD unter „Automations-Berater“."})
        except Exception as err:  # noqa: BLE001
            log.info("Benachrichtigung fehlgeschlagen: %s", err)
