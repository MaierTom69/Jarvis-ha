"""Etappe 5: zusätzliche Werkzeuge für Jarvis.

Kalender, To-do-Listen, Verlauf, Push, Timer und Erinnerungen, Kamera, Briefing, Musik, eigene Begriffe
und die Wunschliste. Jeder Fehler bringt Lösungsvorschläge mit (Feld "loesungen")."""
from __future__ import annotations

import csv
import io
import logging
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import weather
from documents import MAIL_RE, Documents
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


# ---------- 0.7: Energie, Verträge, Termine (reine Funktionen, getestet) ----------
def hourly_values(raw) -> dict[int, float]:
    """{'08:00': 0.15, …} bzw. [{'hour': 8, 'total_price': 30.1}, …] -> {8: 0.15}."""
    out: dict[int, float] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                out[int(str(k).split(":")[0])] = float(v)
            except (TypeError, ValueError):
                pass
    elif isinstance(raw, list):
        for item in raw:
            try:
                out[int(item["hour"])] = float(item.get("total_price", item.get("price")))
            except (KeyError, TypeError, ValueError):
                pass
    return out


def best_window(pv: dict[int, float], prices: dict[int, float], hours: int, load_kw: float,
                first_hour: int = 0, last_hour: int = 22) -> dict | None:
    """Günstigstes Zeitfenster für ein Gerät: Netzbezug = Last minus PV, bewertet mit dem Strompreis.

    pv: erwartete PV-Leistung je Stunde (kWh in der Stunde), prices: ct/kWh je Stunde."""
    hours = max(1, min(int(hours), 12))
    fallback_price = (sum(prices.values()) / len(prices)) if prices else 30.0
    best, best_key = None, None
    for start in range(max(0, first_hour), last_hour - hours + 2):
        cost = grid = solar = 0.0
        for h in range(start, start + hours):
            sun = min(load_kw, max(0.0, pv.get(h, 0.0)))
            need = load_kw - sun
            cost += need * prices.get(h, fallback_price)
            grid += need
            solar += sun
        cand = {"start": start, "ende": start + hours, "kosten_ct": round(cost, 1), "netz_kwh": round(grid, 2),
                "pv_kwh": round(solar, 2), "pv_anteil": round(solar / (load_kw * hours) * 100) if load_kw else 0}
        # Bei gleichen Kosten das Fenster mit mehr erwarteter Sonne (Reserve, falls die Prognose daneben liegt)
        margin = sum(pv.get(h, 0.0) for h in range(start, start + hours))
        key = (round(cost, 1), -margin)
        if best is None or key < best_key:
            best, best_key = cand, key
    return best


CONTRACT_FIELDS = ["Kategorie", "Art", "Anbieter", "Beitrag", "Zahlweise", "Fälligkeit", "Beginn", "Laufzeit bis",
                   "Kündigungsfrist", "Kündbar bis", "Notiz"]  # bewusst ohne Vertragsnummer, Namen und Ordner


def _de_date(value: str) -> date | None:
    try:
        return datetime.strptime(str(value).strip(), "%d.%m.%Y").date()
    except ValueError:
        return None


def search_contracts(text: str, query: str | None, today: date, limit: int = 8) -> list[dict]:
    """Durchsucht die Vertragsliste (CSV mit ';'). Ohne Suchtext: die nächsten Kündigungsfristen."""
    rows = list(csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter=";"))
    q = (query or "").strip().lower()
    hits = []
    for r in rows:
        hay = " ".join(str(r.get(k) or "") for k in ("Kategorie", "Art", "Anbieter", "Suchbegriffe", "Notiz")).lower()
        if q and not any(w in hay for w in q.split() if len(w) > 2) and q not in hay:
            continue
        item = {k: r.get(k) for k in CONTRACT_FIELDS if (r.get(k) or "").strip()}
        until = _de_date(r.get("Kündbar bis") or "")
        if until:
            item["tage_bis_kuendbar"] = (until - today).days
        hits.append(item)
    if not q:
        hits = [h for h in hits if h.get("tage_bis_kuendbar") is not None and h["tage_bis_kuendbar"] >= 0]
        hits.sort(key=lambda h: h["tage_bis_kuendbar"])
    return hits[:limit]


