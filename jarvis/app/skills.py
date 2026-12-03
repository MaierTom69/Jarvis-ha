"""Etappe 5: zusätzliche Werkzeuge für Jarvis.

Kalender, To-do-Listen, Verlauf, Push, Timer und Erinnerungen, Kamera, Briefing, Musik, eigene Begriffe
und die Wunschliste. Jeder Fehler bringt Lösungsvorschläge mit (Feld "loesungen")."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from reminders import fmt_left, parse_when

log = logging.getLogger("jarvis.skills")

MAX_EVENTS = 15
MAX_ITEMS = 40
CAMERA_PROMPT = ("Beschreibe kurz und sachlich auf Deutsch, was auf diesem Kamerabild zu sehen ist, besonders "
                 "Personen, Fahrzeuge, Pakete und ob jemand an der Tür wartet. Frage des Nutzers: {q}")
MEDIA_TYPES = {"artist", "album", "track", "playlist", "radio", "podcast", "audiobook"}


# ---------- Lösungsvorschläge ----------
def fail(msg: str, *solutions: str, **extra) -> dict:
    """Fehler mit konkreten Lösungswegen. Jarvis soll sie dem Nutzer anbieten statt nur 'geht nicht'."""
    out = {"error": msg, "loesungen": [s for s in solutions if s]}
    out.update(extra)
    return out


def not_exposed(name: str) -> str:
    return (f"In Home Assistant unter Einstellungen → Sprachassistenten → Entitäten freigeben „{name}“ "
            "für Assist einschalten, danach versteht Jarvis es sofort.")


def unavailable_hint(ha, eid: str) -> str:
    st = ha.states.get(eid) or {}
    last = st.get("last_changed") or st.get("last_updated")
    when = ""
    if last:
        try:
            when = " Letzte Meldung: " + datetime.fromisoformat(last).astimezone().strftime("%d.%m. %H:%M") + " Uhr."
        except ValueError:
            pass
    return f"{ha.name(eid)} ist nicht erreichbar. Batterie, Strom oder WLAN/Funk prüfen.{when}"


# ---------- reine Hilfsfunktionen (getestet) ----------
def summarize_history(rows: list[dict], unit: str = "") -> dict:
    """Fasst einen Verlauf zusammen: Zahlenwerte als min/max/Mittel, sonst Zustandswechsel."""
    nums, states = [], []
    for r in rows:
        s, ts = r.get("state"), r.get("last_changed") or r.get("last_updated")
        if s in (None, "unavailable", "unknown") or not ts:
            continue
        states.append((ts, s))
        try:
            nums.append((float(s), ts))
        except (TypeError, ValueError):
            pass
    if not states:
        return {"hinweis": "Keine Werte im Zeitraum"}

    def t(ts):
        return datetime.fromisoformat(ts).astimezone().strftime("%d.%m. %H:%M")

    if nums and len(nums) >= len(states) * 0.8:
        lo, hi = min(nums), max(nums)
        avg = sum(v for v, _ in nums) / len(nums)
        return {"min": round(lo[0], 2), "min_um": t(lo[1]), "max": round(hi[0], 2), "max_um": t(hi[1]),
                "mittel": round(avg, 2), "letzter": round(nums[-1][0], 2), "einheit": unit, "messwerte": len(nums)}
    changes = [{"um": t(ts), "zustand": s} for ts, s in states][-20:]
    on = sum(1 for _, s in states if s in ("on", "open", "playing", "home"))
    return {"wechsel": len(states), "davon_an_offen": on, "letzte": changes}


def resolve_by_name(query: str | None, candidates: dict[str, str]) -> str | None:
    """Findet eine entity_id über Name oder ID ("Einkauf" -> todo.einkaufsliste). candidates: id -> Name."""
    if not candidates:
        return None
    if not query:
        return next(iter(candidates)) if len(candidates) == 1 else None
    q = query.strip().lower()
    if q in candidates:
        return q
    for eid, name in candidates.items():
        if q == name.lower() or q == eid.split(".", 1)[-1]:
            return eid
    for eid, name in candidates.items():
        if q in name.lower() or q in eid:
            return eid
    for eid, name in candidates.items():  # "Einkauf" in "Einkaufsliste", "Mails" in "Aufgaben aus Mails"
        if any(w and w in name.lower() for w in q.split()):
            return eid
    return None


WOCHENTAGE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
TAGE = {0: "heute", 1: "morgen", 2: "übermorgen"}


def format_events(response: dict, names: dict[str, str], today=None) -> list[dict]:
    """Termine sortiert, mit deutschem Wochentag und relativem Tag (heute/morgen/übermorgen)."""
    out = []
    for eid, data in (response or {}).items():
        for ev in (data or {}).get("events", []):
            start = str(ev.get("start", ""))
            allday = len(start) == 10
            tag = None
            try:
                dt = datetime.fromisoformat(start) if not allday else datetime.fromisoformat(start + "T00:00")
                when = f"{WOCHENTAGE[dt.weekday()]} {dt:%d.%m.}" + ("" if allday else dt.strftime(" %H:%M"))
                if today is not None:
                    delta = (dt.date() - today).days
                    tag = TAGE.get(delta) or (f"in {delta} Tagen" if delta > 0 else "vorbei")
            except ValueError:
                when = start
            out.append({"kalender": names.get(eid, eid), "tag": tag, "wann": when, "titel": ev.get("summary", ""),
                        "ort": ev.get("location") or None, "_sort": start})
    out.sort(key=lambda e: e["_sort"])
    for e in out:
        e.pop("_sort")
        if e["tag"] is None:
            e.pop("tag")
    return out[:MAX_EVENTS]


def _obj(props: dict, required: list | None = None) -> dict:
    return {"type": "OBJECT", "properties": props, "required": required or []}


# Funktionsbeschreibungen für Gemini (als Dicts; brain.py baut daraus FunctionDeclarations)
DECLARATIONS = [
    ("get_calendar", "Liest Termine aus den Kalendern (z. B. Müllabfuhr, Feiertage). Ohne Kalenderangabe alle.",
     _obj({"calendar": {"type": "STRING", "description": "Name oder entity_id, leer = alle"},
           "days": {"type": "INTEGER", "description": "Tage ab heute, 1–31 (Standard 7)"}})),
    ("todo_items", "Liest offene Einträge einer To-do-Liste (z. B. Einkaufsliste, Aufgaben aus Mails).",
     _obj({"list": {"type": "STRING", "description": "Name der Liste"},
           "include_done": {"type": "BOOLEAN"}}, ["list"])),
    ("todo_add", "Setzt einen Eintrag auf eine To-do-Liste.",
     _obj({"list": {"type": "STRING"}, "item": {"type": "STRING"},
           "due": {"type": "STRING", "description": "Optional, Datum JJJJ-MM-TT"}}, ["list", "item"])),
    ("todo_done", "Hakt einen Eintrag ab (oder entfernt ihn mit remove=true).",
     _obj({"list": {"type": "STRING"}, "item": {"type": "STRING"}, "remove": {"type": "BOOLEAN"}},
          ["list", "item"])),
    ("get_history", "Verlauf einer Entität der letzten Stunden: Minimum, Maximum, Mittel bzw. Zustandswechsel. "
                    "Für Fragen wie 'Wie kalt war es heute Nacht?' oder 'Wann war die Tür offen?'.",
     _obj({"entity_id": {"type": "STRING"}, "hours": {"type": "NUMBER", "description": "1–168, Standard 24"}},
          ["entity_id"])),
    ("send_notification", "Schickt eine Push-Nachricht aufs Handy einer Person. Nur auf ausdrücklichen Wunsch.",
     _obj({"person": {"type": "STRING", "description": "Name, z. B. Alex; 'mir' = der Sprechende"},
           "message": {"type": "STRING"}, "title": {"type": "STRING"}}, ["person", "message"])),
    ("set_timer", "Stellt einen Timer. Nach Ablauf kommt eine Durchsage (und/oder Push).",
     _obj({"minutes": {"type": "NUMBER"}, "label": {"type": "STRING", "description": "z. B. Nudeln"},
           "speaker": {"type": "STRING", "description": "Raum oder Lautsprecher, leer = Standard"},
           "via": {"type": "STRING", "enum": ["speaker", "push", "both"]}}, ["minutes"])),
    ("set_reminder", "Legt eine Erinnerung zu einer Uhrzeit an. when als ISO-Zeit (aus der aktuellen Zeit "
                     "berechnen) oder 'HH:MM' für das nächste Vorkommen.",
     _obj({"when": {"type": "STRING"}, "text": {"type": "STRING"},
           "via": {"type": "STRING", "enum": ["speaker", "push", "both"], "description": "Standard push"},
           "speaker": {"type": "STRING"}}, ["when", "text"])),
    ("list_timers", "Zeigt laufende Timer und Erinnerungen mit Restzeit.", None),
    ("cancel_timer", "Löscht einen Timer oder eine Erinnerung (ID oder Stichwort).",
     _obj({"query": {"type": "STRING"}}, ["query"])),
    ("look_at_camera", "Schaut sich das aktuelle Bild einer Kamera an und beschreibt es (z. B. 'Wer steht vor der "
                       "Tür?'). Das Bild geht dafür an Gemini.",
     _obj({"camera": {"type": "STRING", "description": "Name oder entity_id, leer = Eingang"},
           "question": {"type": "STRING"}})),
    ("briefing", "Sammelt die Daten für ein Morgen- bzw. Tages-Briefing: Wetter, Müll, Termine, Aufgaben, "
                 "PV-Prognose, Strompreis, Warnungen. Formuliere daraus 3–4 Sätze.",
     _obj({"day": {"type": "STRING", "enum": ["heute", "morgen"]}})),
    ("play_music", "Spielt Musik über Music Assistant (Spotify, Radio …) auf einem Lautsprecher im Haus.",
     _obj({"query": {"type": "STRING", "description": "Künstler, Titel, Playlist oder Sender"},
           "speaker": {"type": "STRING"},
           "media_type": {"type": "STRING", "enum": sorted(MEDIA_TYPES)}}, ["query"])),
    ("learn_alias", "Merkt sich einen eigenen Begriff des Nutzers für ein Gerät, z. B. nach einer Korrektur "
                    "('Nein, ich meinte die Stehlampe'). Gilt nur für diese Person.",
     _obj({"term": {"type": "STRING"}, "entity_id": {"type": "STRING"}}, ["term", "entity_id"])),
    ("note_wish", "Notiert eine Anfrage, die Jarvis (noch) nicht erfüllen kann, auf der Wunschliste. Immer "
                  "aufrufen, wenn kein Werkzeug passt, und dem Nutzer trotzdem einen Lösungsweg nennen.",
     _obj({"request": {"type": "STRING"}, "idea": {"type": "STRING", "description": "Wie es gehen könnte"}},
          ["request"])),
]


class Skills:
    def __init__(self, ha, brain, opts: dict, people, speakers, scheduler, learner):
        self.ha = ha
        self.brain = brain
        self.opts = opts
        self.people = people
        self.speakers = speakers
        self.scheduler = scheduler
        self.learner = learner
        self.default_camera = (opts.get("camera_entity") or "camera.eingang").strip()
        self.briefing_entities = [e for e in (opts.get("briefing_entities") or []) if e]

    def names(self, domain: str) -> dict[str, str]:
        return {e: self.ha.name(e) for e in sorted(self.ha.states)
                if e.startswith(domain + ".") and self.brain._visible(e)}

    async def run(self, name: str, args: dict, result: dict, person: str | None):
        fn = getattr(self, "t_" + name, None)
        if fn is None:
            return None
        return await fn(args, result, person)

    # ---------- Kalender ----------
    async def t_get_calendar(self, args, result, person):
        cals = self.names("calendar")
        if not cals:
            return fail("Kein Kalender freigegeben", not_exposed("Kalender"))
        wanted = args.get("calendar")
        if wanted:
            eid = resolve_by_name(wanted, cals)
            if not eid:
                return fail(f"Kalender „{wanted}“ nicht gefunden", "Verfügbar: " + ", ".join(cals.values()))
            targets = [eid]
        else:
            targets = list(cals)
        days = max(1, min(int(args.get("days") or 7), 31))
        start = self.ha.now().replace(hour=0, minute=0, second=0, microsecond=0)
        resp = await self.ha.call_service("calendar", "get_events", targets,
                                          {"start_date_time": start.isoformat(),
                                           "end_date_time": (start + timedelta(days=days)).isoformat()},
                                          return_response=True)
        events = format_events(resp, cals, self.ha.now().date())
        return {"zeitraum_tage": days, "termine": events} if events else {"zeitraum_tage": days, "termine": [],
                                                                         "hinweis": "Keine Termine"}

    # ---------- To-do ----------
    def _todo(self, wanted):
        lists = self.names("todo")
        eid = resolve_by_name(wanted, lists)
        return eid, lists

    async def t_todo_items(self, args, result, person):
        eid, lists = self._todo(args.get("list"))
        if not eid:
            return fail("Liste nicht gefunden", "Verfügbare Listen: " + (", ".join(lists.values()) or "keine"),
                        not_exposed("To-do-Liste") if not lists else "")
        status = ["needs_action", "completed"] if args.get("include_done") else ["needs_action"]
        resp = await self.ha.call_service("todo", "get_items", eid, {"status": status}, return_response=True)
        items = (resp.get(eid) or {}).get("items", [])
        return {"liste": lists[eid], "anzahl": len(items),
                "eintraege": [{"text": i.get("summary"), "faellig": i.get("due"),
                               "erledigt": i.get("status") == "completed"} for i in items[:MAX_ITEMS]]}

    async def t_todo_add(self, args, result, person):
        eid, lists = self._todo(args.get("list"))
        if not eid:
            return fail("Liste nicht gefunden", "Verfügbare Listen: " + (", ".join(lists.values()) or "keine"))
        data = {"item": str(args.get("item", "")).strip()[:200]}
        if args.get("due"):
            data["due_date"] = str(args["due"])[:10]
        await self.ha.call_service("todo", "add_item", eid, data)
        result["actions"].append({"entity_id": eid, "service": "todo.add_item"})
        return {"status": "ok", "liste": lists[eid]}

    async def t_todo_done(self, args, result, person):
        eid, lists = self._todo(args.get("list"))
        if not eid:
            return fail("Liste nicht gefunden", "Verfügbare Listen: " + (", ".join(lists.values()) or "keine"))
        resp = await self.ha.call_service("todo", "get_items", eid, {"status": ["needs_action"]},
                                          return_response=True)
        items = (resp.get(eid) or {}).get("items", [])
        q = str(args.get("item", "")).lower().strip()
        hit = next((i for i in items if i.get("summary", "").lower() == q), None) or next(
            (i for i in items if q and q in i.get("summary", "").lower()), None)
        if not hit:
            return fail(f"„{args.get('item')}“ steht nicht offen auf der Liste",
                        "Offen: " + (", ".join(i.get("summary", "") for i in items[:15]) or "nichts"))
        if args.get("remove"):
            await self.ha.call_service("todo", "remove_item", eid, {"item": hit.get("uid") or hit["summary"]})
        else:
            await self.ha.call_service("todo", "update_item", eid,
                                       {"item": hit.get("uid") or hit["summary"], "status": "completed"})
        result["actions"].append({"entity_id": eid, "service": "todo.update_item"})
        return {"status": "ok", "eintrag": hit.get("summary")}

    # ---------- Verlauf ----------
    async def t_get_history(self, args, result, person):
        eid = str(args.get("entity_id", "")).strip()
        if eid not in self.ha.states:
            return fail("Unbekannte Entität", "Mit list_entities die richtige entity_id suchen.")
        if not self.brain._visible(eid):
            return fail("Nicht freigegeben", not_exposed(self.ha.name(eid)))
        hours = max(1.0, min(float(args.get("hours") or 24), 168.0))
        rows = await self.ha.history(eid, hours)
        unit = (self.ha.states[eid].get("attributes") or {}).get("unit_of_measurement", "")
        return {"entity_id": eid, "name": self.ha.name(eid), "stunden": hours, **summarize_history(rows, unit)}

    # ---------- Push ----------
    async def notify(self, person: str, message: str, title: str = "Jarvis") -> str:
        services = set(((await self.ha.services()).get("notify") or {}).keys())
        svc = self.people.notify_service(person, services)
        if not svc:
            raise LookupError(f"Für {self.people.name(person)} ist kein Handy bekannt")
        await self.ha.call_service("notify", svc, None, {"title": title, "message": message[:500]})
        return svc

    async def t_send_notification(self, args, result, person):
        target = args.get("person") or ""
        who = person if target.strip().lower() in ("mir", "mich", "ich", "") else self.people.match(target)
        if not who or who == "haushalt":
            return fail(f"Person „{target}“ nicht gefunden",
                        "Bekannte Personen: " + ", ".join(self.people.names().values()),
                        "Spricht niemand Bekanntes (z. B. Voice-Gerät ohne Zuordnung), den Namen nennen.")
        try:
            svc = await self.notify(who, str(args.get("message", "")), str(args.get("title") or self.brain.name))
        except LookupError as err:
            return fail(str(err), "Die Home-Assistant-App auf dem Handy anmelden und den Standort-Tracker der "
                                  "Person zuordnen, oder in der Jarvis-Konfiguration unter notify_targets "
                                  "„person=mobile_app_…“ eintragen.")
        result["actions"].append({"entity_id": f"notify.{svc}", "service": "notify"})
        return {"status": "ok", "an": self.people.name(who)}

    # ---------- Timer & Erinnerungen ----------
    def _check_speaker(self, speaker):
        if speaker and not self.speakers.resolve(speaker):
            return fail(f"Lautsprecher „{speaker}“ nicht gefunden",
                        "Verfügbar: " + ", ".join(f"{d['name']} ({d['raum'] or 'ohne Raum'})"
                                                  for d in self.speakers.describe()[:10]))
        return None

    async def t_set_timer(self, args, result, person):
        minutes = float(args.get("minutes") or 0)
        if not 0 < minutes <= 24 * 60:
            return fail("Ein Timer geht von wenigen Sekunden bis 24 Stunden",
                        "Für längere Zeiträume set_reminder mit Uhrzeit nutzen.")
        err = self._check_speaker(args.get("speaker"))
        if err:
            return err
        label = (args.get("label") or "").strip()
        text = f"Der Timer {label} ist abgelaufen." if label else "Dein Timer ist abgelaufen."
        try:
            r = self.scheduler.reminders.add("timer", time.time() + minutes * 60, text, person,
                                             args.get("via") or "speaker", args.get("speaker"))
        except ValueError as e:
            return fail(str(e), "Mit list_timers nachsehen und alte Timer löschen.")
        self.brain.on_change()
        return {"status": "ok", "id": r["id"], "laeuft_ab_in": fmt_left(r["due"] - time.time())}

    async def t_set_reminder(self, args, result, person):
        try:
            due = parse_when(args.get("when"), self.ha.now())
        except ValueError as e:
            return fail(f"Zeitpunkt nicht verstanden: {e}", "Uhrzeit als HH:MM oder ISO-Zeit angeben.")
        err = self._check_speaker(args.get("speaker"))
        if err:
            return err
        via = args.get("via") or "push"
        if via in ("push", "both") and person in (None, "haushalt"):
            via = "speaker"  # ohne bekannte Person gibt es kein Handy
        try:
            r = self.scheduler.reminders.add("reminder", due.timestamp(), args.get("text", ""), person, via,
                                             args.get("speaker"))
        except ValueError as e:
            return fail(str(e), "Einen Zeitpunkt in der Zukunft nennen oder alte Erinnerungen löschen.")
        self.brain.on_change()
        return {"status": "ok", "id": r["id"], "am": due.strftime("%d.%m. %H:%M"), "ueber": via}

    async def t_list_timers(self, args, result, person):
        items = self.scheduler.reminders.describe(person)
        return {"offen": items} if items else {"offen": [], "hinweis": "Nichts offen"}

    async def t_cancel_timer(self, args, result, person):
        hit = self.scheduler.reminders.cancel(args.get("query", ""), person or "haushalt")
        if not hit:
            return fail("Nichts Passendes gefunden",
                        "Offen: " + (", ".join(r["text"] for r in self.scheduler.reminders.visible(person)) or "nichts"))
        self.brain.on_change()
        return {"status": "ok", "geloescht": hit["text"]}

    async def fire(self, r: dict):
        """Wird vom Zeitplan aufgerufen, wenn ein Timer oder eine Erinnerung fällig ist."""
        text = r["text"] if r["kind"] == "timer" else f"Erinnerung: {r['text']}"
        done = False
        if r["via"] in ("speaker", "both"):
            try:
                await self.speakers.announce(text, r.get("speaker"))
                done = True
            except Exception as err:  # noqa: BLE001
                log.warning("Durchsage für %s fehlgeschlagen: %s", r["id"], err)
        if r["via"] in ("push", "both") or not done:
            try:
                await self.notify(r["person"], text)
                done = True
            except Exception as err:  # noqa: BLE001
                log.warning("Push für %s fehlgeschlagen: %s", r["id"], err)
        log.info("%s fällig: %s (%s)", r["kind"], r["text"][:60], "ok" if done else "nicht zugestellt")
        self.brain.on_change()

    # ---------- Kamera ----------
    async def t_look_at_camera(self, args, result, person):
        cams = self.names("camera")
        eid = resolve_by_name(args.get("camera") or self.default_camera, cams)
        if not eid:
            return fail("Kamera nicht gefunden oder nicht freigegeben",
                        "Freigegebene Kameras: " + (", ".join(cams.values()) or "keine"),
                        not_exposed("die Kamera") if not cams else "")
        if self.ha.states[eid].get("state") == "unavailable":
            return fail("Kamera nicht erreichbar", unavailable_hint(self.ha, eid))
        from google.genai import types
        img = await self.ha.camera_image(eid)
        q = args.get("question") or "Was ist zu sehen?"
        contents = [types.Content(role="user", parts=[types.Part.from_bytes(data=img, mime_type="image/jpeg"),
                                                     types.Part(text=CAMERA_PROMPT.format(q=q))])]
        resp = await self.brain._generate(contents, types.GenerateContentConfig(temperature=0.3))
        out = {"kamera": self.ha.name(eid), "beschreibung": (resp.text or "").strip()[:800]}
        known = self.ha.states.get("input_text.eingang_erkannte_person")
        if eid.endswith("eingang") and known and self.brain._visible("input_text.eingang_erkannte_person"):
            out["gesichtserkennung"] = known.get("state")
        return out

    # ---------- Briefing ----------
    def _value(self, eid):
        st = self.ha.states.get(eid)
        if not st or st.get("state") in ("unknown", "unavailable"):
            return None
        unit = (st.get("attributes") or {}).get("unit_of_measurement", "")
        return f"{st['state']} {unit}".strip()

    async def t_briefing(self, args, result, person):
        day = args.get("day") or "heute"
        out: dict = {"tag": day}
        w = next((e for e in [self.opts.get("weather_entity")] if e and e in self.ha.states), None) or next(
            iter(self.names("weather")), None)
        if w:
            try:
                resp = await self.ha.call_service("weather", "get_forecasts", w, {"type": "daily"},
                                                  return_response=True)
                fc = (resp.get(w) or {}).get("forecast", [])[:2]
                out["wetter"] = [{k: f.get(k) for k in ("datetime", "condition", "temperature", "templow",
                                                         "precipitation", "precipitation_probability", "wind_speed")}
                                 for f in fc]
            except Exception as err:  # noqa: BLE001
                out["wetter"] = f"nicht lesbar ({err})"
        try:
            cal = await self.t_get_calendar({"days": 2}, result, person)
            out["termine"] = cal.get("termine", [])
        except Exception as err:  # noqa: BLE001
            out["termine"] = f"nicht lesbar ({err})"
        todos = {}
        for eid, name in self.names("todo").items():
            try:
                resp = await self.ha.call_service("todo", "get_items", eid, {"status": ["needs_action"]},
                                                  return_response=True)
                items = (resp.get(eid) or {}).get("items", [])
                due = [i["summary"] for i in items if i.get("due") and str(i["due"])[:10] <= self.ha.now().strftime("%Y-%m-%d")]
                todos[name] = {"offen": len(items), "faellig": due[:5]}
            except Exception:  # noqa: BLE001
                pass
        out["aufgaben"] = todos
        extra = self.briefing_entities or [e for e in (
            "sensor.prognose_heute", "sensor.prognose_morgen", "sensor.beste_stunde",
            "sensor.solar_forecast_gpm_total_price", "sensor.solar_forecast_gpm_average_price_today",
            "sensor.hausverbrauch_heute") if e in self.ha.states]
        out["werte"] = {self.ha.name(e): v for e in extra if self.brain._visible(e) and (v := self._value(e))}
        warn = [self.ha.states[e].get("attributes", {}).get("headline") or self.ha.name(e)
                for e in sorted(self.ha.states) if e.startswith("binary_sensor.nina_warning")
                and self.ha.states[e].get("state") == "on"]
        out["warnungen"] = warn or "keine"
        out["timer_und_erinnerungen"] = self.scheduler.reminders.describe(person)[:5]
        return out

    # ---------- Musik ----------
    async def t_play_music(self, args, result, person):
        services = await self.ha.services()
        if "play_media" not in (services.get("music_assistant") or {}):
            return fail("Music Assistant ist nicht verfügbar", "Die App Music Assistant starten bzw. die "
                        "Integration in Home Assistant prüfen.")
        ma_players = [e for e in self.speakers.candidates() if self.ha.entity_platform.get(e) == "music_assistant"]
        wanted = args.get("speaker")
        eid = self.speakers.resolve(wanted)
        if eid and eid not in ma_players:  # passenden MA-Player im selben Raum suchen
            area = self.ha.area_name(eid)
            eid = next((p for p in ma_players if area and self.ha.area_name(p) == area), None)
        if not eid:
            return fail(f"Kein Music-Assistant-Lautsprecher „{wanted or 'Standard'}“ gefunden",
                        "Verfügbar: " + (", ".join(self.ha.name(p) for p in ma_players) or "keine"),
                        "Den Lautsprecher in Music Assistant hinzufügen und in Home Assistant freigeben.")
        data = {"media_id": str(args.get("query", "")).strip(), "enqueue": "replace"}
        if args.get("media_type") in MEDIA_TYPES:
            data["media_type"] = args["media_type"]
        await self.ha.call_service("music_assistant", "play_media", eid, data)
        result["actions"].append({"entity_id": eid, "service": "music_assistant.play_media"})
        return {"status": "ok", "lautsprecher": self.ha.name(eid)}

    # ---------- Lernen & Wunschliste ----------
    async def t_learn_alias(self, args, result, person):
        eid = str(args.get("entity_id", "")).strip()
        if not self.brain._visible(eid):
            return fail("Entität unbekannt oder nicht freigegeben", not_exposed(eid))
        a = self.learner.aliases.learn(person or "haushalt", args.get("term", ""), eid)
        result.setdefault("learned", []).append(f"„{a['term']}“ = {self.ha.name(eid)}")
        return {"status": "ok", "begriff": a["term"], "geraet": self.ha.name(eid)}

    async def t_note_wish(self, args, result, person):
        w = self.learner.wishes.add(person, args.get("request", ""), args.get("idea", ""))
        self.brain.on_change()
        return {"status": "notiert", "id": w["id"],
                "hinweis": "Dem Nutzer sagen, dass es auf der Wunschliste im HUD steht, und einen Weg anbieten."}