def event_times(start: str, end: str | None, now: datetime) -> dict:
    """Start/Ende für calendar.create_event. 'JJJJ-MM-TT' = ganztägig, sonst ISO-Zeit (Standard 1 Stunde)."""
    start = str(start or "").strip()
    if not start:
        raise ValueError("Beginn fehlt")
    if len(start) == 10:
        d0 = date.fromisoformat(start)
        d1 = date.fromisoformat(str(end)[:10]) if end else d0
        if d1 < d0:
            raise ValueError("Ende liegt vor dem Beginn")
        return {"start_date": d0.isoformat(), "end_date": (d1 + timedelta(days=1)).isoformat()}
    t0 = datetime.fromisoformat(start.replace("Z", "+00:00"))
    if t0.tzinfo is None:
        t0 = t0.replace(tzinfo=now.tzinfo)
    t1 = datetime.fromisoformat(str(end).replace("Z", "+00:00")) if end else t0 + timedelta(hours=1)
    if t1.tzinfo is None:
        t1 = t1.replace(tzinfo=now.tzinfo)
    if t1 <= t0:
        raise ValueError("Ende liegt vor dem Beginn")
    if t0 < now - timedelta(hours=1):
        raise ValueError("Der Termin liegt in der Vergangenheit")
    return {"start_date_time": t0.isoformat(), "end_date_time": t1.isoformat()}


WEB_FALLBACK = ("Nicht auf die Wunschliste setzen. Stattdessen aus eigenem Wissen antworten und dazusagen, dass es "
                "nicht tagesaktuell geprüft ist (bei Öffnungszeiten, Preisen, Terminen: vorher nachsehen). "
                "Fürs Wetter an anderen Orten weather_forecast nutzen.")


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
    ("add_event", "Trägt einen Termin in einen Kalender ein (Standard: Familienkalender). Nur auf ausdrücklichen "
                  "Wunsch. start als ISO-Zeit (aus der aktuellen Zeit berechnen) oder JJJJ-MM-TT für ganztägig. "
                  "Danach den eingetragenen Termin mit Wochentag nennen.",
     _obj({"summary": {"type": "STRING"}, "start": {"type": "STRING"},
           "end": {"type": "STRING", "description": "Optional, Standard 1 Stunde bzw. ein Tag"},
           "location": {"type": "STRING"}, "calendar": {"type": "STRING"}}, ["summary", "start"])),
    ("energy_advice", "Energie-Berater: bestes Zeitfenster für ein Gerät (Waschmaschine, Trockner, Spülmaschine, "
                      "Auto laden) aus PV-Prognose und Strompreis. Für 'Wann soll ich waschen?'.",
     _obj({"hours": {"type": "NUMBER", "description": "Laufzeit in Stunden, Standard 2"},
           "kwh": {"type": "NUMBER", "description": "Verbrauch des Geräts, Standard 1 kWh"},
           "day": {"type": "STRING", "enum": ["heute", "morgen"]}})),
    ("web_search", "Sucht im Internet (Google) nach aktuellen Fakten, z. B. Öffnungszeiten, Veranstaltungen, "
                   "Nachrichten. Nur wenn kein anderes Werkzeug passt; begrenztes Tageskontingent. Quelle nennen.",
     _obj({"question": {"type": "STRING"}}, ["question"])),
    ("weather_forecast", "Wettervorhersage für einen beliebigen Ort (Reisen, Ausflüge), bis 16 Tage im Voraus. "
                         "Für das Wetter zu Hause die Wetter-Entität nutzen.",
     _obj({"place": {"type": "STRING", "description": "Ortsname, z. B. 'Český Krumlov'"},
           "start": {"type": "STRING", "description": "Erster Tag JJJJ-MM-TT (aus der aktuellen Zeit berechnen)"},
           "end": {"type": "STRING", "description": "Letzter Tag JJJJ-MM-TT, Standard wie start"}}, ["place"])),
    ("contracts", "Durchsucht die Vertragsliste des Haushalts (Versicherungen, Strom, Telefon, Renten …): Beitrag, "
                  "Laufzeit, Kündigungsfrist, kündbar bis. Ohne Suchtext: die nächsten Kündigungsfristen.",
     _obj({"query": {"type": "STRING", "description": "z. B. Vattenfall, Telekom, Versicherung"}})),
    ("search_documents", "Durchsucht die Unterlagen des Haushalts (Rechnungen, Verträge, Versicherungen, Bescheide, "
                         "Gesundheit, Haus, Beruf …), auch eingescannte Briefe. Unscharf: Hörfehler bei Namen sind "
                         "kein Problem. Liefert Pfad, Datum, gefundene Beträge, Mailadressen und einen Auszug.",
     _obj({"query": {"type": "STRING", "description": "Stichworte, z. B. 'Brille Rechnung' oder 'VKB Sehhilfen'"},
           "folder": {"type": "STRING", "description": "Optional Bereich, z. B. 'Versicherungen', 'Gesundheit', "
                                                       "'Rechnungen', 'Steuer'"}}, ["query"])),
    ("read_document", "Liest den Text eines Dokuments aus search_documents (abschnittsweise, Bankdaten geschwärzt). "
                      "Für Fragen wie 'Was deckt die Versicherung ab?' oder 'Wie hoch war der Betrag?'.",
     _obj({"path": {"type": "STRING", "description": "pfad aus search_documents"},
           "offset": {"type": "INTEGER", "description": "weiter_ab aus der letzten Antwort, sonst weglassen"}},
          ["path"])),
    ("draft_email", "Legt eine neue Mail als ENTWURF im GMX-Postfach ab (Ordner Entwürfe), optional mit Dokumenten "
                    "als Anhang. Sendet nie; der Nutzer prüft und sendet selbst. Empfänger nur aus Unterlagen, "
                    "Vertragsliste oder vom Nutzer genannt, nie raten. Beträge vorher mit read_document prüfen.",
     _obj({"to": {"type": "STRING", "description": "Mailadresse des Empfängers"},
           "subject": {"type": "STRING"},
           "text": {"type": "STRING", "description": "Vollständiger Mailtext mit Anrede und Gruß"},
           "attachments": {"type": "ARRAY", "items": {"type": "STRING"},
                           "description": "pfad-Werte aus search_documents"},
           "address_confirmed": {"type": "BOOLEAN",
                                 "description": "Nur true, wenn der Nutzer die Adresse selbst genannt oder bestätigt hat"}},
          ["to", "subject", "text"])),
    ("mail_stats", "Zählt die Mails im GMX-Postfach je Ordner (nur lesend). Offene Aufgaben aus Mails stehen "
                   "dagegen in der To-do-Liste 'Aufgaben aus Mails'.", None),
    ("butler_rules", "Zeigt die Regeln des proaktiven Butlers (Klingel, Begrüßung, Warnungen, Frost …) oder schaltet "
                     "eine an oder aus.",
     _obj({"rule": {"type": "STRING", "description": "ID oder Name der Regel"},
           "enabled": {"type": "BOOLEAN"}})),
    ("learn_alias", "Merkt sich einen eigenen Begriff des Nutzers für ein Gerät, z. B. nach einer Korrektur "
                    "('Nein, ich meinte die Stehlampe'). Gilt nur für diese Person.",
     _obj({"term": {"type": "STRING"}, "entity_id": {"type": "STRING"}}, ["term", "entity_id"])),
    ("list_wishes", "Liest die Wunschliste 'Was Jarvis noch nicht kann' vor: offene Anfragen ohne passendes "
                    "Werkzeug, die häufigsten zuerst (nur lesend).", None),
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
        self.family_calendar = (opts.get("family_calendar") or "calendar.family").strip()
        self.contracts_file = Path((opts.get("contracts_file") or "/share/vertraege/vertragsliste.csv").strip())
        self.web_limit = int(opts.get("web_search_per_day") or 20)
        self.documents = Documents((opts.get("documents_dir") or "/share/jarvis/dokumente").strip(),
                                   (opts.get("drafts_dir") or "/share/gmx_entwuerfe").strip())
        self.butler = None  # setzt main.py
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
    async def describe_camera(self, eid: str, question: str, prompt_is_full: bool = False) -> str:
        """Kamerabild an Gemini; liefert die Beschreibung (auch für den Butler)."""
        from google.genai import types
        img = await self.ha.camera_image(eid)
        prompt = question if prompt_is_full else CAMERA_PROMPT.format(q=question)
        contents = [types.Content(role="user", parts=[types.Part.from_bytes(data=img, mime_type="image/jpeg"),
                                                     types.Part(text=prompt)])]
        resp = await self.brain._generate(contents, types.GenerateContentConfig(temperature=0.3))
        return (resp.text or "").strip()[:800]

    async def t_look_at_camera(self, args, result, person):
        cams = self.names("camera")
        eid = resolve_by_name(args.get("camera") or self.default_camera, cams)
        if not eid:
            return fail("Kamera nicht gefunden oder nicht freigegeben",
                        "Freigegebene Kameras: " + (", ".join(cams.values()) or "keine"),
                        not_exposed("die Kamera") if not cams else "")
        if self.ha.states[eid].get("state") == "unavailable":
            return fail("Kamera nicht erreichbar", unavailable_hint(self.ha, eid))
        out = {"kamera": self.ha.name(eid),
               "beschreibung": await self.describe_camera(eid, args.get("question") or "Was ist zu sehen?")}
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

    async def t_list_wishes(self, args, result, person):
        items = self.learner.wishes.open_items()
        if not items:
            return {"wuensche": [], "hinweis": "Die Wunschliste ist leer."}
        return {"wuensche": [{"wunsch": w["text"], "idee": w.get("idea", ""), "von": w.get("person"),
                              "anzahl": w.get("count", 1)} for w in items[:20]],
                "offen": len(items)}

    async def t_note_wish(self, args, result, person):
        w = self.learner.wishes.add(person, args.get("request", ""), args.get("idea", ""))
        self.brain.on_change()
        return {"status": "notiert", "id": w["id"],
                "hinweis": "Dem Nutzer sagen, dass es auf der Wunschliste im HUD steht, und einen Weg anbieten."}

    # ---------- 0.7: Termin eintragen ----------
    async def t_add_event(self, args, result, person):
        cals = self.names("calendar")
        writable = {e: n for e, n in cals.items()
                    if int((self.ha.states[e].get("attributes") or {}).get("supported_features") or 0) & 1}
        wanted = args.get("calendar")
        eid = resolve_by_name(wanted, writable) if wanted else (
            self.family_calendar if self.family_calendar in writable else resolve_by_name(None, writable))
        if not eid:
            return fail("Kein beschreibbarer Kalender gefunden" + (f" für „{wanted}“" if wanted else ""),
                        "Beschreibbar: " + (", ".join(writable.values()) or "keiner"),
                        "Im geteilten iCloud-Kalender braucht das Konto das Recht „kann bearbeiten“.")
        try:
            times = event_times(args.get("start"), args.get("end"), self.ha.now())
        except ValueError as e:
            return fail(f"Zeit nicht verstanden: {e}", "Beginn als ISO-Zeit oder JJJJ-MM-TT angeben.")
        data = {"summary": str(args.get("summary", "")).strip()[:120], **times}
        if not data["summary"]:
            return fail("Titel fehlt", "Den Termin kurz benennen.")
        if args.get("location"):
            data["location"] = str(args["location"])[:120]
        await self.ha.call_service("calendar", "create_event", eid, data)
        result["actions"].append({"entity_id": eid, "service": "calendar.create_event"})
        log.info("Termin eingetragen in %s: %s", eid, data["summary"])
        start = data.get("start_date_time") or data.get("start_date")
        dt = datetime.fromisoformat(start if len(start) > 10 else start + "T00:00")
        when = f"{WOCHENTAGE[dt.weekday()]} {dt:%d.%m.}" + ("" if "start_date" in data else dt.strftime(" %H:%M"))
        return {"status": "ok", "kalender": cals[eid], "titel": data["summary"], "wann": when,
                "ganztaegig": "start_date" in data}

    # ---------- 0.7: Energie-Berater ----------
    async def t_energy_advice(self, args, result, person):
        day = args.get("day") or "heute"
        now = self.ha.now()
        hours = int(round(float(args.get("hours") or 2)))
        kwh = float(args.get("kwh") or 1.0)
        today_pv = hourly_values((self.ha.states.get("sensor.prognose_heute") or {}).get("attributes", {})
                                 .get("hourly_forecast"))
        price_today = hourly_values((self.ha.states.get("sensor.solar_forecast_gpm_prices_today") or {})
                                    .get("attributes", {}).get("prices"))
        if day == "morgen":
            pv = hourly_values((self.ha.states.get("sensor.prognose_morgen") or {}).get("attributes", {})
                               .get("hourly_forecast"))
            hinweis = None
            if not pv and today_pv:  # Tagesform von heute auf die Prognose für morgen hochrechnen
                try:
                    factor = float(self.ha.states["sensor.prognose_morgen"]["state"]) / max(sum(today_pv.values()), 0.01)
                    pv = {h: v * factor for h, v in today_pv.items()}
                    hinweis = "Stundenwerte für morgen aus der Tagesprognose geschätzt"
                except (KeyError, TypeError, ValueError):
                    pv = {}
            prices = hourly_values((self.ha.states.get("sensor.solar_forecast_gpm_prices_tomorrow") or {})
                                   .get("attributes", {}).get("prices")) or price_today
            first = 6
        else:
            pv, prices, first, hinweis = today_pv, price_today, now.hour + (1 if now.minute > 15 else 0), None
        if not pv and not prices:
            return fail("Keine PV-Prognose und keine Strompreise lesbar",
                        "Prüfen, ob Solar Forecast ML und die Preis-Sensoren laufen.")
        load_kw = kwh / max(hours, 1)
        best = best_window(pv, prices, hours, load_kw, first_hour=first, last_hour=22)
        if not best:
            return fail("Heute passt kein Zeitfenster mehr", "Nach morgen fragen.")
        flat = len(set(prices.values())) <= 1
        out = {"tag": day, "start": f"{best['start']:02d}:00", "ende": f"{best['ende'] % 24:02d}:00",
               "pv_anteil_prozent": best["pv_anteil"], "netzbezug_kwh": best["netz_kwh"],
               "kosten_ct": best["kosten_ct"], "pv_prognose_kwh": round(sum(pv.values()), 1)}
        if flat:
            out["hinweis_preis"] = "Fester Strompreis, entscheidend ist nur die Sonne"
        if hinweis:
            out["hinweis"] = hinweis
        return out

    # ---------- 0.7: Web-Suche ----------
    async def t_web_search(self, args, result, person):
        q = str(args.get("question", "")).strip()[:300]
        if not q:
            return fail("Frage fehlt", "Die Frage nennen.")
        quota = getattr(self.brain, "quota", None)
        if quota is not None and quota.web_blocked():
            return fail("Die Web-Suche steht heute nicht zur Verfügung",
                        "Google lässt die Suche im kostenlosen Gemini-Tarif gerade nicht zu.",
                        WEB_FALLBACK)
        if quota is not None and quota.used_today("web") >= self.web_limit:
            return fail(f"Das Tageslimit von {self.web_limit} Web-Suchen ist erreicht",
                        "Morgen wieder fragen oder die Option web_search_per_day erhöhen.")
        from google.genai import types
        if quota is not None:
            quota.count("web")
        cfg = types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())], temperature=0.2,
            system_instruction="Beantworte die Frage knapp auf Deutsch mit aktuellen Fakten aus der Websuche. "
                               "Standort des Haushalts: Neuötting, Landkreis Altötting, Bayern.")
        try:
            resp = await self.brain._generate([types.Content(role="user", parts=[types.Part(text=q)])], cfg,
                                              mark_exhausted=False)
        except Exception as err:  # noqa: BLE001
            if (getattr(err, "code", None) or getattr(err, "status_code", None)) != 429:
                raise
            if quota is not None:
                quota.block_web()
            log.warning("Web-Suche abgelehnt (429), für heute gesperrt: %s", str(err)[:120])
            return fail("Die Web-Suche ist im kostenlosen Gemini-Tarif nicht verfügbar oder ausgeschöpft",
                        WEB_FALLBACK)
        sources = []
        try:
            meta = resp.candidates[0].grounding_metadata
            for ch in (meta.grounding_chunks or [])[:3]:
                if ch.web:
                    sources.append(ch.web.title or ch.web.uri)
        except (AttributeError, IndexError, TypeError):
            pass
        return {"antwort": (resp.text or "").strip()[:1200], "quellen": sources or ["Google-Suche"]}

    # ---------- 0.8: Wetter an anderen Orten ----------
    async def t_weather_forecast(self, args, result, person):
        place = str(args.get("place", "")).strip()[:80]
        if not place:
            return fail("Ort fehlt", "Den Ort nennen.")
        today = self.ha.now().date()
        try:
            start = date.fromisoformat(args["start"]) if args.get("start") else today
            end = date.fromisoformat(args["end"]) if args.get("end") else start
        except ValueError:
            return fail("Datum nicht lesbar", "Datum als JJJJ-MM-TT angeben.")
        if end < start:
            start, end = end, start
        if start > today + timedelta(days=weather.MAX_DAYS - 1):
            return fail("So weit reicht keine Vorhersage",
                        f"Vorhersagen gibt es bis {weather.MAX_DAYS} Tage im Voraus; näher am Termin noch einmal fragen.")
        try:
            res = await weather.forecast(place, start, end)
        except Exception as err:  # noqa: BLE001
            log.warning("Open-Meteo nicht erreichbar: %s", err)
            return fail("Der Wetterdienst ist gerade nicht erreichbar", "Später noch einmal fragen.")
        if res.get("error"):
            return fail(res["error"], "Den Ort genauer nennen, z. B. mit Land.")
        if not res["tage"]:
            return fail("Für diesen Zeitraum gibt es keine Vorhersage", "Einen näheren Zeitraum wählen.")
        return res

    # ---------- 0.7: Eigene Daten ----------
    async def t_contracts(self, args, result, person):
        try:
            text = self.contracts_file.read_text(encoding="utf-8-sig")
        except OSError:
            return fail("Die Vertragsliste ist nicht lesbar",
                        f"Der Mac kopiert sie nach {self.contracts_file}; prüfen, ob die Freigabe läuft.")
        hits = search_contracts(text, args.get("query"), self.ha.now().date())
        if not hits:
            return {"treffer": [], "hinweis": "Nichts gefunden" if args.get("query") else "Keine Fristen eingetragen"}
        return {"treffer": hits, "hinweis": "Zeilen mit 'ZU PRÜFEN' sind unbestätigt."}

    # ---------- 0.9: Unterlagen ----------
    def _docs_ready(self):
        if self.documents.load() and self.documents.docs:
            return None
        return fail("Die Unterlagen sind noch nicht verfügbar",
                    f"Der Mac spiegelt die iCloud-Ablage nach {self.documents.base}; prüfen, ob er läuft und die "
                    "Freigabe eingehängt ist (Log: ~/Library/Logs/gmx_anhaenge.log).")

    async def t_search_documents(self, args, result, person):
        if err := self._docs_ready():
            return err
        q = str(args.get("query") or "").strip()[:200]
        hits = self.documents.search(q, args.get("folder"))
        if not hits and args.get("folder"):
            hits = self.documents.search(q)
        if not hits:
            return fail(f"Keine Unterlagen zu „{q}“ gefunden",
                        "Andere Stichworte versuchen (Absender, Art des Dokuments, Jahr).",
                        "Fehlt das Dokument, kann der Nutzer es scannen und in die iCloud-Ablage legen.")
        return {"treffer": hits, "stand_index": self.documents.stand,
                "hinweis": "betraege sind automatisch erkannt und können falsch zugeordnet sein (Scans werden "
                           "spaltenweise gelesen). Vor einer Mail oder verbindlichen Aussage den Betrag mit "
                           "read_document im Text prüfen; MwSt-Anteile sind nicht der Rechnungsbetrag."}

    async def t_read_document(self, args, result, person):
        if err := self._docs_ready():
            return err
        out = self.documents.read(args.get("path", ""), args.get("offset") or 0)
        if out is None:
            return fail("Dokument nicht gefunden", "Erst search_documents aufrufen und den pfad übernehmen.")
        return out

    def _known_address(self, addr: str) -> bool:
        addr = addr.lower()
        if addr in self.documents.known_addresses():
            return True
        try:
            text = self.contracts_file.read_text(encoding="utf-8-sig")
        except OSError:
            text = ""
        return addr in {m.lower() for m in MAIL_RE.findall(text)}

    async def t_draft_email(self, args, result, person):
        to = str(args.get("to") or "").strip()
        subject = str(args.get("subject") or "").strip()[:200]
        text = str(args.get("text") or "").strip()
        if not MAIL_RE.fullmatch(to):
            return fail("Keine gültige Empfängeradresse",
                        "Die Adresse in den Unterlagen suchen (search_documents, Feld mail_adressen) oder den "
                        "Nutzer danach fragen.")
        if not subject or not text:
            return fail("Betreff oder Text fehlt", "Beides angeben.")
        self.documents.load()
        if not args.get("address_confirmed") and not self._known_address(to):
            return fail(f"Die Adresse {to} steht in keiner Unterlage und nicht in der Vertragsliste",
                        "Den Nutzer fragen, ob die Adresse stimmt, und dann mit address_confirmed=true erneut "
                        "aufrufen. Nie eine Adresse raten.")
        if "gmx_mail_entwurf" not in ((await self.ha.services()).get("pyscript") or {}):
            return fail("Mail-Entwürfe sind nicht verfügbar", "pyscript und gmx_mail.py in Home Assistant prüfen.")
        files = []
        for pth in (args.get("attachments") or [])[:5]:
            try:
                files.append(str(self.documents.attachment(pth)))
            except FileNotFoundError as err:
                return fail(str(err), "Den pfad aus search_documents übernehmen.",
                            "Der Mac spiegelt neue Dateien etwa alle 15 Minuten.")
        resp = await self.ha.call_service("pyscript", "gmx_mail_entwurf", None,
                                          {"an": to, "betreff": subject, "text": text, "anhaenge": files},
                                          return_response=True, timeout=90)
        if not isinstance(resp, dict) or resp.get("fehler") or not resp.get("ok"):
            return fail("Der Entwurf konnte nicht angelegt werden: " + str((resp or {}).get("fehler", resp))[:200],
                        "Später noch einmal versuchen; Log von pyscript prüfen.")
        result["actions"].append({"entity_id": "pyscript.gmx_mail_entwurf", "service": "pyscript.gmx_mail_entwurf"})
        log.info("Mail-Entwurf an %s angelegt: %s (%d Anhänge)", to, subject, len(files))
        return {"status": "Entwurf angelegt, nicht gesendet", "ordner": resp.get("ordner"), "an": to,
                "betreff": subject, "anhaenge": [a.get("datei") for a in resp.get("anhaenge") or []],
                "hinweis": "Dem Nutzer sagen, dass der Entwurf im GMX-Ordner Entwürfe liegt und er ihn prüfen und "
                           "selbst senden muss."}

    async def t_mail_stats(self, args, result, person):
        if "gmx_mail_statistik" not in ((await self.ha.services()).get("pyscript") or {}):
            return fail("Die Mail-Statistik ist nicht verfügbar", "pyscript und gmx_mail.py in Home Assistant prüfen.")
        resp = await self.ha.call_service("pyscript", "gmx_mail_statistik", None, {}, return_response=True,
                                          timeout=90)
        return resp if len(str(resp)) < 4000 else {"hinweis": "gekürzt", "daten": str(resp)[:4000]}

    async def t_butler_rules(self, args, result, person):
        if self.butler is None:
            return fail("Der Butler läuft nicht", "Die Jarvis-App neu starten.")
        wanted = str(args.get("rule") or "").strip().lower()
        if wanted and args.get("enabled") is not None:
            rid = next((r["id"] for r in self.butler.describe()["rules"]
                        if wanted in (r["id"], r["name"].lower()) or wanted in r["name"].lower()), None)
            if not rid:
                return fail(f"Regel „{wanted}“ nicht gefunden",
                            "Regeln: " + ", ".join(r["name"] for r in self.butler.describe()["rules"]))
            self.butler.set_rule(rid, bool(args["enabled"]))
        d = self.butler.describe()
        return {"regeln": [{"id": r["id"], "name": r["name"], "an": r["enabled"]} for r in d["rules"]],
                "letzte_meldungen": [m["text"] for m in d["recent"][:5]]}
